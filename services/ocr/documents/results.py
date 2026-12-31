"""回傳給呼叫端的內容：工作狀態，以及 JSON、純文字或 Markdown 形式的文字。
僅用標準函式庫。
"""
from __future__ import annotations

import collections
import json
import re
from typing import Any

# 會把一行辨識文字變成標題、清單、引用或表格的字元
_MARKDOWN = re.compile(r"^(\s*)([#>*+\-|]|\d+(?=[.)]))")
# 引擎寫出的不確定位置
_MARK = re.compile(r"⟦[^⟦⟧]*⟧")
# 用哪些模型不對外：主金鑰以外的回應拿掉這些欄位，文字裡的引擎名稱也換掉
_UNSHOWN = frozenset({"model", "model_versions", "engine", "routed_to", "route_reason", "readings", "decoder"})
_ENGINES = re.compile(r"(?i)\b(?:hybrid-ocr|auto-ocr|apple[-_]vision|pp[-_]?ocr(?!\w*_pages)[\w-]*|sikadeer[\w-]*|"
                      r"paddle[\w-]*|uzhi[\w-]*)")


def veiled(text: str) -> str:
    return _ENGINES.sub("the reader", text)


def public(value: Any) -> Any:
    """一般金鑰看到的內容。`metadata` 是呼叫端自己的資料，原樣保留。"""
    if isinstance(value, list):
        return [public(item) for item in value]
    if not isinstance(value, dict):
        return value
    shown = {}
    for name, item in value.items():
        if name in _UNSHOWN:
            continue
        if name == "metadata":
            shown[name] = item
        elif name == "source" and isinstance(item, str) and _ENGINES.match(item):
            shown[name] = None  # 覆核項目的讀法來自哪個讀取器
        elif name in ("error", "message") and isinstance(item, str):
            shown[name] = veiled(item)
        else:
            shown[name] = public(item)
    return shown


def to_check(result: dict) -> list[dict]:
    """人工仍需在一頁上檢查的項目：[{line, text, bbox}]。

    有文字行的結果（CTC 讀取器）列出仍有爭議、被遮蓋，或與另一個金額或日期矛盾的行。完整模型的結果沒有行：文字中每個 ⟦…⟧
    連同前後文列出，未正常結束的讀取也一樣（第 0 行）。
    """
    if "lines" in result:
        return [{"line": index, "text": line["marked"], "bbox": line["bbox"]}
                for index, line in enumerate(result["lines"], 1) if line.get("status") == "review" or "contradicted" in line]
    places = [{"line": index, "text": line[max(0, found.start() - 20):found.end() + 20], "bbox": None}
              for index, line in enumerate(result.get("text", "").split("\n"), 1) for found in _MARK.finditer(line)]
    if result.get("stop", "eos") != "eos":
        places.append({"line": 0, "bbox": None,
                       "text": f"the reading did not finish (stop={result['stop']}); compare with the page"})
    return places


def metadata(job: dict) -> dict:
    """呼叫端隨上傳送來的資料，用以在自家紀錄中找到該文件。"""
    return json.loads(job["metadata"]) if job.get("metadata") else {}


def summary(job: dict, completed: int, failed: int, review: int) -> dict:
    """不含各頁狀態的工作，即清單所給的形式。"""
    return {
        "id": job["id"], "object": "document", "status": job["status"], "model": job["model"], "task": job["task"],
        "filename": job["filename"], "bytes": job["bytes"], "metadata": metadata(job),
        "pages": {"total": job["pages"], "completed": completed, "failed": failed},
        "review_lines": review,
        "error": job["error"],
        "created_at": int(job["created"]), "updated_at": int(job["updated"]), "expires_at": int(job["expires"]),
    }


def document(job: dict, pages: list[dict]) -> dict:
    count = {status: sum(p["status"] == status for p in pages) for status in ("completed", "failed")}
    return {**summary(job, count["completed"], count["failed"], sum(p["review"] for p in pages)),
            "page_status": [{"page": p["number"], "status": p["status"], "review_lines": p["review"],
                             "error": p["error"]} for p in pages]}


def _read(pages: list[dict]) -> list[dict]:
    return [{**(json.loads(p["result"]) if p["result"] else {}),
             "page": p["number"], "status": p["status"], "error": p["error"]} for p in pages]


def as_json(job: dict, pages: list[dict]) -> dict:
    read = _read(pages)
    review = [{"page": page["page"], **place} for page in read for place in to_check(page)]
    out = {"id": job["id"], "object": "document.result", "status": job["status"], "model": job["model"],
           "task": job["task"], "metadata": metadata(job), "error": job["error"], "pages": read, "review": review}
    if job["task"] == "redact":  # 與同步端點相同的兩個欄位
        out["findings"] = [{**found, "page": page["page"]} for page in read for found in page.get("findings", [])]
        out["counts"] = dict(collections.Counter(found["type"] for found in out["findings"]))
    return out


def as_text(pages: list[dict]) -> str:
    """頁面以換頁字元分隔，同 pdftotext；失敗的頁面留空。"""
    return "\f".join(page.get("text", "") for page in _read(pages))


def as_markdown(job: dict, pages: list[dict]) -> str:
    sections = []
    for page in _read(pages):
        body = [f"## 第 {page['page']} 頁"]
        if page["status"] != "completed":
            body.append(f"> 本頁未完成：{page['error'] or page['status']}")
        elif job["task"] == "markdown":
            body.append(page.get("text", ""))  # 已是 Markdown
        elif page.get("text"):
            # 行尾兩個空格，讓每個辨識行在算繪後仍是一行
            body.append("  \n".join(_MARKDOWN.sub(_escape, line) for line in page["text"].split("\n")))
        if page.get("routed_to") == "paddleocr-vl":
            body.append("> 本頁文字由視覺模型寫出，不是逐行辨識的結果。")
        if page.get("review"):
            body.append(f"> 本頁有 {page['review']} 處待覆核（不確定的字以 `⟦甲|乙⟧` 標記；被印章、紙張蓋到或金額日期對不上的行不一定有標記）。")
        sections.append("\n\n".join(body))
    return "\n\n".join(sections) + "\n"


def _escape(match: re.Match) -> str:
    indent, mark = match.groups()
    # 數字保留其數位；反斜線放在後面的點之前
    return f"{indent}{mark}\\" if mark[0].isdigit() else f"{indent}\\{mark}"
