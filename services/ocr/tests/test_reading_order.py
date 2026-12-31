"""框線表格：讀取順序一格一格、一列一列；跨格的行框在欄線切開。

    uv run --project services/ocr python -m unittest discover -s services/ocr/tests
"""
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "lib"), str(ROOT / "services" / "ocr" / "src"), str(ROOT / "services" / "ocr")]

import cv2  # noqa: E402
import numpy as np  # noqa: E402

from pipeline.layout import page_order  # noqa: E402
from pipeline.structure import ruled_tables, split_at_rules  # noqa: E402

# 兩欄兩列的儲存格；第一列左格有兩行，右格有一行落在兩者之間
CELLS = [(100, 100, 400, 200), (400, 100, 700, 200), (100, 200, 400, 300), (400, 200, 700, 300)]


def line(text, x, y):
    return {"text": text, "bbox": [x, y, x + 100, y + 30]}


LINES = [line("總施工", 150, 110), line("代碼", 500, 135), line("面積", 150, 160), line("甲", 150, 235),
         line("乙", 500, 235)]


def read(lines, tables):
    return [found["text"] for found in page_order(lines, tables)]


class ReadingOrderTests(unittest.TestCase):
    def test_a_cell_of_two_lines_stays_in_one_piece(self):
        self.assertEqual(read(LINES, []), ["總施工", "代碼", "面積", "甲", "乙"])
        self.assertEqual(read(LINES, [CELLS]), ["總施工", "面積", "代碼", "甲", "乙"])

    def test_a_table_stays_between_the_text_above_and_below_it(self):
        lines = [line("頁尾", 100, 400), *LINES, line("標題", 100, 20)]
        self.assertEqual(read(lines, [CELLS]), ["標題", "總施工", "面積", "代碼", "甲", "乙", "頁尾"])

    def test_tables_side_by_side_or_text_level_with_one_are_read_by_row(self):
        lines = [*LINES, line("旁註", 800, 135)]
        self.assertEqual(read(lines, [CELLS]), read(lines, []))

    def test_ruled_tables_finds_the_cells_but_not_the_frame_around_the_page(self):
        page = np.full((600, 900, 3), 255, np.uint8)
        cv2.rectangle(page, (20, 20), (880, 580), (0, 0, 0), 2)
        for x0, y0, x1, y1 in CELLS:
            cv2.rectangle(page, (x0, y0), (x1, y1), (0, 0, 0), 2)
        tables = ruled_tables(page, 30)
        self.assertEqual([len(table) for table in tables], [4])


def quad(x0, y0, x1, y1):
    return np.array([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], np.float32)


class SplitAtRulesTests(unittest.TestCase):
    TABLE = [(100, 100, 397, 200), (403, 100, 700, 200)]

    def split(self, polygon, table=TABLE):
        return [(piece[0][0], piece[1][0]) for piece in split_at_rules(polygon, [table])]

    def test_a_line_over_two_cells_is_cut_at_the_rule_between_them(self):
        self.assertEqual(self.split(quad(150, 130, 600, 160)), [(150, 397), (403, 600)])

    def test_every_rule_it_crosses_cuts_it(self):
        three = [*self.TABLE, (706, 100, 900, 200)]
        self.assertEqual(self.split(quad(150, 130, 850, 160), three), [(150, 397), (403, 700), (706, 850)])

    def test_a_tilted_line_keeps_its_slope(self):
        tilted = np.array([(150, 130), (650, 140), (650, 170), (150, 160)], np.float32)
        first, second = split_at_rules(tilted, [self.TABLE])
        self.assertAlmostEqual(float(first[1][1]), 130 + 10 * (397 - 150) / 500, places=3)
        self.assertAlmostEqual(float(second[0][1]), 130 + 10 * (403 - 150) / 500, places=3)

    def test_what_is_not_two_cells_of_text_stays_whole(self):
        for polygon in (quad(150, 130, 410, 160),  # 只有偵測框的外擴壓過欄線
                        quad(150, 320, 600, 350),  # 在表格外
                        quad(380, 110, 420, 190),  # 直欄
                        quad(20, 130, 350, 160)):  # 跨的是表格外框
            self.assertEqual(len(split_at_rules(polygon, [self.TABLE])), 1)
        self.assertEqual(len(split_at_rules(quad(150, 130, 600, 160), [[(100, 100, 700, 200)]])), 1)  # 合併儲存格


if __name__ == "__main__":
    unittest.main()
