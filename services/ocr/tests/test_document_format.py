"""document.v1 對照其發布的 schema、頁面選取，以及 documents API 的 document.v1。

    uv run --project services/ocr python -m unittest discover -s services/ocr/tests
"""
import io
import json
import pathlib
import sys
import unittest
from typing import Any

import numpy as np
import zxingcpp
from PIL import Image

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "lib"), str(ROOT / "services" / "ocr" / "src"), str(ROOT / "services" / "ocr")]

import jobs  # noqa: E402
from aigw import document, errors  # noqa: E402
from aigw.queueing import Rejected  # noqa: E402
from documents.render import select_pages  # noqa: E402
from pipeline import invoices  # noqa: E402

SCHEMA = json.loads((ROOT / "docs" / "document.v1.schema.json").read_text())
TYPES: dict[str, Any] = {"object": dict, "array": list, "string": str, "integer": int, "number": (int, float),
                         "boolean": bool, "null": type(None)}


def check(value: Any, schema: dict, where: str = "$") -> None:
    """schema 檔案使用的關鍵字；服務的相依套件中沒有 schema 驗證器。"""
    if "anyOf" in schema:
        for choice in schema["anyOf"]:
            try:
                return check(value, choice, where)
            except AssertionError:
                pass
        raise AssertionError(f"{where}: {value!r} fits none of the choices")
    assert "const" not in schema or value == schema["const"], f"{where}: {value!r}"
    assert "enum" not in schema or value in schema["enum"], f"{where}: {value!r}"
    if "type" in schema:
        assert isinstance(value, TYPES[schema["type"]]), f"{where}: {value!r} is not {schema['type']}"
    for name in schema.get("required", []):
        assert name in value, f"{where}.{name} is missing"
    for name, inner in schema.get("properties", {}).items():
        if name in value:
            check(value[name], inner, f"{where}.{name}")
    if "properties" in schema:
        assert set(value) <= set(schema["properties"]), f"{where}: not in the schema: {set(value) - set(schema['properties'])}"
    for index, item in enumerate(value if "items" in schema else []):
        check(item, schema["items"], f"{where}[{index}]")


READ = {"width": 100, "height": 50, "text": "⟦甲|乙⟧", "engine": "pp-ocr", "model_versions": {"m": None},
        "regions": [{"type": "text", "bbox": [0, 0, 100, 50]}],
        "lines": [{"text": "甲", "confidence": 0.5, "status": "review", "bbox": [0, 0, 10, 10], "readings": {}}]}
JOB = {"id": "doc_1", "status": "failed", "model": "pp-ocr", "task": "text", "media_type": "application/pdf",
       "sha256": "00", "pages": 2}


class Format(unittest.TestCase):
    def test_places_to_be_stamped(self):
        def page(*places, stamps=1):
            return {**READ, "stamps": [{"bbox": [0, 0, 9, 9], "color": color} for color in ("red", "blue")[:stamps]], "stamp_places": [
                {"field": field, "way": way, "label": "章", "status": status, "stamps": at, "bbox": [0, 0, 20, 9]}
                for field, way, status, at in places]}

        out = document.ocr([page(("甲", 0, "stamped", [0]), ("乙", 0, "stamped", [0]), ("丙", 1, "missing", [])),
                            page(("乙", 0, "missing", []), ("丙", 0, "stamped", [1]), stamps=2)],
                           "image/tiff", b"x", "markdown", [2, 5], 9, ["甲", "乙", "丙", "丁", "甲"])
        check(out, SCHEMA)
        self.assertEqual([(stamp["id"], stamp["color"]) for stamp in out["stamps"]],
                         [("p2-s1", "red"), ("p5-s1", "red"), ("p5-s2", "blue")])
        self.assertEqual([(found["field"], found["status"], found["page"], found["stamp_ids"], found["review"])
                          for found in out["stamp_checks"]],
                         [("甲", "stamped", 2, ["p2-s1"], False),
                          ("乙", "missing", 5, [], True),  # 兩個位置中有一個沒有
                          ("丙", "stamped", 5, ["p5-s2"], False),  # 較貼切的標籤
                          ("丁", "unknown", None, [], True)])
        self.assertNotIn("stamps", document.ocr([READ], "image/png", b"x", "text"))

    def test_invoices_are_there_only_when_one_was_read(self):
        lines = [{"text": text, "confidence": 0.99, "bbox": [0, top, 90, top + 10]}
                 for text, top in (("收據", 0), ("總計 60", 20))]
        out = document.ocr([{**READ, "lines": lines, "invoices": invoices.of_page(lines)}], "image/png", b"x", "text")
        check(out, SCHEMA)
        self.assertEqual([(one["page"], one["kind"], one["total_amount"]["value"]) for one in out["invoices"]],
                         [(1, "receipt", 60)])
        self.assertNotIn("invoices", document.ocr([READ], "image/png", b"x", "text"))

    def test_the_codes_are_read_from_the_page(self):
        head = b"AB11223344115010599990000003c0000003f00000000" b"04595257" + b"A" * 22 + b"=="
        code = zxingcpp.create_barcode(head + ":**********:1:1:1:原子筆:2:30".encode(), zxingcpp.BarcodeFormat.QRCode)
        page = Image.new("L", (600, 600), 255)
        page.paste(Image.fromarray(np.asarray(code.to_image(scale=4))), (50, 300))
        uploaded = io.BytesIO()
        page.save(uploaded, "PNG")
        found, = jobs.invoices((uploaded.getvalue(), {"lines": [
            {"text": "電子發票證明聯", "bbox": [0, 0, 200, 30]}, {"text": "總計 63", "bbox": [0, 40, 200, 70]}]}))
        self.assertEqual((found["number"]["value"], found["number"]["source"]), ("AB11223344", "qr"))
        self.assertEqual((found["date"]["value"], found["total_amount"]["value"]), ("2026-01-05", 63))
        self.assertEqual(found["items"][0]["description"], "原子筆")

    def test_an_ocr_reading_fits_the_schema(self):
        out = document.ocr([READ], "image/png", b"x", "text")
        check(out, SCHEMA)
        self.assertEqual(out["pages"][0]["blocks"][0]["line_ids"], ["p1-l1"])
        self.assertEqual([entry["reason"] for entry in out["review"]], ["readers_disagree"])

    def test_a_line_under_a_stamp_says_so(self):
        out = document.ocr([{**READ, "lines": [{**READ["lines"][0], "stamp": "over"}]}], "image/png", b"x", "text")
        check(out, SCHEMA)
        self.assertEqual(out["review"], [{"page": 1, "line_id": "p1-l1", "reason": "under_stamp", "alternatives": []}])

    def test_what_covers_a_line_or_contradicts_it_is_the_reason(self):
        for more, reason in (({"cut_off": True}, "cut_off"), ({"cut_off": True, "stamp": "over"}, "under_stamp"),
                             ({"contradicted": "sheet_amounts_differ"}, "readers_disagree"),
                             ({"contradicted": "sheet_amounts_differ", "status": "agreed"}, "sheet_amounts_differ")):
            out = document.ocr([{**READ, "lines": [{**READ["lines"][0], **more}],
                                 "warnings": [{"code": "sheet_amounts_differ", "labels": ["總計"]}]}], "image/png", b"x", "text")
            check(out, SCHEMA)
            self.assertEqual([entry["reason"] for entry in out["review"]], [reason])
            self.assertTrue(out["pages"][0]["lines"][0]["review"])
            self.assertEqual(out["warnings"], [{"page": 1, "code": "sheet_amounts_differ", "labels": ["總計"]}])

    def test_lines_blocks_and_fields_name_their_sheet(self):
        line, whole = {**READ["lines"][0], "status": "agreed"}, [0, 0, 100, 50]
        field = {"key": "總計", "value": "甲", "confidence": 0.9, "bbox": whole, "review": False, "sheet": 2}
        out = document.ocr([{**READ, "fields": [field], "lines": [{**line, "sheet": 1}, {**line, "sheet": 2},
                                                                   {**line, "sheet": 1, "note": 1}],
                             "regions": [{"type": "text", "bbox": whole, "sheet": 1}, {"type": "text", "bbox": whole, "sheet": 2},
                                         {"type": "note", "bbox": whole, "sheet": 1}]}], "image/png", b"x", "markdown")
        check(out, SCHEMA)
        page = out["pages"][0]
        self.assertEqual([part["sheet"] for part in (*page["lines"], *page["blocks"], *page["fields"])], [1, 2, 1, 1, 2, 1, 2])
        self.assertEqual([block["line_ids"] for block in page["blocks"]], [["p1-l1"], ["p1-l2"], ["p1-l3"]])
        self.assertNotIn("sheet", document.ocr([READ], "image/png", b"x", "text")["pages"][0]["lines"][0])

    def test_a_line_read_with_low_confidence_is_for_a_person(self):
        def flags(engine: str, confidence: float | None) -> tuple[bool, bool, list[str]]:
            line = {"text": "甲", "confidence": confidence, "bbox": [0, 0, 10, 10]}
            field = {"key": "姓名", "value": "甲", "confidence": confidence, "bbox": [0, 0, 10, 10], "review": False}
            out = document.ocr([{**READ, "engine": engine, "text": "甲", "lines": [line], "fields": [field]}],
                               "image/png", b"x", "markdown")
            check(out, SCHEMA)
            page = out["pages"][0]
            return page["lines"][0]["review"], page["fields"][0]["review"], [entry["reason"] for entry in out["review"]]

        for engine in ("pp-ocr", "hybrid-ocr", "auto-ocr"):
            self.assertEqual(flags(engine, 0.49), (True, True, ["low_confidence"]))
            self.assertEqual(flags(engine, 0.5), (False, False, []))
        self.assertEqual(flags("apple-vision", 0.3), (False, False, []))  # 另一種比例尺
        self.assertEqual(flags("pp-ocr", None), (False, False, []))

    def test_a_page_of_a_job_is_held_to_the_same_limit(self):
        stored = {name: value for name, value in READ.items() if name != "engine"}  # job 不會儲存它
        stored["lines"] = [{"text": "甲", "confidence": 0.49, "bbox": [0, 0, 10, 10]}]
        rows = [{"number": 1, "status": "completed", "error": None, "result": json.dumps(stored)}]
        for model, reasons in (("pp-ocr", ["low_confidence"]), ("hybrid-ocr", ["low_confidence"]),
                               ("auto-ocr", ["low_confidence"]), ("apple-vision", [])):
            with self.subTest(model=model):
                out = document.of_job({**JOB, "model": model}, rows)
                check(out, SCHEMA)
                self.assertEqual([entry["reason"] for entry in out["review"]], reasons)

    def test_a_page_says_when_the_vision_model_wrote_it_or_could_not(self):
        for route, reason, codes in (("paddleocr-vl", "blurry_fax", ["vision_model_text"]),
                                     ("pp-ocr", "fallback:low_line_confidence", ["vision_model_failed"]),
                                     ("pp-ocr", "fast_ok", [])):
            with self.subTest(route=route, reason=reason):
                read = {**READ, "engine": "auto-ocr", "lines": [], "routed_to": route, "route_reason": reason}
                out = document.ocr([read], "image/png", b"x", "text")
                check(out, SCHEMA)
                self.assertEqual(out["warnings"], [{"page": 1, "code": code} for code in codes])

    def test_a_disputed_line_is_listed_once(self):
        line = {**READ["lines"][0], "confidence": 0.1}
        out = document.ocr([{**READ, "engine": "hybrid-ocr", "lines": [line]}], "image/png", b"x", "text")
        self.assertEqual([entry["reason"] for entry in out["review"]], ["readers_disagree"])

    def test_a_line_says_how_the_two_readers_compare(self):
        def read(engine: str, **line: Any) -> tuple[str | None, bool]:
            out = document.ocr([{**READ, "engine": engine, "lines": [{"text": "甲", "bbox": [0, 0, 10, 10], **line}]}],
                               "image/png", b"x", "text")
            check(out, SCHEMA)
            found = out["pages"][0]["lines"][0]
            return found["status"], found["review"]

        for status, confidence, review in (("agreed", 0.9, False), ("resolved", 0.9, False), ("review", 0.9, True),
                                           ("agreed", 0.49, True), ("resolved", 0.49, True)):  # 以 `review` 為最終依據
            with self.subTest(status=status, confidence=confidence):
                self.assertEqual(read("hybrid-ocr", status=status, confidence=confidence, readings={}), (status, review))
        for engine in ("pp-ocr", "apple-vision"):  # 只有一個讀取器：沒有可比較的對象
            self.assertEqual(read(engine, confidence=0.9), (None, False))
        # pp-ocr 把印章下的行標給人工，且仍只有一個讀取器
        self.assertEqual(read("pp-ocr", confidence=0.9, status="review", stamp="over"), (None, True))

    def test_the_fields_of_a_layout_and_of_the_full_model(self):
        field = {"key": "甲", "value": "乙", "confidence": None, "bbox": [0, 0, 10, 10], "review": False}
        out = document.ocr([{**READ, "fields": [field]}], "image/png", b"x", "markdown")
        check(out, SCHEMA)
        self.assertEqual(out["pages"][0]["fields"], [field])
        full = {name: value for name, value in READ.items() if name not in ("lines", "regions")}
        for text, fields, codes in (('{"fields": [{"key": "甲", "value": "⟦乙|?⟧", "bbox": [0, 0, 999, 999]}]}',
                                     [{**field, "bbox": [0, 0, 100, 50], "review": True}], []),
                                    ('{"fields": [{"key": "甲"}]}', [], ["fields_unreadable"])):
            out = document.ocr([{**full, "text": text}], "image/png", b"x", "kv")
            check(out, SCHEMA)
            self.assertEqual((out["pages"][0]["fields"], [entry["code"] for entry in out["warnings"]]), (fields, codes))

    def test_a_redaction_fits_the_schema(self):
        result = {"pages": [], "width": 10, "height": 10, "review": 0, "truncated": False, "image": None, "pdf": None,
                  "findings": [{"type": "name", "source": "rules", "box": [0, 0, 1, 1]}]}
        check(document.redacted(result, "data:image/png;base64,AA=="), SCHEMA)

    def test_a_job_with_a_failed_page_fits_the_schema(self):
        rows = [{"number": 3, "status": "completed", "error": None, "result": json.dumps(READ)},
                {"number": 5, "status": "failed", "error": "cannot render", "result": None}]
        out = document.of_job(JOB, rows)
        check(out, SCHEMA)
        self.assertEqual((out["id"], out["status"], out["source"]["page_count"]), ("doc_1", "failed", 2))
        self.assertEqual([page["page"] for page in out["pages"]], [3, 5])
        self.assertEqual(out["pages"][1]["error"]["code"], "page_failed")
        self.assertEqual(out["review"][0]["line_id"], "p3-l1")


class Pages(unittest.TestCase):
    def test_numbers_and_ranges(self):
        self.assertEqual(select_pages("5,1-3,2", 9), [1, 2, 3, 5])
        self.assertEqual(select_pages(None, 2), [1, 2])

    def test_what_is_refused(self):
        for spec in ("", "0", "3-1", "1-", "a", "4", "1-99999999999"):
            with self.assertRaises(Rejected, msg=spec):
                select_pages(spec, 3)


class Errors(unittest.TestCase):
    def test_code_and_whether_to_try_again(self):
        self.assertEqual(errors.answer(429, "busy", {"Retry-After": "7"}),
                         ({"error": {"message": "busy", "type": "rate_limit_error", "param": None, "code": "queue_full",
                                     "retryable": True, "retry_after": 7}}, {"Retry-After": "7"}))
        for status, code, passes in ((500, "internal", False), (415, "unsupported_media", False),
                                     (408, "timeout", False), (502, "unavailable", True), (503, "unavailable", True)):
            body, headers = errors.answer(status, "x")
            self.assertEqual((body["error"]["code"], body["error"]["retryable"]), (code, passes))
            self.assertEqual(headers, {"Retry-After": "5"} if passes else {})  # 通過的一定會說明時間
            self.assertEqual(body["error"]["retry_after"], 5 if passes else None)


if __name__ == "__main__":
    unittest.main()
