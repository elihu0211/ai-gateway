"""Mistral 的 OCR API，也就是閘道自己的 /v1/ocr 所講的格式：LiteLLM 把上傳轉成 `document`，頁碼從 0 起算，並期望取回
`index`、`markdown` 與 `usage_info`。回應仍是加上這些欄位的 document.v1 物件，因此兩種 API 的呼叫端讀到相同的行、框與疑
點。

本服務沒有的選項，若缺少它會使回答少了整個部分則拒絕，否則在 `warnings` 中指名（lib/aigw/options.py）。
"""
from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from typing import Any, Literal

from fastapi import HTTPException
from pydantic import BaseModel, Field

from annotation import Annotation

_INDEXES = re.compile(r"\s*\d{1,9}(\s*-\s*\d{1,9})?\s*(,\s*\d{1,9}(\s*-\s*\d{1,9})?\s*)*")
# 有版面的每個回答都含 `blocks`，`id` 只是為請求命名
KEPT = ("include_blocks", "id")


class Source(BaseModel):
    """`document`：data URI 形式的檔案，放在其型別指名的欄位。"""
    type: Literal["document_url", "image_url"]
    document_url: str | None = Field(default=None, description=(
        "PDF 用 data:application/pdf;base64,...。不收 http(s) 位址"))
    image_url: str | None = Field(default=None, description=(
        "影像用 data:image/png;base64,...。不收 http(s) 位址"))

    def uri(self) -> str:
        uri = self.document_url if self.type == "document_url" else self.image_url
        if not uri:
            raise HTTPException(422, f"document.{self.type}: a data URI is required")
        return uri


def one_based(pages: str | int | list[int] | None) -> str | None:
    """Mistral 的頁面索引（從 0 起算）-> 本服務寫法的相同頁面：[0, 2]、"0-2,4" 或 3。"""
    if pages is None:
        return None
    if isinstance(pages, int):
        pages = [pages]
    spec = pages if isinstance(pages, str) else ",".join(map(str, pages))
    if not _INDEXES.fullmatch(spec):
        raise HTTPException(400, 'with `document`, pages are indexes and ranges from 0, such as "0-2,4" or [0, 1]')
    return re.sub(r"\d+", lambda index: str(int(index[0]) + 1), re.sub(r"\s", "", spec))


def _block(block: Mapping[str, Any], texts: Mapping[str, str]) -> dict[str, Any]:
    left, top, right, bottom = (round(at) for at in block["bbox"])
    return {**block, "top_left_x": left, "top_left_y": top, "bottom_right_x": right, "bottom_right_y": bottom,
            "content": block["html"] or "\n".join(texts[line] for line in block["line_ids"]),
            **({"image_id": block["id"]} if block["type"] == "image" else {})}


def answer(document: Mapping[str, Any], dpi: int, size: int, ignored: Sequence[str],
           annotation: Annotation | None = None) -> dict[str, Any]:
    """帶 Mistral 回答欄位的 `document.v1`；`ignored` 是沒有作用的選項。"""
    read: Sequence[Mapping[str, Any]] = document["pages"]
    pages: list[dict[str, Any]] = []
    for page in read:
        texts = {line["id"]: line["text"] for line in page["lines"]}
        pages.append({**page, "index": page["page"] - 1, "images": [],
                      # 那裡永不為 null：沒有 Markdown 的 task 給純文字
                      "markdown": page["markdown"] if page["markdown"] is not None else page["text"] or "",
                      "blocks": [_block(block, texts) for block in page["blocks"]],
                      "dimensions": {"dpi": dpi, "width": page["width"], "height": page["height"]}})
    warnings = [*document["warnings"], *({"page": read[0]["page"], "code": f"ignored_{name}"} for name in ignored)]
    annotated = None
    if annotation:
        filled, noted = annotation.fill(read)
        annotated = json.dumps(filled, ensure_ascii=False)  # 那裡也是字串
        warnings += noted
    return {**document, "pages": pages, "warnings": warnings, "document_annotation": annotated,
            "usage_info": {"pages_processed": len(pages), "doc_size_bytes": size}}
