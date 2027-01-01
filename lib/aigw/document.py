"""`document.v1`：頁面上讀到什麼、塗掉什麼，都用同一個結構表示，見 docs/zh-TW/document-format.md。
由各服務本來就會產生的結果組成；只用標準函式庫。"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from typing import Any

SCHEMA = "document.v1"
# 信心值低於此值的行要由人看過。以 pp-ocr 量得，見 docs/zh-TW/ocr-evaluation.md 的
# 「Low confidence」。Apple Vision 有自己的尺度（0.3、0.5、1），不適用。
LOW_CONFIDENCE = 0.5
_WITH_LIMIT = ("pp-ocr", "hybrid-ocr", "auto-ocr")  # auto-ocr 的行就是 pp-ocr 讀到的行
_MARK = re.compile(r"⟦([^⟦⟧|]*)\|([^⟦⟧]*)⟧")


def _source(kind: str, data: bytes, pages: int) -> dict[str, Any]:
    return {"media_type": kind, "sha256": hashlib.sha256(data).hexdigest(), "page_count": pages}


def _source_of(uri: str, pages: int) -> dict[str, Any]:
    head, _, payload = uri.partition(",")
    try:
        data = base64.b64decode(payload)
    except (binascii.Error, ValueError):
        data = b""
    return _source(head.removeprefix("data:").removesuffix(";base64"), data, pages)


def _document(model: str, source: dict[str, Any], pages: list[dict[str, Any]], **extra: Any) -> dict[str, Any]:
    return {"schema": SCHEMA, "id": None, "status": "completed", "model": model, "source": source, "pages": pages,
            "review": [], "redactions": [], "output": None, "warnings": [], **extra}


def _page(number: int, width: int, height: int, **extra: Any) -> dict[str, Any]:
    return {"page": number, "status": "ok", "width": width, "height": height, "rotation": 0, "quality": None,
            "text": None, "markdown": None, "lines": [], "blocks": [], "fields": [], "model_versions": {},
            "error": None, **extra}


def _inside(box: Sequence[float], region: Sequence[float]) -> float:
    """`box` 落在 `region` 內的比例。"""
    across = min(box[2], region[2]) - max(box[0], region[0])
    down = min(box[3], region[3]) - max(box[1], region[1])
    area = (box[2] - box[0]) * (box[3] - box[1])
    return across * down / area if across > 0 and down > 0 and area > 0 else 0.0


def _sheet(part: Mapping[str, Any]) -> dict[str, int]:
    """紙張互相疊放時，某個東西在哪一張上。"""
    return {"sheet": part["sheet"]} if part.get("sheet") else {}


def _reason(line: Mapping[str, Any]) -> str:
    """某一行為什麼要由人看過。蓋住它的東西排第一：沒有任何讀取器能知道底下是什麼。"""
    if line.get("stamp") == "over":
        return "under_stamp"
    if line.get("cut_off"):
        return "cut_off"
    return "readers_disagree" if line.get("status") == "review" else line["contradicted"]


def _blocks(at: int, regions: Sequence[Mapping[str, Any]],
            lines: Sequence[Mapping[str, Any]], found: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """`found`：引擎給出的同一批行。"""
    blocks: list[dict[str, Any]] = [{"id": f"p{at}-b{number}", "type": region["type"], "bbox": region["bbox"],
                                     "line_ids": [], "html": region.get("html"), **_sheet(region)}
                                    for number, region in enumerate(regions, 1)]
    for line, read in zip(lines, found):
        # 便條壓在所在紙張的區塊上，上層紙張壓在最底層紙張的區塊上：單看位置分不出來
        shares = [_inside(line["bbox"], block["bbox"])
                  if (block["type"] == "note") == bool(read.get("note")) and _sheet(block) == _sheet(line) else 0.0
                  for block in blocks]
        if shares and max(shares) >= 0.5:
            blocks[shares.index(max(shares))]["line_ids"].append(line["id"])
    return blocks


def _fields(text: str, width: int, height: int, turned: bool) -> list[dict[str, Any]] | None:
    """`task=kv` 的欄位；模型輸出無法拆解時為 None。框的座標是轉正後頁面上的 0 到 999，因此被旋轉的頁面
    在這裡沒有框。"""
    try:
        found: list[Mapping[str, Any]] = json.loads(text)["fields"]
        out: list[dict[str, Any]] = []
        for field in found:
            value = str(field["value"])
            unsure = _MARK.fullmatch(value)
            box: Any = field.get("bbox")
            scaled = None if turned or not box else [round(box[0] * width / 999), round(box[1] * height / 999),
                                                     round(box[2] * width / 999), round(box[3] * height / 999)]
            out.append({"key": field["key"], "value": unsure[1] if unsure else value, "confidence": None,
                        "bbox": scaled, "review": unsure is not None})
        return out
    except (ValueError, KeyError, TypeError, IndexError):
        return None


def ocr(results: Sequence[Mapping[str, Any]], kind: str, data: bytes, task: str,
        numbers: Sequence[int] | None = None, count: int | None = None,
        stamp_fields: Sequence[str] = (), redact_entities: Sequence[str] = ()) -> dict[str, Any]:
    """一個檔案各頁的讀取結果（每頁即 chat 端點的 `json_object` 內容）-> 一份文件。
    `numbers` 與 `count`：是檔案的哪幾頁、檔案共幾頁；省略表示全部。
    `stamp_fields`：要檢查是否蓋章的位置；有任何一個時，文件就有 `stamps` 與 `stamp_checks`。
    `redact_entities`：要找的個資種類；有任何一個時，文件會列出它們，所以沒有 `redactions` 代表一個都沒找到。"""
    numbers = numbers or range(1, len(results) + 1)
    read = [_read_page(at, result, task) for at, result in zip(numbers, results)]
    warnings = [entry for _, _, noted in read for entry in noted]
    extra = _asked_for(numbers, results, stamp_fields, redact_entities)
    warnings += extra.pop("warnings", [])
    extra.update(_invoices(numbers, results))
    return _document(results[0]["engine"], _source(kind, data, count or len(read)), [page for page, _, _ in read],
                     review=[entry for _, review, _ in read for entry in review], warnings=warnings, **extra)


def _asked_for(numbers: Sequence[int], results: Sequence[Mapping[str, Any]], stamp_fields: Sequence[str],
               redact_entities: Sequence[str]) -> dict[str, Any]:
    """文件中針對所要求的蓋章與個資檢查放了什麼，包含相關警告。"""
    found: dict[str, Any] = _stamps(numbers, results, stamp_fields) if stamp_fields else {}
    if redact_entities:
        found["redact_entities"] = list(dict.fromkeys(redact_entities))
        found["redactions"] = [{"page": at, **place} for at, result in zip(numbers, results)
                               for place in result["redactions"]]
        # 只用規則判斷：認得其他姓名與地址的模型不會在這裡呼叫
        found["warnings"] = [{"page": at, "code": code}
                             for kind, code in (("name", "names_unchecked"), ("address", "addresses_unchecked"))
                             if kind in redact_entities for at in numbers]
    return found


def _invoices(numbers: Sequence[int], results: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """讀到的發票與收據；沒有時文件不帶 `invoices`。"""
    found = [{"page": at, **invoice} for at, result in zip(numbers, results) for invoice in result.get("invoices", [])]
    return {"invoices": found} if found else {}


def _stamps(numbers: Sequence[int], results: Sequence[Mapping[str, Any]], fields: Sequence[str]) -> dict[str, Any]:
    """找到的每一枚章，以及每個欄位各一筆檢查。同一標籤出現在多處（也可能跨頁）時，一筆代表全部：
    取第一個沒蓋章的那一處。"""
    found = [{"id": f"p{at}-s{number}", "page": at, "bbox": stamp["bbox"], "color": stamp["color"],
              "confidence": None}
             for at, result in zip(numbers, results) for number, stamp in enumerate(result.get("stamps", []), 1)]
    checks: list[dict[str, Any]] = []
    for field in dict.fromkeys(fields):
        places: list[Mapping[str, Any]] = [{**place, "page": at} for at, result in zip(numbers, results)
                                           for place in result.get("stamp_places", []) if place["field"] == field]
        surest = min((place["way"] for place in places), default=0)
        places = [place for place in places if place["way"] == surest]
        if not places:
            checks.append({"field": field, "status": "unknown", "page": None, "label": None, "bbox": None,
                           "stamp_ids": [], "review": True})
            continue
        place = min(places, key=lambda place: ("missing", "unknown", "stamped").index(place["status"]))
        checks.append({"field": field, "status": place["status"], "page": place["page"], "label": place["label"],
                       "bbox": place["bbox"], "stamp_ids": [f"p{place['page']}-s{at + 1}" for at in place["stamps"]],
                       "review": place["status"] != "stamped"})
    return {"stamps": found, "stamp_checks": checks}


def _doubtful(engine: str | None, read: Mapping[str, Any]) -> bool:
    """單憑一行或一個欄位的信心值，是否就足以要求檢查。"""
    confidence = read.get("confidence")
    return engine in _WITH_LIMIT and confidence is not None and confidence < LOW_CONFIDENCE


def _read_page(at: int, result: Mapping[str, Any],
               task: str) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    """（頁面、它的覆核項目、它的警告）"""
    width, height = result["width"], result["height"]
    read: Sequence[Mapping[str, Any]] = result.get("lines", [])
    lines: list[dict[str, Any]] = []
    review: list[dict[str, Any]] = []
    for number, line in enumerate(read, 1):
        disputed = line.get("status") == "review" or "contradicted" in line
        doubtful = not disputed and _doubtful(result.get("engine"), line)
        # 兩個讀取器比對的結果：pp-ocr 只有一個讀取器，仍會給章下的行 `review` 狀態
        status = line.get("status") if "readings" in line else None
        lines.append({"id": f"p{at}-l{number}", "text": line["text"], "confidence": line.get("confidence"),
                      "status": status, "review": disputed or doubtful, "bbox": line["bbox"],
                      "polygon": line.get("polygon"), "writing": None, "words": line.get("words", []),
                      **({"chars": line["chars"]} if "chars" in line else {}), **_sheet(line)})
        if disputed:
            review.append({"page": at, "line_id": f"p{at}-l{number}",
                           "reason": _reason(line),
                           "alternatives": [{"text": reading["text"], "source": source}
                                            for source, reading in line.get("readings", {}).items()]})
        elif doubtful:
            review.append({"page": at, "line_id": f"p{at}-l{number}", "reason": "low_confidence", "alternatives": []})
    content: str = result["text"]
    if result.get("routed_to") == "paddleocr-vl":  # auto-ocr：代表整頁的是視覺模型的文字，不是各行
        text = content
    elif "lines" in result:
        text = "\n".join(line["text"] for line in lines)
    else:  # 完整模型：沒有行，它的疑點以標記寫在文字裡
        text = _MARK.sub(r"\1", content)
        review += [{"page": at, "line_id": None, "reason": "readers_disagree",
                    "alternatives": [{"text": found[1], "source": None}, {"text": found[2], "source": None}]}
                   for found in _MARK.finditer(content)]
    warnings = [{"page": at, "code": "truncated"}] if result.get("stop", "eos") != "eos" else []
    warnings += [{"page": at, **warning} for warning in result.get("warnings", [])]
    if result.get("decoder") in ("busy", "failed", "absent"):
        warnings.append({"page": at, "code": f"decoder_{result['decoder']}"})
    if result.get("routed_to") == "paddleocr-vl":
        warnings.append({"page": at, "code": "vision_model_text"})
    elif str(result.get("route_reason", "")).startswith("fallback:"):  # 被判定為困難，而視覺模型沒有回答
        warnings.append({"page": at, "code": "vision_model_failed"})
    # markdown 與 json 會帶著自己的內容；kv 的內容在它的文字裡
    fields = _fields(content, width, height, bool(result.get("rotation"))) if task == "kv" else [
        {**field, "review": field["review"] or _doubtful(result.get("engine"), field)} for field in result.get("fields", [])]
    if fields is None:
        warnings.append({"page": at, "code": "fields_unreadable"})
    page = _page(at, width, height, rotation=result.get("rotation", 0), quality=result.get("quality"),
                 text=None if task == "kv" else text,
                 markdown=content if task == "markdown" else None, lines=lines,
                 blocks=_blocks(at, result.get("regions", []), lines, read),
                 fields=fields or [],
                 model_versions=result.get("model_versions", {}))
    return page, review, warnings


def of_job(job: Mapping[str, Any], rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """文件 API 一件已完成的工作與它存下的頁面 -> 一份文件。失敗的頁面沒有尺寸。"""
    pages: list[dict[str, Any]] = []
    review: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    for row in rows:
        if row["status"] == "completed" and row["result"]:
            # 存下的頁面沒記是哪個引擎讀的；工作紀錄有記
            read = {"engine": job["model"], **json.loads(row["result"])}
            page, doubts, noted = _read_page(row["number"], read, job["task"])
            review += doubts
            warnings += noted
        else:
            error = {"type": "server_error", "code": "page_failed", "message": row["error"] or "not read",
                     "retryable": False, "retry_after": None}
            page = {**_page(row["number"], 0, 0), "status": "failed", "width": None, "height": None, "error": error}
        pages.append(page)
    source = {"media_type": job["media_type"], "sha256": job["sha256"], "page_count": job["pages"]}
    asked: Mapping[str, Any] = json.loads(job["options"]) if job.get("options") else {}
    done = [(row["number"], json.loads(row["result"])) for row in rows
            if row["status"] == "completed" and row["result"]]
    extra = _asked_for([at for at, _ in done], [result for _, result in done], asked.get("stamp_fields", ()),
                       asked.get("redact_entities", ()))
    warnings += extra.pop("warnings", [])
    extra.update(_invoices([at for at, _ in done], [result for _, result in done]))
    if rows:
        warnings += [{"page": rows[0]["number"], "code": f"ignored_{name}"} for name in asked.get("ignored", ())]
    return {**_document(job["model"], source, pages, review=review, warnings=warnings, **extra),
            "id": job["id"], "status": job["status"]}


def redacted(result: Mapping[str, Any], uri: str) -> dict[str, Any]:
    """去識別化服務的回應 -> 一份文件。只有位置：讀到的內容一概不在裡面。"""
    reports: list[Mapping[str, Any]] = result["pages"] or [{"page": 1, "width": result["width"],
                                                            "height": result["height"], "review": result["review"],
                                                            "truncated": result["truncated"],
                                                            "name_model": result.get("name_model"),
                                                            "address_model": result.get("address_model")}]
    warnings = [{"page": report["page"], "code": code} for report in reports
                for code, holds in (("truncated", report["truncated"]), ("unsettled_lines", report["review"] > 0),
                                    ("names_unchecked", report.get("name_model") is False),
                                    ("addresses_unchecked", report.get("address_model") is False))
                if holds]
    produced: str | None = result["image"] or result["pdf"]
    output = None
    if produced is not None:
        output = {"media_type": "image/png" if result["image"] else "application/pdf", "data": produced}
    return _document(
        "redact", _source_of(uri, len(reports)), [_page(r["page"], r["width"], r["height"]) for r in reports],
        redactions=[{"page": f.get("page", 1), "type": f["type"], "source": f["source"], "bbox": f["box"]}
                    for f in result["findings"]],
        output=output, warnings=warnings)
