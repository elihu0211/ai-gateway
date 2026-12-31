"""錯誤回應：OpenAI 的格式，加上跨版本不變的 `code`、重試是否有用，以及要等多久。各服務用它回應，閘道也把
LiteLLM 的回應改成同一格式（gateway/api_contract.py）。只用標準函式庫。"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

RATE_LIMITED = "rate_limited"  # 金鑰或團隊的上限，只有閘道知道；佇列已滿另有自己的代碼
_CODES = {400: "invalid_request", 401: "unauthenticated", 403: "permission_denied", 404: "not_found",
          408: "timeout", 409: "conflict", 413: "too_large", 415: "unsupported_media", 422: "invalid_request",
          429: "queue_full", 499: "client_closed", 502: "unavailable", 503: "unavailable"}
_RETRYABLE = ("queue_full", RATE_LIMITED, "unavailable")
_WAIT = "5"  # 秒數，用於會過去、但沒說何時的錯誤


def answer(status: int, message: str, headers: Mapping[str, str] | None = None, *, code: str | None = None,
           param: str | None = None) -> tuple[dict[str, Any], dict[str, str]]:
    """（主體, 標頭）。會過去的錯誤一定帶 Retry-After，主體中也重複一次。"""
    code = code or _CODES.get(status, "invalid_request" if status < 500 else "internal")
    sent = dict(headers or {})
    if code in _RETRYABLE:
        sent.setdefault("Retry-After", _WAIT)
    wait = sent.get("Retry-After", "")
    kind = "rate_limit_error" if status == 429 else "invalid_request_error" if status < 500 else "server_error"
    return {"error": {
        "message": message,
        "type": kind,
        "param": param,
        "code": code,
        "retryable": code in _RETRYABLE,
        "retry_after": int(wait) if wait.isdecimal() else None,
    }}, sent
