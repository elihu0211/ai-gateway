"""The Chat Completions answer of the services: whole, or as the events of a stream. Standard library only.

A stream does not arrive word by word. The page is read first and the answer is then sent in one content chunk, so
that a client which asks for streaming works, and an error still has its HTTP status.
"""
from __future__ import annotations

import json
import time
import uuid
from collections.abc import Iterator, Mapping
from typing import Any

STREAM_TYPE = "text/event-stream"
STREAM_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


def completion(model: str, content: str, finish_reason: str = "stop", **extra: Any) -> dict[str, Any]:
    return {
        "id": f"chatcmpl-{uuid.uuid4().hex}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "choices": [{"index": 0, "message": {"role": "assistant", "content": content},
                     "finish_reason": finish_reason}],
        # nothing is counted in tokens, but clients expect the object
        "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
        **extra,
    }


def _event(data: Mapping[str, Any]) -> str:
    return f"data: {json.dumps(data, ensure_ascii=False)}\n\n"


def events(reply: Mapping[str, Any], options: Mapping[str, Any] | None = None) -> Iterator[str]:
    """`reply`: what completion() made; `options`: the request's `stream_options`."""
    head = {"id": reply["id"], "object": "chat.completion.chunk", "created": reply["created"], "model": reply["model"]}
    choice = reply["choices"][0]

    def chunk(delta: Mapping[str, Any], finish: str | None = None) -> str:
        return _event({**head, "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]})

    yield chunk({"role": "assistant", "content": ""})
    yield chunk({"content": choice["message"]["content"]})
    yield chunk({}, choice["finish_reason"])
    if (options or {}).get("include_usage") is True:
        yield _event({**head, "choices": [], "usage": reply["usage"]})
    yield "data: [DONE]\n\n"
