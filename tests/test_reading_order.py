"""偵測到的行以什麼順序交回（services/ocr/src/pipeline/layout.py）：橫列，或在分欄頁面上一欄接一欄，兩份文件並排時一
份接一份。

    uv run --locked --project services/ocr python -m unittest discover -s tests
"""
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "services" / "ocr" / "src"))

from pipeline.layout import page_order, reading_order  # noqa: E402

PROSE = "a line of running text"


def line(name, x0, y0, width, text=PROSE):
    return {"name": name, "text": text, "bbox": [x0, y0, x0 + width, y0 + 20]}


def column(name, x0, count=4, width=400, top=100, text=PROSE, pitch=30):
    """行距 `pitch` 的各行，除最後一行結束段落外都與欄同寬。"""
    return [line(f"{name}{i}", x0, top + pitch * i, width if i < count - 1 else width // 2, text) for i in range(count)]


def names(lines):
    return " ".join(line["name"] for line in reading_order(lines))


class Columns(unittest.TestCase):
    def test_two_columns_are_read_one_after_the_other(self):
        self.assertEqual(names(column("L", 0) + column("R", 450)), "L0 L1 L2 L3 R0 R1 R2 R3")

    def test_what_runs_across_the_page_stays_where_it_is(self):
        page = [line("title", 250, 20, 350, "a centred title"), *column("L", 0), *column("R", 450),
                line("between", 0, 230, 850), *column("l", 0, top=270), *column("r", 450, top=270),
                line("foot", 400, 420, 50, "7")]
        self.assertEqual(names(page), "title L0 L1 L2 L3 R0 R1 R2 R3 between l0 l1 l2 l3 r0 r1 r2 r3 foot")

    def test_three_columns(self):
        page = column("a", 0, width=250) + column("b", 300, width=250) + column("c", 600, width=250)
        self.assertEqual(names(page), "a0 a1 a2 a3 b0 b1 b2 b3 c0 c1 c2 c3")

    def test_columns_with_double_line_spacing(self):
        self.assertEqual(names(column("L", 0, pitch=60) + column("R", 450, pitch=60)), "L0 L1 L2 L3 R0 R1 R2 R3")

    def test_columns_of_unequal_length_and_lines_that_are_not_level(self):
        page = column("L", 0, count=6) + column("R", 450, count=3, top=112)
        self.assertEqual(names(page), "L0 L1 L2 L3 L4 L5 R0 R1 R2")


class Rows(unittest.TestCase):
    """只是看起來像分欄的內容照舊逐列讀。"""

    def test_lines_that_reach_into_each_other_are_still_one_under_the_other(self):
        """排得緊又略斜時，一行的框包含下一行的中點。"""
        page = [{"name": f"r{i}", "text": PROSE, "bbox": [40 - 10 * i, 100 + 22 * i, 640, 145 + 22 * i]} for i in range(4)]
        self.assertEqual(names(page), "r0 r1 r2 r3")

    def test_a_table_under_one_column_does_not_interleave_the_columns(self):
        cells = [line(f"c{row}{i}", 450 + 80 * i, 300 + 30 * row, 30, "1") for row in range(3) for i in range(4)]
        read = names(column("L", 0, count=12) + column("R", 450) + cells).split()
        self.assertEqual(read[:16], [f"L{i}" for i in range(12)] + [f"R{i}" for i in range(4)])

    def test_labels_and_their_values(self):
        page = []
        for i, (label, value) in enumerate((("Name", "Wang"), ("Address", "a long street address in a city"),
                                            ("Phone", "0900"), ("Remarks", "nothing to add to any of this"))):
            page += [line(f"k{i}", 0, 100 + 30 * i, 12 * len(label), label),
                     line(f"v{i}", 200, 100 + 30 * i, 12 * len(value), value)]
        self.assertEqual(names(page), "k0 v0 k1 v1 k2 v2 k3 v3")

    def test_items_and_their_amounts(self):
        page = []
        for i in range(4):
            page += [line(f"item{i}", 0, 100 + 30 * i, 400), line(f"sum{i}", 600, 100 + 30 * i, 80, "1,200")]
        self.assertEqual(names(page), "item0 sum0 item1 sum1 item2 sum2 item3 sum3")

    def test_a_table_whose_cells_vary_in_width(self):
        page = []
        for i, widths in enumerate(((390, 120), (150, 400), (380, 90), (110, 160))):
            page += [line(f"a{i}", 0, 100 + 30 * i, widths[0]), line(f"b{i}", 450, 100 + 30 * i, widths[1])]
        self.assertEqual(names(page), "a0 b0 a1 b1 a2 b2 a3 b3")

    def test_a_table_of_long_texts_with_space_between_its_rows(self):
        page = column("a", 0, pitch=80) + column("b", 450, pitch=80)
        self.assertEqual(names(page), "a0 b0 a1 b1 a2 b2 a3 b3")

    def test_short_cells_that_fill_their_columns(self):
        page = column("a", 0, text="12,000") + column("b", 450, text="34,000")
        self.assertEqual(names(page), "a0 b0 a1 b1 a2 b2 a3 b3")

    def test_two_lines_are_not_yet_a_column(self):
        self.assertEqual(names(column("L", 0, count=2) + column("R", 450, count=2)), "L0 R0 L1 R1")

    def test_one_column_and_nothing_at_all(self):
        self.assertEqual(names(column("L", 0)), "L0 L1 L2 L3")
        self.assertEqual(reading_order([]), [])

    def test_vertical_writing_still_goes_from_right_to_left(self):
        page = [{"name": name, "text": "vertical", "bbox": [x, 0, x + 20, 400]} for name, x in (("left", 0), ("right", 100))]
        self.assertEqual(names(page), "right left")

    def test_punctuation_found_on_its_own_does_not_turn_vertical_writing_into_rows(self):
        columns = [{"name": f"c{i}", "text": "答人生為什麼這問題", "bbox": [100 * i, 0, 100 * i + 60, 900]} for i in (0, 1, 2)]
        marks = [{"name": f"m{i}", "text": "。", "bbox": [100 * i + 62, 200, 100 * i + 80, 218]} for i in (0, 1, 2)]
        marks += [{"name": f"n{i}", "text": "0", "bbox": [100 * i + 62, 600, 100 * i + 80, 618]} for i in (0, 1)]
        self.assertEqual([name for name in names(columns + marks).split() if name[0] == "c"], ["c2", "c1", "c0"])

    def test_a_note_down_the_margin_does_not_turn_rows_into_columns(self):
        note = {"name": "note", "text": "write nothing here", "bbox": [900, 100, 920, 500]}
        self.assertEqual(names([*column("L", 0), note]), "L0 L1 L2 L3 note")


def receipt(name, x0, top, pitch, items, width=380):
    """中間是店名，左側品項、右側金額，以及總計。"""
    return [line(f"{name}shop", x0 + width / 2 - 60, top, 120, "a shop"),
            *(part for i in range(1, items + 1) for part in (
                line(f"{name}{i}", x0, top + pitch * i, 130, "an item"),
                line(f"{name}{i}$", x0 + width - 50, top + pitch * i, 50, "120"))),
            line(f"{name}thanks", x0 + 100, top + pitch * (items + 1), 180, "thank you")]


def page(name, x0, top=100, pitch=30, count=20, width=600):
    """帶標題的連續文字、各段的短結尾與頁碼。"""
    return [line(f"{name}head", x0, top, 150, "a heading"),
            *(line(f"{name}{i}", x0, top + pitch * i, width if i % 7 else 200) for i in range(1, count)),
            line(f"{name}no", x0 + width / 2, top + pitch * (count + 2), 20, "12")]


def columns_of(name, x0, count=8):
    """直排文字，第一行在右側。"""
    return [{"name": f"{name}{count - 1 - i}", "text": "答人生為什麼這問題", "bbox": [x0 + 60 * i, 100, x0 + 60 * i + 40, 900]}
            for i in range(count)]


def whole(lines, tables=()):
    return [line["name"] for line in page_order(lines, tables)]


class NothingRead(unittest.TestCase):
    def test_a_ruled_page_with_no_line_read_is_empty(self):
        table = [[0, 0, 100, 40], [100, 0, 200, 40]]
        self.assertEqual(page_order([], [table]), [])


class SideBySide(unittest.TestCase):
    """一張影像上的兩份文件，各自照單獨時的讀法，一份接一份。"""

    def assert_apart(self, *documents, tables=()):
        together = [line for document in documents for line in document]
        self.assertEqual(whole(together[::-1], tables), [name for document in documents for name in whole(document)])

    def assert_one(self, lines):
        self.assertEqual(whole(lines), names(lines).split())

    def test_two_receipts(self):
        self.assert_apart(receipt("a", 0, 100, 34, 9), receipt("b", 470, 131, 41, 7))

    def test_three_receipts(self):
        self.assert_apart(receipt("a", 0, 100, 34, 9), receipt("b", 470, 131, 41, 8), receipt("c", 940, 90, 37, 8))

    def test_two_pages_on_a_scanner(self):
        self.assert_apart(page("a", 0), page("b", 750, top=117, pitch=37, count=16))

    def test_a_spread_whose_rows_match(self):
        self.assert_apart(page("a", 0), page("b", 750))

    def test_a_spread_in_vertical_writing_goes_from_the_right_page_to_the_left_one(self):
        self.assert_apart(columns_of("right", 700), columns_of("left", 0))

    def test_a_page_in_vertical_writing_beside_one_in_rows(self):
        self.assert_apart(columns_of("a", 0), page("b", 700))

    def test_a_ruled_table_on_one_of_them_is_read_cell_by_cell(self):
        table = [(x0, 90 + 70 * i, x1, 160 + 70 * i) for i in range(6) for x0, x1 in ((0, 200), (200, 420))]
        left = [line(f"{name}{i}", x0, y + 70 * i, width, "a label") for i in range(6)
                for name, x0, y, width in (("k", 10, 100, 100), ("l", 10, 130, 100), ("v", 210, 115, 180))]
        right = page("b", 600, top=93, pitch=37, count=12)
        self.assertEqual(whole([*left, *right], [table]),
                         [*(f"{name}{i}" for i in range(6) for name in "klv"), *whole(right)])

    def test_the_left_one_is_read_first_when_it_is_taken_for_a_sheet_on_the_other(self):
        left = [{**part, "sheet": 2} for part in receipt("a", 0, 100, 34, 9)]
        right = [{**part, "sheet": 1} for part in receipt("b", 470, 131, 41, 7)]
        self.assert_apart(left, right)

    def test_a_receipt_on_a_bill_does_not_part_the_bill(self):
        bill = [{**part, "sheet": 1} for i in range(12) for part in (
            line(f"item{i}", 0, 100 + 40 * i, 300), line(f"sum{i}", 1000, 100 + 40 * i, 80, "1,200"))]
        above = [{**part, "sheet": 2} for part in receipt("r", 450, 113, 33, 10)]
        self.assertEqual(whole([*above, *bill]), [*names(bill).split(), *names(above).split()])

    def test_a_form_with_a_wide_gap(self):
        self.assert_one([part for i in range(12) for part in (
            line(f"k{i}", 0, 100 + 40 * i, 120, "a label"), line(f"v{i}", 1200, 101 + 40 * i, 90 + 30 * (i % 5), "a value"))])

    def test_a_form_with_empty_places(self):
        self.assert_one([part for i in range(14) for part in (
            line(f"k{i}", 0, 100 + 40 * i, 400), line(f"v{i}", 900, 100 + 40 * i, 380)) if part["name"][0] == "k" or i % 3])

    def test_a_table_with_single_lines_centred_beside_cells_of_two(self):
        self.assert_one([part for i in range(8) for part in (
            line(f"k{i}", 0, 113 + 80 * i, 300, "a label"), line(f"v{i}", 900, 100 + 80 * i, 400), line(f"w{i}", 900, 127 + 80 * i, 250))])

    def test_a_form_photographed_aslant(self):
        """它的列向右下傾 2 度：間隙另一側低了超過一行。"""
        lines = []
        for i in range(12):
            for name, x, width in ((f"k{i}", 0, 200), (f"v{i}", 1200, 300)):
                y, lean = 100 + 40 * i, 0.035
                corners = [(x, y + lean * x), (x + width, y + lean * (x + width)), (x + width, y + 20 + lean * (x + width)),
                           (x, y + 20 + lean * x)]
                lines.append({"name": name, "text": PROSE, "polygon": corners,
                              "bbox": [x, corners[0][1], x + width, corners[2][1]]})
        self.assertEqual(whole(lines), names(lines).split())

    def test_a_line_across_both_or_a_table_makes_one_page_of_them(self):
        lines = [*receipt("a", 0, 100, 34, 9), *receipt("b", 470, 131, 41, 7)]
        self.assert_one([line("title", 200, 20, 450), *lines])
        across = [(0, 0, 425, 90), (425, 0, 850, 90)]
        self.assertEqual(whole(lines, [across]), names(lines).split())

    def test_a_narrow_strip_beside_a_column_of_running_text_parts_columns_not_pages(self):
        other = [line(f"b{i}", 650, 111 + 41 * i, 600 if i % 2 else 100) for i in range(14)]
        self.assert_one([*page("a", 0), *other])
        self.assert_apart(page("a", 0), [{**part, "bbox": [part["bbox"][0] + 60, part["bbox"][1], part["bbox"][2] + 60,
                                                           part["bbox"][3]]} for part in other])

    def test_a_margin_note_beside_a_page(self):
        self.assert_one([*page("a", 0), *(line(f"note{i}", 700, 111 + 37 * i, 120, "a remark") for i in range(6))])


if __name__ == "__main__":
    unittest.main()
