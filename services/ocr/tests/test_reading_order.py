"""The order a ruled table is read in: cell by cell, row by row.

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
from pipeline.structure import ruled_tables  # noqa: E402

# two columns and two rows of cells; the left cell of the first row holds two lines, the right one a line between them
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


if __name__ == "__main__":
    unittest.main()
