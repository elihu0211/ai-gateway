"""各服務的 Chat Completions 回應：整份回傳，或拆成串流事件。只用標準函式庫。

串流不是逐字送達。先讀完整頁，再把答案放在一個內容區塊送出，讓要求串流的用戶端能運作，錯誤也仍有自己的
HTTP 狀態碼。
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
        # 沒有任何東西以 token 計算，但用戶端預期有這個物件
        "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
        **extra,
    }


def _event(data: Mapping[str, Any]) -> str:
    return f"data: {json.dumps(data, ensure_ascii=False)}\n\n"


def events(reply: Mapping[str, Any], options: Mapping[str, Any] | None = None) -> Iterator[str]:
    """`reply`：completion() 產生的內容；`options`：請求的 `stream_options`。"""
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
