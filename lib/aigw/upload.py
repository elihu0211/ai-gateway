"""送給服務的檔案：multipart/form-data，或以 base64 data URI 內嵌在 JSON 中。

接收的是標頭與 ASGI scope，不是 Request：lib/ 是用另一個環境的 Starlette 做型別檢查。
"""
from __future__ import annotations

import base64
from collections.abc import Mapping, MutableMapping, Sequence
from typing import Any

from fastapi import HTTPException
from starlette.datastructures import UploadFile
from starlette.requests import Request


def is_multipart(headers: Mapping[str, str]) -> bool:
    return headers.get("content-type", "").startswith("multipart/form-data")


async def read_form(scope: MutableMapping[str, Any], body: bytes,
                    lists: Sequence[str] = ()) -> tuple[dict[str, object], bytes]:
    """multipart 主體（已在大小限制內讀完）->（其他欄位, `file` 的位元組）。
    `lists` 列出的欄位可重複給，或只給一次、值以逗號分隔。"""
    async def replay() -> dict[str, object]:
        return {"type": "http.request", "body": body, "more_body": False}

    form = await Request(scope, replay).form(max_files=1, max_fields=64)
    try:
        upload = form.get("file")
        if not isinstance(upload, UploadFile):
            raise HTTPException(422, "file: a file is required")
        fields: dict[str, object] = {name: value for name, value in form.items() if name != "file"}
        for name in lists:
            if name in fields:
                fields[name] = [part.strip() for value in form.getlist(name) if isinstance(value, str)
                                for part in value.split(",") if part.strip()]
        return fields, await upload.read()
    finally:
        await form.close()


def decode_uri(uri: str) -> bytes:
    head, _, payload = uri.partition(",")
    if not (head.startswith("data:") and head.endswith(";base64")):
        raise HTTPException(400, "file must be an inline data:...;base64, URI, or a multipart upload")
    try:
        return base64.b64decode(payload, validate=True)
    except ValueError as error:  # binascii.Error 是其中一種；非 ASCII 的文字會引發另一種
        raise HTTPException(400, f"cannot decode file: {error}") from error
