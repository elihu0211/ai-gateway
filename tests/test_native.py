"""The compiled image operations (services/ocr/native): what they find, and that a wrong call or library is refused."""
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from typing import Any
from unittest.mock import patch

import cv2
import numpy as np

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "lib"), str(ROOT / "services" / "ocr" / "src")]

from pipeline import native as module  # noqa: E402
from pipeline.native import LIBRARY, Native, NativeError, native, source_id  # noqa: E402

LINES: dict[str, Any] = {"angle_step": np.pi / 720, "max_slant": 0.05, "votes": 100, "min_length": 200, "max_gap": 20}


def shaded(height: int = 800, width: int = 600) -> np.ndarray:
    """A page that gets darker towards one corner, with a line of ink."""
    y, x = np.mgrid[0:height, 0:width].astype(np.float32)
    page = np.repeat((245.0 - 75.0 * (x / width + y / height)).astype(np.uint8)[:, :, None], 3, axis=2)
    page[200:220, 80:520] = 30
    return page


class Library(unittest.TestCase):
    def test_a_missing_library_or_one_of_other_sources_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as folder, self.assertRaisesRegex(NativeError, "build-native.sh"):
            Native(pathlib.Path(folder) / LIBRARY.name, source_id())
        with self.assertRaisesRegex(NativeError, "other sources"):
            Native(LIBRARY, "0" * 64)

    def test_it_exports_its_two_functions_and_nothing_else(self) -> None:
        names = subprocess.run(["nm", "-gUj", LIBRARY], capture_output=True, text=True, check=True).stdout.split()
        self.assertEqual(sorted(names), ["_ocr_native_library", "_ocr_native_run"])

    def test_the_health_answer_can_name_every_operation(self) -> None:
        self.assertEqual(native().versions, {"illumination": 1, "skew": 1, "upright_lines": 1})


class Operations(unittest.TestCase):
    def test_illumination_is_the_division_by_the_background(self) -> None:
        page = shaded()
        small = cv2.resize(page[:, :, 0], (240, 320), interpolation=cv2.INTER_AREA)
        full = np.maximum(cv2.resize(small.astype(np.float32), page.shape[1::-1], interpolation=cv2.INTER_LINEAR), 16.0)
        expected = np.clip(page * (235.0 / full[:, :, None]), 0, 255).round()
        self.assertLessEqual(np.abs(native().illumination(page, small, 235.0) - expected).max(), 1)

    def test_skew_turns_the_rows_level(self) -> None:
        ink = np.zeros((400, 600), np.uint8)
        for y in range(60, 340, 36):
            ink[y:y + 8, 80:520] = 255
        self.assertEqual(native().skew(ink, 10.0), 0.0)
        for tilt in (5.0, -5.0):
            tilted = cv2.warpAffine(ink, cv2.getRotationMatrix2D((300, 200), tilt, 1.0), (600, 400), flags=cv2.INTER_NEAREST)
            self.assertAlmostEqual(native().skew(tilted, 10.0), -tilt, delta=0.5)

    def test_upright_lines_are_found_and_level_or_short_ones_are_not(self) -> None:
        marks = np.zeros((700, 500), np.uint8)
        cv2.line(marks, (100, 50), (110, 640), 255, 3)
        cv2.line(marks, (400, 100), (400, 600), 255, 3)
        marks[300:310, 380:420] = 0  # a gap in the second
        cv2.line(marks, (20, 350), (480, 350), 255, 1)
        cv2.line(marks, (250, 100), (250, 220), 255, 1)
        cv2.line(marks, (180, 60), (330, 660), 255, 1)  # 14 degrees off
        found = native().upright_lines(marks, **LINES)
        pieces = {100: [], 400: []}  # a stroke of several pixels gives more than one
        for x0, y0, x1, y1 in found.tolist():
            pieces[100 if x0 < 250 else 400].append((x0, y0, x1, y1))
        for drawn, near in zip(((100, 50, 110, 640), (400, 100, 400, 600)), pieces.values()):
            np.testing.assert_allclose(max(near, key=lambda piece: piece[3] - piece[1]), drawn, atol=12)
            for piece in near:
                self.assertTrue(all(abs(x - np.interp(y, drawn[1::2], drawn[::2])) <= 3 for x, y in (piece[:2], piece[2:])), piece)
        np.testing.assert_array_equal(native().upright_lines(marks, **LINES), found)  # the same every time
        self.assertEqual(native().upright_lines(np.zeros_like(marks), **LINES).shape, (0, 4))

    def test_more_lines_than_there_is_room_for_are_all_returned(self) -> None:
        marks = np.zeros((400, 600), np.uint8)
        marks[20:380, 10::20] = 255
        found = native().upright_lines(marks, **LINES)
        self.assertEqual(len(found), 30)
        with patch.object(module, "LINES", 1):
            np.testing.assert_array_equal(native().upright_lines(marks, **LINES), found)

    def test_a_part_of_a_larger_image_reads_as_a_copy_of_it(self) -> None:
        page = shaded()
        part, small = page[100:500, 50:350], np.ascontiguousarray(page[100:500:4, 50:350:4, 0])
        np.testing.assert_array_equal(native().illumination(part, small, 235.0), native().illumination(part.copy(), small, 235.0))
        ink = (page[:, :, 0] < 60).view(np.uint8)
        self.assertEqual(native().skew(ink[100:500, 50:350], 10.0), native().skew(ink[100:500, 50:350].copy(), 10.0))

    def test_a_call_it_does_not_take_is_refused(self) -> None:
        page, grey = shaded(), shaded()[:, :, 0].copy()
        for what, call in {
            "a grey page": lambda: native().illumination(grey, grey, 235.0),
            "a background in colour": lambda: native().illumination(page, page, 235.0),
            "numbers that are no bytes": lambda: native().skew(grey.astype(np.float32), 10.0),
            "no pixels": lambda: native().skew(grey[:0], 10.0),
            "rows from bottom to top": lambda: native().skew(grey[::-1], 10.0),
            "every other column": lambda: native().skew(grey[:, ::2], 10.0),
            "one plane of a colour page": lambda: native().skew(page[:, :, 0], 10.0),
            "too many pixels a side": lambda: native().skew(np.zeros((1, 70000), np.uint8), 10.0),
            "lines in every direction": lambda: native().upright_lines(grey, **dict(LINES, max_slant=2.0)),
            "a step wider than any slant": lambda: native().upright_lines(grey, **dict(LINES, angle_step=2.0)),
            "an endless step": lambda: native().upright_lines(grey, **dict(LINES, angle_step=float("inf"))),
            "more pixels than it holds": lambda: native().skew(np.zeros((8192, 65536), np.uint8), 10.0),
            "no step between directions": lambda: native().upright_lines(grey, **dict(LINES, angle_step=0.0)),
            "not a number": lambda: native().skew(grey, float("nan")),
        }.items():
            with self.subTest(what), self.assertRaises(NativeError):
                call()


SANITIZED = """
import pathlib, sys
import numpy as np
from pipeline.native import Native, source_id
library, r = Native(pathlib.Path(sys.argv[1]), source_id()), np.random.default_rng(0)
for _ in range(300):
    height, width = (int(side) for side in r.integers(1, 90, 2))
    page = r.integers(0, 256, (height + 1, width + 1, 3), np.uint8)
    ink = (r.random((height + 1, width + 1)) < r.choice([0.02, 0.3, 1])).astype(np.uint8)
    for at in (np.s_[:], np.s_[:height, :width]):  # with rows that touch, and as a part of a larger image
        library.illumination(page[at], r.integers(0, 256, tuple(r.integers(1, 20, 2)), np.uint8), float(r.uniform(1, 255)))
        library.skew(ink[at], float(r.uniform(0.1, 45)))
        library.upright_lines(ink[at], angle_step=float(r.uniform(0.001, 0.1)), max_slant=float(r.uniform(0.01, 0.5)),
                              votes=int(r.integers(1, 20)), min_length=int(r.integers(1, 40)), max_gap=int(r.integers(0, 200)))
print("done")
"""


class Sanitized(unittest.TestCase):
    def test_images_of_any_size_are_read_and_written_within_their_bounds(self) -> None:
        run = subprocess.run([ROOT / "scripts" / "build-native.sh", "--check"], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)
        folder = subprocess.run(["xcrun", "clang++", "-print-resource-dir"], capture_output=True, text=True, check=True).stdout.strip()
        env = os.environ | {"DYLD_INSERT_LIBRARIES": f"{folder}/lib/darwin/libclang_rt.asan_osx_dynamic.dylib",
                            "ASAN_OPTIONS": "detect_leaks=0", "PYTHONPATH": os.pathsep.join(sys.path)}
        # not the link in .venv: the variable has to reach the interpreter itself
        done = subprocess.run([os.path.realpath(sys.executable), "-c", SANITIZED, run.stdout.split()[-1]], env=env,
                              capture_output=True, text=True, timeout=120)
        self.assertEqual((done.returncode, done.stdout.strip()), (0, "done"), done.stderr[-3000:])


if __name__ == "__main__":
    unittest.main()
