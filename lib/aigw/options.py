"""表單與請求中的選項：多值欄位的寫法，以及拼錯或沒有作用的欄位不會被默默丟掉。"""
from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any, cast


def listed(value: str) -> list[Any]:
    """表單中可帶多個值的欄位：`a,b` 或 `["a", "b"]`。"""
    try:
        found: Any = json.loads(value)
    except ValueError:
        found = None
    return cast("list[Any]", found) if isinstance(found, list) else [part.strip() for part in value.split(",") if part.strip()]


def without_effect(options: Mapping[str, Any]) -> list[str]:
    """`options` 中有給值的名稱，供回應列出。"""
    return [name for name, value in options.items() if value]
