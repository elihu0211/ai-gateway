"""Mistral OCR API 有、但某服務沒有的選項，以及拼錯的選項：沒有一個會被默默丟掉。"""
from __future__ import annotations

import json
from collections.abc import Collection, Mapping
from typing import Any, cast

from fastapi import HTTPException

# 語言模型對圖片會寫的描述；這裡沒有任何東西會編造文字
DESCRIPTIONS = "bbox_annotation_format"


def listed(value: str) -> list[Any]:
    """表單中可帶多個值的欄位：`a,b` 或 `["a", "b"]`。"""
    try:
        found: Any = json.loads(value)
    except ValueError:
        found = None
    return cast("list[Any]", found) if isinstance(found, list) else [part.strip() for part in value.split(",") if part.strip()]


def without_effect(options: Mapping[str, Any], kept: Collection[str] = ()) -> list[str]:
    """`options` 中的名稱，供回應列出。等於預設值者視為未給，`kept` 是不必提及的名稱。若某選項會讓回應缺少
    一整個部分，就拒絕。"""
    asked = [name for name, value in options.items() if value and name not in kept and value != {"type": "text"}]
    if DESCRIPTIONS in asked:
        raise HTTPException(400, f"{DESCRIPTIONS} is not supported: pictures are not described; "
                                 "document_annotation_format returns the fields of a form")
    return asked
