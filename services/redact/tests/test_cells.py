"""What stands beside the label of a person's number is erased whatever was read there."""
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "lib"), str(ROOT / "clients" / "python" / "src"), str(ROOT / "services" / "redact" / "src")]

from PIL import Image, ImageDraw  # noqa: E402
from redaction import Options, analyze  # noqa: E402
from test_redaction import line, reading  # noqa: E402

IDS = Options(entities=("tw_id", "arc", "passport"))
COLUMNS, ROWS = (20, 220, 520, 700, 980), (40, 100, 160, 220)


def table(columns=COLUMNS, rows=ROWS, turn=0.0):
    image = Image.new("RGB", (1000, 400), "white")
    draw = ImageDraw.Draw(image)
    for x in columns:
        draw.line((x, rows[0], x, rows[-1]), fill="black", width=2)
    for y in rows:
        draw.line((columns[0], y, columns[-1], y), fill="black", width=2)
    return image.rotate(turn, Image.Resampling.BICUBIC, fillcolor="white")


def text(words, x, y, step=18):
    return line(words, x0=x, y0=y, step=step, height=24)


def found(image, *lines, options=IDS):
    return [(f.kind, f.box) for f in analyze(image, reading(*lines, width=1000, height=400), options)]


LABEL = text("身分證字號", 30, 118)


class Cells(unittest.TestCase):
    def assert_fills(self, box, cell, slack=6):
        for got, want in zip(box, cell):
            self.assertLessEqual(abs(got - want), slack, (box, cell))

    def assert_inside(self, box, cell):
        x0, y0, x1, y1 = cell
        self.assertTrue(x0 <= box[0] and y0 <= box[1] and box[2] <= x1 and box[3] <= y1, (box, cell))

    def test_the_cell_is_erased_when_nothing_or_nonsense_was_read(self):
        cell = (222, 102, 520, 160)
        for value in ([], [text("Λ12З45", 240, 118)], [text("看不清楚", 240, 118)]):
            with self.subTest(value=value and value[0]["text"]):
                # what was read there may be listed as well; the cell is listed last
                *_, (kind, box) = found(table(), LABEL, *value)
                self.assertEqual(kind, "tw_id")
                self.assert_fills(box, cell)
                self.assert_inside(box, (220, 100, 521, 161))

    def test_a_number_that_is_misread_is_erased_with_its_whole_cell(self):
        for number in ("A123456788", "A12345678O", "A12345678"):
            with self.subTest(number):
                self.assertTrue(any(b[0] <= 228 and b[2] >= 512
                                    for _, b in found(table(), LABEL, text(number, 240, 118))))

    def test_a_number_whose_check_digit_holds_is_erased_by_itself(self):
        [(_, box)] = found(table(), LABEL, text("A123456789", 240, 118))
        self.assertLess(box[2], 440)

    def test_the_next_field_stays(self):
        beside = text("性別", 530, 118), text("男", 710, 118)
        for _, box in found(table(), LABEL, *beside):
            self.assert_inside(box, (220, 100, 521, 161))
        # the label and the next one touch: there is nothing between them, and no cell below
        self.assertEqual(found(table(columns=(20, 220, 520), rows=(40, 100)), text("身分證字號", 30, 58),
                               text("性別", 230, 58)), [])

    def test_a_tilted_page(self):
        for turn in (0.4, -0.4):
            with self.subTest(turn):
                boxes = [b for _, b in found(table(turn=turn), LABEL)]
                self.assertEqual(len(boxes), 1)
                self.assert_fills(boxes[0], (222, 102, 520, 160), slack=10)

    def test_a_label_that_shares_its_cell_with_the_number(self):
        image = table(columns=(20, 520, 980))
        for label in ("身分證字號：", "負責人身分證字號：", "身分證字號 A12"):
            with self.subTest(label):
                boxes = [b for _, b in found(image, text(label, 30, 118))]
                self.assertTrue(any(b[0] <= 30 + 18 * len(label) and b[2] >= 512 for b in boxes), boxes)

    def test_a_label_broken_over_two_lines(self):
        image = table(rows=(40, 100, 180, 240))
        boxes = found(image, text("負責人身分證", 30, 112), text("統一編號", 30, 142))
        self.assertEqual([k for k, _ in boxes], ["tw_id"])
        self.assert_fills(boxes[0][1], (222, 102, 520, 180))

    def test_a_heading_over_a_column(self):
        head = text("姓名", 30, 58), text("身分證字號", 325, 58), text("電話", 530, 58)
        boxes = [b for _, b in found(table(), *head, text("A12345678O", 240, 178))]
        self.assertTrue(any(b[1] < 110 and b[3] > 150 for b in boxes), boxes)  # the first row, though nothing was read
        self.assertTrue(any(b[1] < 178 and b[3] > 202 for b in boxes), boxes)
        for box in boxes:
            self.assert_inside(box, (220, 100, 521, 221))

    def test_the_rows_of_a_column(self):
        rows = (40, 100, 160, 220, 280)
        head = text("姓名", 30, 58), text("身分證字號", 325, 58), text("電話", 530, 58)
        # something that is not a number, nothing beside a name, and an empty row of the form
        boxes = [b for _, b in found(table(rows=rows), *head, text("|x<11<2x<", 240, 118), text("王小明", 30, 178))]
        self.assertEqual([b[1] // 60 for b in boxes], [1, 2])
        # the column ends at the next label
        boxes = found(table(rows=rows), *head, text("王小明", 30, 118), text("地址", 240, 178), text("王小明", 30, 238))
        self.assertEqual(len(boxes), 1)

    def test_a_line_whose_box_takes_in_handwriting_that_was_not_read(self):
        written = text("身分證字號：", 30, 118)
        written["bbox"][2] = 420
        for image in (Image.new("RGB", (1000, 400), "white"), table(columns=(20, 520, 980))):
            boxes = [b for _, b in found(image, written)]
            self.assertTrue(any(b[0] <= 140 and b[2] >= 420 for b in boxes), boxes)

    def test_without_a_table(self):
        blank = Image.new("RGB", (1000, 400), "white")
        [(_, box)] = found(blank, LABEL)
        self.assertTrue(box[0] <= 122 and box[2] >= 360)
        boxes = [b for _, b in found(blank, LABEL, text("看不清楚", 240, 118), text("電話", 600, 118))]
        self.assertTrue(any(b[0] <= 240 and b[2] >= 312 for b in boxes))
        self.assertTrue(all(b[2] <= 600 for b in boxes))

    def test_small_boxes_for_the_digits_are_one_cell(self):
        # nothing was read in them, and the cell goes on to the wall at 700
        columns = (20, 220, *range(240, 640, 40), 700)
        [(kind, box)] = found(table(columns=columns, rows=(40, 100)), text("身分證字號", 30, 58))
        self.assertEqual(kind, "tw_id")
        self.assert_fills(box, (222, 42, 700, 100))

    def test_a_column_is_followed_down_a_page_that_is_not_straight(self):
        # the walls of the last row stand 10 pixels to the side of those of the first
        image = Image.new("RGB", (1000, 1100), "white")
        draw = ImageDraw.Draw(image)
        rows = range(40, 1041, 80)
        for x in (20, 220, 520, 900):
            draw.line((x, 40, x - 10, 1000), fill="black", width=3)
        for y in rows:
            draw.line((10, y, 900, y), fill="black", width=2)
        lines = [text("姓名", 60, 70), text("身分證字號", 240, 70), text("地址", 560, 70)]
        lines += [text("I190991542", 236, y + 30) for y in list(rows)[1:-2]]
        boxes = [f.box for f in analyze(image, reading(*lines, width=1000, height=1100), IDS)]
        for y in list(rows)[1:-2]:
            self.assertTrue(any(b[0] <= 236 and b[2] >= 416 and b[1] <= y + 30 and b[3] >= y + 54 for b in boxes), y)

    def test_a_seal_across_the_row_does_not_make_the_cell_taller(self):
        seal = line("試專", x0=400, y0=20, step=60, height=170)
        for _, box in found(table(), LABEL, text("Λ12З45", 240, 118), seal):
            self.assertGreaterEqual(box[1], 95)

    def test_other_labels(self):
        for label, kind in (("護照號碼", "passport"), ("Passport No.", "passport"), ("居留證號", "arc"),
                            ("國民身分證統一編號", "tw_id")):
            with self.subTest(label):
                self.assertEqual({k for k, _ in found(table(), text(label, 26, 118, step=15))}, {kind})

    def test_what_is_not_such_a_label_stays(self):
        for words in ("統一編號", "身分證影本", "請檢附身分證字號相關證明文件"):
            with self.subTest(words):
                self.assertEqual(found(table(), text(words, 26, 118, step=12), text("04595257", 240, 118)), [])

    def test_only_what_was_asked_for(self):
        self.assertEqual(found(table(), LABEL, options=Options(entities=("phone",))), [])


if __name__ == "__main__":
    unittest.main()
