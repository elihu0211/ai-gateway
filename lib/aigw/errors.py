"""An error answer: the OpenAI shape, plus a `code` that does not change between releases, whether trying again can
help, and how long to wait. The services answer with it, and the gateway puts what LiteLLM says in the same shape
(gateway/api_contract.py). Standard library only."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

RATE_LIMITED = "rate_limited"  # the limit of a key or a team, which only the gateway knows; a full queue has its own
_CODES = {400: "invalid_request", 401: "unauthenticated", 403: "permission_denied", 404: "not_found",
          408: "timeout", 409: "conflict", 413: "too_large", 415: "unsupported_media", 422: "invalid_request",
          429: "queue_full", 499: "client_closed", 502: "unavailable", 503: "unavailable"}
_RETRYABLE = ("queue_full", RATE_LIMITED, "unavailable")
_WAIT = "5"  # seconds, for an error that passes and does not say when


def answer(status: int, message: str, headers: Mapping[str, str] | None = None, *, code: str | None = None,
           param: str | None = None) -> tuple[dict[str, Any], dict[str, str]]:
    """(the body, the headers). An error that passes always has a Retry-After, repeated in the body."""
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
