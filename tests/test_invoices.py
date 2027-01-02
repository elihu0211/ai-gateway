"""發票與收據擷取（services/ocr/src/pipeline/invoices/）。條碼字串取自財政部規格的範例，其餘全部為虛構。"""
import pathlib
import sys
import unittest
from decimal import Decimal
from typing import Any

import yaml

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "services" / "ocr" / "src"))

from pipeline import invoices  # noqa: E402
from pipeline.invoices.template import DEFAULT_PATH, Template  # noqa: E402

# 規格的範例：AB11223344、1020523、銷售額 0x144、總計 0x154
HEAD = b"AB11223344102052399990000014400000154000000000123456" + b"7ydXZt4LAN1UHN/j1juVcRA=="
SELLER = "04595257"  # 檢查碼相符的虛構號碼


def code(data, x=0, y=500):
    return invoices.Code(data, [x, y, x + 100, y + 100])


def line(text, x0, y0, x1=None, **extra):
    return {"text": text, "bbox": [x0, y0, x1 or x0 + 20 * len(text), y0 + 20], "confidence": 0.99, **extra}


class TaxId(unittest.TestCase):
    def test_the_check_digit(self):
        self.assertTrue(invoices.valid_tax_id(SELLER))
        self.assertFalse(invoices.valid_tax_id("12345678"))
        self.assertFalse(invoices.valid_tax_id("0459525"))

    def test_a_seven_in_the_seventh_place_counts_as_one_or_zero(self):
        self.assertTrue(invoices.valid_tax_id("10458570"))
        self.assertTrue(invoices.valid_tax_id("10458574"))
        self.assertTrue(invoices.valid_tax_id("10458575"))


class Codes(unittest.TestCase):
    def check(self, left, right):
        found, = invoices.parse_codes([code(HEAD + left), code(right, x=130)])
        self.assertEqual((found.number, found.date, found.net, found.total), ("AB11223344", "2013-05-23", 324, 340))
        self.assertEqual((found.buyer, found.seller), (None, "01234567"))
        self.assertEqual([(i.description, i.quantity, i.unit_price) for i in found.items],
                         [("乾電池", 1, 105), ("口罩", 1, 210), ("牛奶", 1, 25)])
        self.assertTrue(found.complete)

    def test_big5(self):
        self.check(":**********:3:3:0:乾電池:1:105:".encode("big5"), "**口罩:1:210:牛奶:1:25".encode("big5"))

    def test_utf8(self):
        self.check(":**********:3:3:1:乾電池:1:105:".encode(), "**口罩:1:210:牛奶:1:25".encode())

    def test_base64_split_anywhere(self):
        self.check(b":**********:3:3:2:5Lm+6Zu75rGg", b"**OjE6MTA1OuWPo+e9qToxOjIxMDrniZvlpbY6MToyNQ==")

    def test_a_character_split_between_the_two_codes(self):
        body = "乾電池:1:105:口罩:1:210:牛奶:1:25".encode()
        self.check(b":**********:3:3:1:" + body[:4], b"**" + body[4:] + b"   ")

    def test_fewer_items_in_the_codes_than_on_the_invoice(self):
        found, = invoices.parse_codes([code(HEAD + ":**********:1:3:1:乾電池:1:105".encode())])
        self.assertEqual((len(found.items), found.complete, found.listed), (1, False, 3))

    def test_a_foreign_seller(self):
        head = HEAD[:21] + b"0000000000000000" + HEAD[37:]
        found, = invoices.parse_codes(
            [code(head + ":**********:1:1:3:0000000000:0000016B63:訂閱:1:363.99".encode())])
        self.assertEqual((found.total, found.items[0].unit_price), (Decimal("363.99"), Decimal("363.99")))

    def test_other_codes_are_not_invoices(self):
        self.assertEqual(invoices.parse_codes([code(b"https://example.com"), code(b"**:loose")]), [])


def einvoice_lines(total="340"):
    return [line("虛構文具行", 100, 10), line("電子發票證明聯", 80, 60), line("AB-11223344", 90, 110),
            line("2013-05-23 10:00:00", 20, 150), line(f"總計 {total}", 250, 190), line("賣方 01234567", 20, 230),
            line("銷貨明細", 130, 700), line("乾電池", 20, 740), line("105 x 1", 180, 740, 260), line("105TX", 300, 740),
            line("口罩", 20, 780), line("210 x 1", 180, 780, 260), line("210TX", 300, 780),
            line("牛奶", 20, 820), line("25 x 1", 180, 820, 260), line("25TX", 300, 820),
            line("合計", 20, 860), line(total, 300, 860)]


class Page(unittest.TestCase):
    codes = [code(HEAD + ":**********:3:3:1:乾電池:1:105:".encode(), x=40, y=400),
             code("**口罩:1:210:牛奶:1:25".encode(), x=200, y=400)]

    def test_both_sources_agree(self):
        found, = invoices.of_page(einvoice_lines(), self.codes)
        self.assertEqual(found["kind"], "tw_einvoice")
        self.assertEqual(found["number"]["value"], "AB11223344")
        self.assertEqual((found["number"]["source"], found["number"]["review"]), ("qr", False))
        self.assertEqual(found["total_amount"], {"value": 340, "source": "qr", "bbox": [250, 190, 370, 210],
                                                 "review": False})
        self.assertEqual(found["seller"]["name"]["value"], "虛構文具行")
        self.assertEqual([item["amount"] for item in found["items"]], [105, 210, 25])
        self.assertEqual(found["warnings"], ["tax_id_invalid"])  # 規格範例的 01234567 過不了檢查碼

    def test_the_code_wins_over_a_misread_and_says_so(self):
        found, = invoices.of_page(einvoice_lines(total="840"), self.codes)
        self.assertEqual((found["total_amount"]["value"], found["total_amount"]["review"]), (340, True))
        self.assertIn("qr_text_differ", found["warnings"])

    def test_text_alone(self):
        found, = invoices.of_page(einvoice_lines())
        self.assertEqual((found["total_amount"]["value"], found["total_amount"]["source"]), (340, "text"))
        self.assertEqual(found["date"]["value"], "2013-05-23")
        self.assertEqual(len(found["items"]), 3)

    def test_a_uniform_invoice_with_a_table(self):
        lines = [line("統一發票（三聯式）", 100, 10), line("買受人：虛構科技股份有限公司", 20, 50),
                 line(f"統一編號：{SELLER}", 20, 80), line("中華民國115年1月5日", 300, 80),
                 line("品名", 20, 130, 80), line("數量", 200, 130), line("單價", 300, 130), line("金額", 400, 130),
                 line("原子筆", 20, 170), line("2", 210, 170, 225), line("30", 310, 170), line("60", 410, 170),
                 line("銷售額合計", 200, 300), line("60", 410, 300), line("營業稅", 200, 340), line("3", 410, 340),
                 line("總計", 200, 380), line("63", 410, 380), line("陸拾參元整", 100, 420)]
        found, = invoices.of_page(lines)
        self.assertEqual(found["kind"], "tw_uniform_invoice")
        self.assertEqual((found["buyer"]["tax_id"]["value"], found["seller"]["tax_id"]), (SELLER, None))
        self.assertEqual(found["buyer"]["name"]["value"], "虛構科技股份有限公司")
        self.assertEqual([found[name]["value"] for name in ("net_amount", "tax_amount", "total_amount")], [60, 3, 63])
        self.assertEqual(found["items"], [{"description": "原子筆", "quantity": 2, "unit_price": 30, "amount": 60,
                                           "source": "text", "review": False}])
        self.assertEqual(found["warnings"], [])

    def test_amounts_that_do_not_add_up(self):
        lines = [line("收據", 100, 10), line("銷售額合計 60", 20, 100), line("營業稅 3", 20, 140), line("總計 68", 20, 180)]
        found, = invoices.of_page(lines)
        self.assertEqual(found["warnings"], ["amounts_do_not_add_up"])
        self.assertTrue(found["total_amount"]["review"])

    def test_a_doubtful_line_marks_its_field(self):
        lines = [line("收據", 100, 10), line("總計 60", 20, 100, confidence=0.2)]
        self.assertTrue(invoices.of_page(lines)[0]["total_amount"]["review"])

    def test_other_documents_have_none(self):
        self.assertEqual(invoices.of_page([line("會議紀錄", 0, 0), line("總計 60", 0, 40)]), [])
        self.assertEqual(invoices.of_page([line("請保留收據", 0, 0)]), [])

    def test_a_sideways_page(self):
        width, height = 900, 500  # 轉正後是 500 x 900
        sideways = [{**one, "bbox": [width - one["bbox"][3], one["bbox"][0], width - one["bbox"][1], one["bbox"][2]]}
                    for one in einvoice_lines()]
        found, = invoices.of_page(sideways, turn=90, size=(width, height))
        self.assertEqual(found["total_amount"]["value"], 340)
        self.assertEqual(found["total_amount"]["bbox"], sideways[4]["bbox"])

    def test_a_tilted_page_is_read_row_by_row(self):
        def tilted(text, x0, y0, x1):
            drop = 0.05
            polygon = [[x0, y0 + drop * x0], [x1, y0 + drop * x1], [x1, y0 + 20 + drop * x1], [x0, y0 + 20 + drop * x0]]
            return {"text": text, "polygon": polygon,
                    "bbox": [x0, int(y0 + drop * x0), x1, int(y0 + 20 + drop * x1)]}

        lines = [tilted("收據", 100, 0, 200), tilted("品名", 0, 60, 80), tilted("數量", 400, 60, 460),
                 tilted("單價", 560, 60, 620), tilted("金額", 720, 60, 780), tilted("原子筆", 0, 100, 80),
                 tilted("2", 410, 100, 425), tilted("30", 570, 100, 600), tilted("60", 730, 100, 760),
                 tilted("合計", 560, 180, 620), tilted("60", 730, 180, 760)]
        found, = invoices.of_page(lines)
        self.assertEqual([(i["description"], i["quantity"], i["amount"]) for i in found["items"]], [("原子筆", 2, 60)])

    def test_the_seller_is_in_the_stamp_and_the_period_is_no_date(self):
        lines = [line("統一發票（二聯式）", 100, 0), line("115年07-08月", 100, 30), line("總計 63", 20, 100),
                 line("營業人蓋用統一發票專用章", 20, 200), line("虛構文具行", 40, 230), line(f"統一編號 {SELLER}", 40, 260)]
        found, = invoices.of_page(lines)
        self.assertEqual((found["seller"]["tax_id"]["value"], found["seller"]["name"]["value"]), (SELLER, "虛構文具行"))
        self.assertEqual((found["buyer"]["tax_id"], found["date"]), (None, None))

    def test_two_sheets_are_two_receipts(self):
        lines = [line("收據", 0, 0, sheet=1), line("總計 60", 0, 40, sheet=1),
                 line("收據", 500, 0, sheet=2), line("總計 70", 500, 40, sheet=2)]
        self.assertEqual([one["total_amount"]["value"] for one in invoices.of_page(lines)], [60, 70])


class RegisterReceipts(unittest.TestCase):
    def test_taxed_amounts_are_items(self):
        page = [line("虛構超市股份", 100, 10), line("收銀機統一發票", 80, 40), line("虛構超市股份有限公司", 60, 70),
                line("虛構豆漿", 20, 110), line("20TX", 300, 110), line("虛構門票", 20, 140), line("x2 $300T", 200, 170),
                line("合計 320", 20, 210), line("99T", 300, 240), *[line("備註", 20, 600)]]
        found, = invoices.of_page(page)
        self.assertEqual([(i["description"], i["quantity"], i["amount"]) for i in found["items"]],
                         [("虛構豆漿", None, 20), ("虛構門票", 2, 300)])
        name = found["seller"]["name"]
        self.assertEqual((name["value"], name["review"]), ("虛構超市股份有限公司", True))


class RegisterSlips(unittest.TestCase):
    """收銀機統一發票與 2012–13 年紙本電子發票的印法。"""
    HEAD = [line("中華民國104年7-8月份", 0, 0), line("收銀機統一發票", 0, 30)]

    def read(self, *lines):
        return invoices.of_page([*self.HEAD, *lines])

    def test_a_subtotal_stands_in_for_a_missing_total_and_says_so(self):
        found, = self.read(line("AB 12345678", 0, 60), line("小計", 0, 200), line("$610", 300, 200))
        self.assertEqual((found["total_amount"]["value"], found["total_amount"]["review"]), (610, True))

    def test_a_printed_total_wins_over_the_subtotal(self):
        found, = self.read(line("AB12345678", 0, 60), line("小計 352", 0, 200), line("合計 340", 0, 230))
        self.assertEqual((found["total_amount"]["value"], found["total_amount"]["review"]), (340, False))

    def test_the_amount_and_the_cash_taken_are_totals_of_a_slip_too(self):
        for printed in ("金額：27", "實收 27"):
            found, = self.read(line("AB12345678", 0, 60), line(printed, 0, 200))
            self.assertEqual(found["total_amount"]["value"], 27, printed)

    def test_the_subtotal_of_a_slip_is_not_its_amount_before_tax(self):
        found, = self.read(line("AB12345678", 0, 60), line("小計：45元", 0, 200))
        self.assertIsNone(found["net_amount"])
        found, = self.read(line("AB12345678", 0, 60), line("銷售額 43", 0, 170), line("合計 45", 0, 200))
        self.assertEqual(found["net_amount"]["value"], 43)

    def test_a_subtotal_elsewhere_is_not_a_total(self):
        self.assertEqual(invoices.of_page([line("收據", 0, 0), line("小計 60", 0, 30)]), [])

    def test_a_slip_whose_total_is_unreadable_is_still_a_document(self):
        found, = self.read(line("XJ84966026", 0, 60))
        self.assertEqual((found["number"]["value"], found["total_amount"]), ("XJ84966026", None))

    def test_a_heading_without_a_number_or_a_total_is_not(self):
        self.assertEqual(self.read(line("24220850", 0, 60)), [])

    def test_a_number_cut_between_its_letters_and_digits(self):
        found, = self.read(line("QM", 0, 60, 50), line("24913700", 200, 60), line("合計 25", 0, 200))
        self.assertEqual((found["number"]["value"], found["number"]["bbox"]), ("QM24913700", [0, 60, 360, 80]))

    def test_the_tax_id_printed_after_no(self):
        found, = self.read(line("AB12345678", 0, 60), line(f"NO .{SELLER}", 0, 90), line("合計 25", 0, 200))
        self.assertEqual(found["seller"]["tax_id"]["value"], SELLER)
        found, = self.read(line("AB12345678", 0, 60), line("NO.12345678", 0, 90), line("合計 25", 0, 200))
        self.assertIsNone(found["seller"]["tax_id"])  # 檢查碼不符的多半是流水號

    def test_a_year_of_the_republic_written_with_four_digits(self):
        found, = self.read(line("AB12345678", 0, 60), line("0109-02-01 12:20", 0, 90), line("合計 25", 0, 200))
        self.assertEqual(found["date"]["value"], "2020-02-01")


class Templates(unittest.TestCase):
    """config/invoices.yaml：寫錯就在載入時報錯；新的單據種類只改模板。"""

    def data(self) -> Any:
        return yaml.safe_load(DEFAULT_PATH.read_text(encoding="utf-8"))

    def test_mistakes_are_refused(self):
        def misspelt_key(data): data["kinds"][0]["unnamed_taxid"] = "seller"
        def unknown_strategy(data): data["kinds"][0]["seller_name"]["guess"] = ["above_headnig"]
        def unknown_items(data): data["items"] = ["tabel"]
        def broken_pattern(data): data["patterns"]["stamp"] = "("
        def missing_pattern(data): del data["patterns"]["stamp"]
        def no_such_kind(data): data["code_kind"] = "einvoice"

        for change in (misspelt_key, unknown_strategy, unknown_items, broken_pattern, missing_pattern, no_such_kind):
            data = self.data()
            change(data)
            with self.subTest(change.__name__), self.assertRaises(ValueError):
                Template.model_validate(data)

    def test_a_new_kind_of_document_needs_no_code(self):
        data = self.data()
        data["kinds"].append({"name": "parking_slip", "match": "停車繳費單", "number": ["printed"],
                              "amounts": {"total": ["應繳"]}})
        page = [line("停車繳費單", 0, 0), line("應繳 40", 0, 30)]
        found, = invoices.of_page(page, template=Template.model_validate(data))
        self.assertEqual((found["kind"], found["total_amount"]["value"]), ("parking_slip", 40))
        self.assertEqual(invoices.of_page(page), [])


class Headings(unittest.TestCase):
    FOOT = [line("中高鐵", 20, 600), line("退貨憑電子發票證明聯正本辦理", 20, 630), line("總計 59", 20, 200)]

    def seller(self, *top):
        found, = invoices.of_page([*top, line("電子發票證明聯", 60, 100), *self.FOOT])
        return found["seller"]["name"]

    def test_the_footer_sentence_is_not_the_heading(self):
        self.assertIsNone(self.seller(line("5", 100, 60)))

    def test_a_logo_the_chosen_reading_lost_comes_from_the_other_one(self):
        logo = {**line("5", 100, 60), "readings": {"pp_ocrv6": {"text": "7-ELEVEN"}, "sikadeer_flash": {"text": "5"}}}
        name = self.seller(logo)
        self.assertEqual((name["value"], name["review"]), ("7-ELEVEN", True))


class RegisteredName(unittest.TestCase):
    def seller(self, tax_id):
        page = [line("收據", 0, 0), line("虛構超商", 0, 30), line(f"統一編號 {tax_id}", 0, 60), line("總計 60", 0, 90)]
        found, = invoices.of_page(page, registered=lambda asked: {"value": f"虛構公司 {asked}"})
        return found["seller"]

    def test_it_is_added_beside_the_printed_name(self):
        seller = self.seller(SELLER)
        self.assertEqual(seller["registered_name"], {"value": f"虛構公司 {SELLER}"})
        self.assertEqual(seller["name"]["value"], "虛構超商")

    def test_a_doubtful_tax_id_is_not_looked_up(self):
        self.assertIsNone(self.seller("12345678")["registered_name"])


if __name__ == "__main__":
    unittest.main()
