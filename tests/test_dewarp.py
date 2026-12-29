"""Flattening photographed pages (services/ocr/src/pipeline/dewarp.py): when a page is taken for a photograph, how the
grid of the model moves pixels, and that whatever is found on the flat page is put back where it is on the picture.

No model and no Apple Vision is run here: the grids are made up.
"""
import pathlib
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from types import SimpleNamespace
from unittest import mock

import cv2
import numpy as np

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "lib"), str(ROOT / "services" / "ocr" / "src")]

from config import load_config  # noqa: E402
from pipeline.arbiter import Arbitrator, load_common_characters  # noqa: E402
from pipeline.chars import attach  # noqa: E402
from pipeline.dewarp import Dewarp, Warp, between, looks_photographed, runs_within  # noqa: E402
from pipeline.dual_read_engine import DualReadEngine  # noqa: E402
from pipeline.preprocess import prepare  # noqa: E402
from pipeline.preprocess.stages.geometry import quarter_turn  # noqa: E402
from pipeline.regions import Regions  # noqa: E402
from recognizers.base import LineRead, ReadOptions  # noqa: E402


def straight_grid():
    """The grid of a page that is flat already: every node stays where it is."""
    return np.stack(np.meshgrid(np.linspace(-1, 1, 31), np.linspace(-1, 1, 45))).astype(np.float32)


def bent_grid(depth=0.08):
    """A page that sags: the middle of every row lies lower on the picture than its ends."""
    x, y = straight_grid()
    return np.stack([x * 0.9, y * 0.8 + depth * (1 - x * x)]).astype(np.float32)


class Gate(unittest.TestCase):
    # on a picture of 1000 x 800: the top edge is shorter than the bottom one, as of a sheet photographed from below
    QUAD = np.array([[130, 100], [670, 100], [700, 500], [100, 500]], float)
    SQUARE = np.array([[100, 100], [700, 100], [700, 500], [100, 500]], float)

    def test_a_photographed_document(self):
        self.assertTrue(looks_photographed(0.95, self.QUAD, 1000, 800))

    def test_an_unsure_one_is_left_alone(self):
        self.assertFalse(looks_photographed(0.89, self.QUAD, 1000, 800))

    def test_a_corner_at_the_edge_of_the_picture(self):
        for x, y in ((9, 100), (991, 100), (130, 7), (130, 793)):
            quad = self.QUAD.copy()
            quad[0] = x, y
            self.assertFalse(looks_photographed(0.95, quad, 1000, 800), (x, y))

    def test_a_document_that_fills_the_picture(self):
        quad = np.array([[60, 20], [940, 20], [980, 780], [20, 780]], float)
        self.assertFalse(looks_photographed(0.95, quad, 1000, 800))

    def test_a_sheet_shown_square_on_as_in_a_screenshot(self):
        self.assertFalse(looks_photographed(0.95, self.SQUARE, 1000, 800))
        self.assertFalse(looks_photographed(0.95, self.SQUARE + [[6, 0], [0, 0], [0, 4], [0, 0]], 1000, 800))

    def test_a_flat_sheet_that_is_only_turned(self):
        matrix = cv2.getRotationMatrix2D((400, 300), 5, 1.0)
        turned = self.SQUARE @ matrix[:, :2].T + matrix[:, 2]
        self.assertFalse(looks_photographed(0.95, turned, 1000, 800))

    def test_a_corner_that_is_no_right_angle(self):
        quad = self.SQUARE + [[0, 0], [0, 0], [15, 0], [15, 0]]  # leans by two degrees, its sides stay even
        self.assertTrue(looks_photographed(0.95, quad, 1000, 800))


class Grid(unittest.TestCase):
    def test_between_is_an_align_corners_resize(self):
        values = np.arange(12, dtype=np.float32).reshape(1, 3, 4)
        found = between(values, np.linspace(0, 2, 5), np.linspace(0, 3, 7))
        np.testing.assert_allclose(found[0, :, 0], [0, 2, 4, 6, 8])
        np.testing.assert_allclose(found[0, 0], [0, 0.5, 1, 1.5, 2, 2.5, 3])

    def test_a_straight_grid_moves_nothing(self):
        image = np.random.default_rng(1).integers(0, 255, (1300, 900, 3), np.uint8)  # more than one strip of rows
        warp = Warp(straight_grid(), 900, 1300)
        np.testing.assert_array_equal(warp.flatten(image), image)
        points = np.array([[0, 0], [899, 1299], [450.5, 17.25], [-10, 1320]])
        np.testing.assert_allclose(warp(points), points, atol=1e-3)

    def test_points_go_where_their_pixels_came_from(self):
        warp = Warp(bent_grid(), 801, 601)
        rows, columns = np.mgrid[0:601, 0:801]
        picture = np.stack([columns % 256, rows % 256, np.zeros_like(rows)], axis=2).astype(np.uint8)
        flat = warp.flatten(picture)
        for x, y in ((3, 5), (400, 300), (640, 41), (799, 598)):
            u, v = warp(np.array([[x, y]]))[0]
            for channel, expected in ((0, u), (1, v)):
                self.assertAlmostEqual((int(flat[y, x, channel]) - round(expected)) % 256 % 255, 0, delta=1)

    def test_the_quarter_turn_is_undone(self):
        original = np.random.default_rng(2).integers(0, 255, (40, 60, 3), np.uint8)
        for turn in (0, 90, 180, 270):
            upright = np.ascontiguousarray(np.rot90(original, turn // 90))
            height, width = upright.shape[:2]
            warp = Warp(straight_grid(), width, height, np.linalg.inv(quarter_turn(turn, 60, 40)))
            for x, y in ((0, 0), (7, 11), (width - 1, height - 1)):
                u, v = np.rint(warp(np.array([[x, y]]))[0]).astype(int)
                np.testing.assert_array_equal(original[v, u], upright[y, x], err_msg=f"turn {turn}")


class Elsewhere(unittest.TestCase):
    """Whether a line of the flat page says nothing that a line read from the picture does not."""

    WHOLE = np.array([[0, 0], [300, 0], [300, 30], [0, 30]], float)

    def box(self, x0, y0, x1, y1):
        return np.array([[x0, y0], [x1, y0], [x1, y1], [x0, y1]], float)

    def test_a_piece_of_it_even_a_taller_one(self):
        self.assertTrue(runs_within(self.box(10, -6, 80, 36), [self.WHOLE]))

    def test_one_that_reaches_past_its_end(self):
        self.assertFalse(runs_within(self.box(100, 0, 340, 30), [self.WHOLE]))

    def test_the_line_below(self):
        self.assertFalse(runs_within(self.box(10, 34, 80, 64), [self.WHOLE]))

    def test_a_column(self):
        self.assertFalse(runs_within(self.box(10, 0, 40, 200), [self.WHOLE]))


class Composition(unittest.TestCase):
    """A dot on the picture, through everything a page goes through, and back."""

    def test_flattened_turned_enlarged_and_straightened(self):
        options = replace(load_config().preprocess, orientation=False, border_trim="none", illumination="none")
        dot = np.array([300.0, 520.0])
        picture = np.full((900, 640, 3), 255, np.uint8)
        cv2.circle(picture, (int(dot[0]), int(dot[1])), 6, (0, 0, 0), -1)
        for turn in (0, 90, 270):
            upright = np.ascontiguousarray(np.rot90(picture, turn // 90))
            height, width = upright.shape[:2]
            warp = Warp(bent_grid(), width, height, np.linalg.inv(quarter_turn(turn, 640, 900)))
            page = replace(prepare(warp.flatten(upright), options, 180, 2.0, 3.0), warp=warp)
            dark = np.argwhere(page.image[..., 0] < 100)
            self.assertTrue(len(dark), "the dot is on the prepared page")
            found = page.original_points(dark[:, ::-1].mean(0, keepdims=True))[0]
            np.testing.assert_allclose(found, dot, atol=1.5, err_msg=f"turn {turn}")


class Flat(Dewarp):
    """Dewarp with a made-up grid in place of the model."""

    def __init__(self):
        super().__init__(pathlib.Path("no-model"), 1)
        self.version = "sha256:made-up"
        self.asked = []

    def grid(self, image):
        self.asked.append(image.shape)
        return bent_grid()


class Engine(unittest.TestCase):
    LINE = np.array([[100, 200], [700, 200], [700, 230], [100, 230]], np.float32)

    def setUp(self):
        def reader(crops, banned=""):
            return [LineRead("abcd", (0.9,) * 4, ((0, .25), (.25, .5), (.5, .75), (.75, 1))) for _ in crops]

        config = load_config()
        config = replace(config, preprocess=replace(config.preprocess, orientation=False, deskew=False, enlarge_below=0,
                                                    border_trim="none", illumination="none"))
        self.engine = DualReadEngine.__new__(DualReadEngine)
        self.flat = Flat()
        for name, value in (("orientation", None), ("detector", lambda image: [self.LINE.copy()]), ("config", config),
                            ("reader_a", SimpleNamespace(read=reader, name="a")), ("versions", dict),
                            ("arbitrate", Arbitrator(config.arbiter, load_common_characters(config.models.common_chars))),
                            ("parallel", ThreadPoolExecutor(1)), ("dewarp", self.flat)):
            setattr(self.engine, name, value)
        self.addCleanup(self.engine.parallel.shutdown)
        self.page = np.random.default_rng(3).integers(0, 255, (600, 800, 3), np.uint8)
        inside = np.array([[110, 60], [690, 60], [720, 540], [80, 540]], float)
        for target, value in (("document_quad", lambda image: (0.99, inside)), ("Regions.of", lambda image: Regions())):
            patcher = mock.patch(f"pipeline.dual_read_engine.{target}", value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def read(self, **options):
        return self.engine.read_single(self.page, ReadOptions(**options))

    def test_lines_come_back_on_the_picture_and_the_box_holds_the_bend(self):
        result = self.read(char_boxes=True)
        line = result["lines"][0]
        warp = Warp(bent_grid(), 800, 600)
        np.testing.assert_allclose(line["polygon"], warp(self.LINE), atol=1)
        along = np.linspace(100, 700, 200)
        bottom = warp(np.stack([along, np.full_like(along, 230)], axis=1))
        x0, y0, x1, y1 = line["bbox"]
        self.assertGreaterEqual(y1, bottom[:, 1].max() - 1)
        self.assertGreater(y1, max(y for _, y in line["polygon"]) + 10)  # the middle hangs below the four corners
        # a character box is cut on the flat line and follows the bend
        second = warp(np.array([[250, 200], [400, 200], [400, 230], [250, 230]], float))
        np.testing.assert_allclose(line["chars"][1]["polygon"], second, atol=1)
        self.assertEqual(result["model_versions"], {"dewarp": "sha256:made-up"})

    def test_a_refused_page_is_read_as_without_the_model(self):
        with mock.patch("pipeline.dual_read_engine.document_quad", lambda image: None):
            refused = self.read(char_boxes=True)
        self.assertEqual(self.flat.asked, [])
        self.engine.dewarp = None
        self.assertEqual(refused, self.read(char_boxes=True))
        self.assertEqual(refused["model_versions"], {})

    # on the picture: one line above the flat page, one that starts left of it, and LINE, which it holds
    ABOVE = np.array([[100, 10], [400, 10], [400, 40], [100, 40]], np.float32)
    ACROSS = np.array([[5, 500], [300, 500], [300, 530], [5, 530]], np.float32)
    PIECE = np.array([[60, 545], [120, 545], [120, 560], [60, 560]], np.float32)  # of ACROSS, as the flat page has it

    def surrounded(self):
        """A detector that finds the two other lines on the picture as sent, and on the flat page a piece of one."""
        setattr(self.engine, "detector", lambda image: ([self.ABOVE.copy(), self.ACROSS.copy(), self.LINE.copy()]
                                                       if np.array_equal(image, self.page)
                                                       else [self.LINE.copy(), self.PIECE.copy()]))

    def test_what_is_written_around_the_document_is_still_read(self):
        self.surrounded()
        result = self.read(char_boxes=True)
        above, flat, across = result["lines"]  # in reading order, every line once: not the piece of one
        np.testing.assert_allclose(above["polygon"], self.ABOVE, atol=1)
        np.testing.assert_allclose(flat["polygon"], Warp(bent_grid(), 800, 600)(self.LINE), atol=1)
        np.testing.assert_allclose(across["polygon"], self.ACROSS, atol=1)
        np.testing.assert_allclose(above["chars"][0]["polygon"], [[100, 10], [175, 10], [175, 40], [100, 40]], atol=1)
        self.assertEqual(result["text"], "abcd\nabcd\nabcd")

    def test_writing_beside_the_document_is_read_from_the_picture_even_where_the_grid_takes_it_in(self):
        beside = np.array([[50, 300], [80, 300], [80, 330], [50, 330]], np.float32)
        setattr(self.engine, "detector", lambda image: [beside.copy(), self.LINE.copy()]
                if np.array_equal(image, self.page) else [self.LINE.copy()])
        result = self.read()
        self.assertIn("dewarp", result["model_versions"])
        self.assertIn(beside.astype(int).tolist(), [line["polygon"] for line in result["lines"]])

    def test_a_grid_that_takes_in_far_more_than_the_document_is_not_used(self):
        small = np.array([[300, 200], [500, 200], [520, 400], [280, 400]], float)
        with mock.patch("pipeline.dual_read_engine.document_quad", lambda image: (0.99, small)):
            refused = self.read()
        self.assertEqual(len(self.flat.asked), 1)
        self.engine.dewarp = None
        self.assertEqual(refused, self.read())

    def test_the_two_readers_read_around_the_document_too(self):
        self.surrounded()
        setattr(self.engine, "_reader_b", SimpleNamespace(name="b", version="b", read=lambda crops, vertical, banned="": [
            LineRead("abcd", (0.9,) * 4) for _ in crops]))
        result, _ = self.engine.first_pass(self.page, ReadOptions())
        self.assertEqual([line["polygon"][0][1] for line in result["lines"]],
                         [10, int(Warp(bent_grid(), 800, 600)(self.LINE)[0, 1].round()), 500])

    def test_a_page_asked_for_as_sent_is_read_as_without_the_model(self):
        with mock.patch("pipeline.dual_read_engine.document_quad", side_effect=AssertionError("asked")):
            as_sent = self.read(dewarp=False, char_boxes=True)
        self.assertEqual(self.flat.asked, [])
        self.engine.dewarp = None
        self.assertEqual(as_sent, self.read(char_boxes=True))

    def test_the_two_readers_read_as_sent_when_asked(self):
        setattr(self.engine, "_reader_b", SimpleNamespace(name="b", version="b", read=lambda crops, vertical, banned="": [
            LineRead("abcd", (0.9,) * 4) for _ in crops]))
        result, _ = self.engine.first_pass(self.page, ReadOptions(dewarp=False))
        self.assertNotIn("dewarp", result["model_versions"])
        self.assertEqual(self.flat.asked, [])

    def test_a_page_vision_or_the_model_fails_on_is_read_as_it_is(self):
        with mock.patch("pipeline.dual_read_engine.document_quad", side_effect=RuntimeError("no")):
            with self.assertLogs("uvicorn.error", "WARNING"):
                failed = self.read()
        self.engine.dewarp = None
        self.assertEqual(failed, self.read())

    def test_without_the_model_vision_is_not_asked(self):
        self.engine.dewarp = None
        with mock.patch("pipeline.dual_read_engine.document_quad", side_effect=AssertionError("asked")):
            self.assertEqual(self.read()["lines"][0]["polygon"], self.LINE.astype(int).tolist())

    def test_a_page_with_something_lying_on_it_is_not_flattened(self):
        note = np.array([[10, 10], [60, 10], [60, 60], [10, 60]], np.float32)
        with mock.patch("pipeline.dual_read_engine.Regions.of", lambda image: Regions(notes=[note])):
            result = self.read()
        self.assertEqual(self.flat.asked, [])
        self.assertNotIn("dewarp", result["model_versions"])

    def test_sheets_and_notes_are_looked_for_once_on_a_flattened_page(self):
        asked = []
        with mock.patch("pipeline.dual_read_engine.Regions.of", lambda image: asked.append(1) or Regions()):
            self.assertIn("dewarp", self.read()["model_versions"])
        self.assertEqual(len(asked), 1)

    def test_the_line_of_a_column_of_two_readers_travels_with_its_way_back(self):
        """first_pass gives chars their boxes later, maybe in another process."""
        import pickle

        reader_b = SimpleNamespace(name="b", version="b", read=lambda crops, vertical, banned="": [
            LineRead("abcd", (0.9,) * 4) for _ in crops])
        setattr(self.engine, "_reader_b", reader_b)
        result, _ = self.engine.first_pass(self.page, ReadOptions(char_boxes=True))
        sent = pickle.dumps(result)
        self.assertLess(len(sent), 40_000, "the page's pixels do not travel with the line")
        chars = attach(pickle.loads(sent))["lines"][0]["chars"]
        warp = Warp(bent_grid(), 800, 600)
        np.testing.assert_allclose(chars[0]["polygon"], warp(np.array([[100, 200], [250, 200], [250, 230], [100, 230]], float)),
                                   atol=1)
        self.assertEqual(result["model_versions"], {"dewarp": "sha256:made-up", "sikadeer_flash": "b"})


if __name__ == "__main__":
    unittest.main()
