"""公開 API 只有一套約定，不論請求走 LiteLLM 的哪一條路由。

LiteLLM 回報服務的錯誤有三種方式：原樣傳回（/v1/documents）、當成文字放在它自己的訊息裡，或
拆散到它自己的欄位（/v1/chat/completions），`code` 放 HTTP 狀態碼，`Retry-After` 則改用別的名稱。它自己的
錯誤又是另一種樣子。這裡把它們全部改成 lib/aigw/errors.py 的錯誤格式；帶有請求 ID 的回應，也以
`x-request-id` 提供，這是 OpenAI SDK 讀取的名稱。

LiteLLM 自帶的 /v1/ocr 與 /ocr 不看設定都會存在。讀檔案只有 /v1/documents 一條路，所以這裡把它們拿掉，回 404。

gateway/run.sh 在 LITELLM_WORKER_STARTUP_HOOKS 指定 `install`：回應中不可透露的內容先移除
（hide_internals.py）。若 LiteLLM 已沒有這裡需要的東西，就不啟動。
"""
import ast
import http.client
import json
import re
import sys
from collections.abc import Awaitable, Callable, Mapping, MutableMapping
from typing import Any

from aigw import errors
from hide_internals import OF_THE_BODY, App, Message, Send, plain

# 文件列出的路由；Admin UI 與 LiteLLM 的其他 API 維持其用戶端預期的回應
PUBLIC = re.compile(r"(?:/v1)?/(?:chat/completions|models)|/v1/documents(?:/.*)?")
# LiteLLM 在服務訊息外面包的文字
BEFORE = re.compile(r"litellm\.\w+: (?:\w+(?: Error)?: )?(?:(?:\w+(?:Exception|Error))? - )?")
AFTER = "\n\nLiteLLM: model group "

# 不是任何服務寫的錯誤所用的代碼。500 是 LiteLLM 得不到回應的情況，例如服務重啟中
OWN = {429: errors.RATE_LIMITED, 500: "unavailable"}

# LiteLLM 自帶、本閘道不提供的路由
REMOVED = ("/v1/ocr", "/ocr")


def said(text: str) -> Mapping[str, Any]:
    """回應主體中的錯誤物件，或以該文字為訊息的錯誤物件。"""
    try:
        found = json.loads(text)
    except ValueError:
        found = text
    for name in ("detail", "error"):
        if isinstance(found, dict):
            found = found.get(name, found)
    if isinstance(found, dict) and isinstance(found.get("message"), str):
        return found
    return {"message": found if isinstance(found, str) else json.dumps(found, ensure_ascii=False)}


def unwrapped(error: Mapping[str, Any]) -> Mapping[str, Any]:
    """從 LiteLLM 組出的訊息中取出服務原本寫的錯誤；其他情況原樣回傳。"""
    before = BEFORE.match(error["message"])
    if before is None:
        return error
    message = error["message"][before.end():]
    message = message.rpartition(AFTER)[0] or message
    spread = error.get("provider_specific_fields")
    if isinstance(spread, dict) and "retryable" in spread:
        return {**spread, "message": message}
    if message.startswith("("):  # "(429, '{...}')"，即 Python 印出的形式
        try:
            _, body = ast.literal_eval(message)
            return said(body)
        except (ValueError, SyntaxError, TypeError, MemoryError, RecursionError):
            pass
    return {**error, "message": message}


def contract(status: int, text: str, headers: Mapping[str, str]) -> tuple[bytes, dict[str, str]]:
    """一個錯誤的（主體, 要設定的標頭）。`headers` 的名稱為小寫。"""
    error = unwrapped(said(text))
    # 只有服務會寫 `retryable`，也只有它的 `code` 是我們的代碼：LiteLLM 的 code 是 HTTP 狀態碼
    code = error.get("code") if "retryable" in error else OWN.get(status)
    wait = headers.get("retry-after") or headers.get("llm_provider-retry-after")
    param = error.get("param")
    body, sent = errors.answer(status, error["message"] or http.client.responses.get(status, "error"),
                               {"Retry-After": wait} if wait else None, code=code if isinstance(code, str) else None,
                               param=param if isinstance(param, str) else None)
    return json.dumps(body, ensure_ascii=False).encode(), sent


def under_contract(app: App) -> App:
    """包住 `app`，讓公開路由的錯誤與請求 ID 符合文件，並讓 REMOVED 的路由回 404。"""
    async def call(scope: MutableMapping[str, Any], receive: Callable[[], Awaitable[Message]], send: Send) -> None:
        if scope["type"] == "http" and scope["path"] in REMOVED:
            body, sent = contract(404, "not found", {})
            headers = {**sent, "content-type": "application/json", "content-length": str(len(body))}
            await send({"type": "http.response.start", "status": 404,
                        "headers": [(name.lower().encode(), value.encode("latin-1")) for name, value in headers.items()]})
            await send({"type": "http.response.body", "body": body})
            return
        if scope["type"] != "http" or not PUBLIC.fullmatch(scope["path"]):
            await app(scope, receive, send)
            return
        held: Message | None = None  # 錯誤的開頭，直到全部文字到齊
        text = bytearray()

        async def rewritten(message: Message) -> None:
            nonlocal held
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                asked = [value for name, value in headers if name.lower() == b"x-litellm-call-id"]
                if asked:
                    headers = [pair for pair in headers if pair[0].lower() != b"x-request-id"]
                    headers.append((b"x-request-id", asked[0]))
                message = {**message, "headers": headers}
                if message["status"] >= 400:
                    held = message
                    return
            elif held is not None:
                text.extend(message.get("body", b""))
                if message.get("more_body"):
                    return
                given = {name.lower().decode("latin-1"): value.decode("latin-1") for name, value in held["headers"]}
                body, sent = contract(held["status"], plain(held, bytes(text)).decode("utf-8", "replace"), given)
                replaced = OF_THE_BODY | {name.lower().encode() for name in sent}
                headers = [pair for pair in held["headers"] if pair[0].lower() not in replaced]
                headers += [(name.lower().encode(), value.encode("latin-1")) for name, value in sent.items()]
                headers += [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]
                await send({**held, "headers": headers})
                held = None
                message = {"type": "http.response.body", "body": body}
            await send(message)

        await app(scope, receive, rewritten)

    return call


def install() -> None:
    app = sys.modules["litellm.proxy.proxy_server"].app
    if getattr(app, "middleware_stack", None) is None:
        raise RuntimeError("LiteLLM's app has no middleware stack to wrap: callers would see its errors as they are")
    app.middleware_stack = under_contract(app.middleware_stack)
