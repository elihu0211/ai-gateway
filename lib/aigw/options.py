"""The options of Mistral's OCR API that a service does not have, and misspelt ones: none is dropped in silence."""
from __future__ import annotations

import json
from collections.abc import Collection, Mapping
from typing import Any, cast

from fastapi import HTTPException

# what a language model would write about a picture; nothing here makes up text
DESCRIPTIONS = "bbox_annotation_format"


def listed(value: str) -> list[Any]:
    """A field of a form that holds several values: `a,b` or `["a", "b"]`."""
    try:
        found: Any = json.loads(value)
    except ValueError:
        found = None
    return cast("list[Any]", found) if isinstance(found, list) else [part.strip() for part in value.split(",") if part.strip()]


def without_effect(options: Mapping[str, Any], kept: Collection[str] = ()) -> list[str]:
    """The names in `options`, for the answer to list. A default counts as not given, and `kept` are those that need
    no mention. One whose whole part of the answer would be missing is refused."""
    asked = [name for name, value in options.items() if value and name not in kept and value != {"type": "text"}]
    if DESCRIPTIONS in asked:
        raise HTTPException(400, f"{DESCRIPTIONS} is not supported: pictures are not described; "
                                 "document_annotation_format returns the fields of a form")
    return asked
