"""服務與資料庫在哪裡監聽、閘道版本與其健康檢查，只留給管理者。

LiteLLM 把服務位址與它的版本放在兩個回應標頭，把服務或資料庫的位址放在某些錯誤的文字裡，也把服務位址放在
模型資訊、失敗的健康檢查與花費紀錄中，而一般金鑰可以讀這些。它自己控制標頭的開關
（`litellm_settings.include_litellm_headers`）會丟掉所有 x-litellm-* 標頭，連請求 ID 與金鑰的上限也一起
丟。這裡改為包住它的 app，因此涵蓋兩個公開入口；其中 WireGuard 無法改寫回應。

GET /health 會讓每個模型實際工作，且不受金鑰速率限制，所以這裡也拒絕其他人呼叫。

管理者（master key、Admin UI）拿到 LiteLLM 原樣寫出的回應，所以這裡不會妨礙閘道的運作或除錯。例外是上傳到
/v1/documents：LiteLLM 不對它做驗證（config.yaml 中的 `auth: false`），所以不知道呼叫端是不是管理者。錯誤的
完整文字也在閘道紀錄中。gateway/run.sh 在 LITELLM_WORKER_STARTUP_HOOKS 指定 `install`：LiteLLM 在每個
worker 收到第一個請求前執行它，失敗時不啟動。
"""
import gzip
import inspect
import json
import re
import sys
from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any

Message = MutableMapping[str, Any]
Send = Callable[[Message], Awaitable[None]]
App = Callable[[MutableMapping[str, Any], Callable[[], Awaitable[Message]], Send], Awaitable[None]]

HIDDEN = frozenset({b"x-litellm-model-api-base", b"x-litellm-version"})
ADMINS = frozenset({"platform_admin", "platform_viewer"})  # LiteLLM 的 proxy_admin 與 proxy_admin_viewer
# 所有服務與資料庫都監聽 loopback，所以提到它的文字等於說出它們在哪裡
LOOPBACK = re.compile(rb"(?:127\.0\.0\.1|localhost|\[::1\]|::1\b)(?:(?::|', )\d+)?")  # 連接埠跟著主機一起處理
# 列出服務或送往服務之內容的回應：保留原本的結構，拿掉位址
LISTINGS = re.compile(r"/model/info$|^/(health|spend/logs)(/|$)")
ADMIN_ROUTES = frozenset({"/health"})  # /health/liveliness 與 /health/readiness 不呼叫任何模型，保持開放
MESSAGE = "The gateway could not complete this request. The reason is in the gateway's log."
OF_THE_BODY = frozenset({b"content-type", b"content-length", b"content-encoding"})


def is_admin(scope: MutableMapping[str, Any]) -> bool:
    """LiteLLM 是否已驗證出管理者。它在回應之前記下呼叫端身分：沒有該紀錄的請求就不是管理者的。"""
    principal = scope["state"].get("principal")
    return not ADMINS.isdisjoint(getattr(principal, "roles", ()))


def plain(start: Message, body: bytes) -> bytes:
    """回應的文字。呼叫端接受 gzip 時，LiteLLM 會壓縮較長的回應。"""
    encodings = [value for name, value in start["headers"] if name.lower() == b"content-encoding"]
    return gzip.decompress(body) if encodings == [b"gzip"] else body


def without_address(start: Message, body: bytes, listing: bool) -> tuple[Message, bytes]:
    """回應原樣回傳，除非文字提到 loopback 位址：此時清單在該處改寫 `hidden`，錯誤則換成自己的訊息。"""
    text = plain(start, body)
    if not LOOPBACK.search(text):
        return start, body
    if listing:
        body = LOOPBACK.sub(b"hidden", text)
    else:
        error = {"message": MESSAGE, "type": "internal_server_error", "param": None, "code": str(start["status"])}
        body = json.dumps({"error": error}).encode()
    headers = [pair for pair in start["headers"] if pair[0].lower() not in OF_THE_BODY]
    headers += [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]
    return {**start, "headers": headers}, body


def hiding(app: App) -> App:
    """包住 `app`，對管理者以外的所有人回應時，去掉隱藏的標頭，錯誤與清單中也不含 loopback 位址。"""
    async def call(scope: MutableMapping[str, Any], receive: Callable[[], Awaitable[Message]], send: Send) -> None:
        if scope["type"] != "http":
            await app(scope, receive, send)
            return
        scope.setdefault("state", {})  # LiteLLM 記錄呼叫端是誰的位置
        listing = LISTINGS.search(scope["path"]) is not None
        held: Message | None = None  # 要檢查的回應開頭，直到全部文字到齊
        text = bytearray()

        async def filtered(message: Message) -> None:
            nonlocal held
            if message["type"] == "http.response.start" and not is_admin(scope):
                headers = [pair for pair in message.get("headers", []) if pair[0].lower() not in HIDDEN]
                message = {**message, "headers": headers}
                # 只有這些：呼叫端自己的輸入可能寫到這種位址，從頁面讀出的文字也可能
                if listing or message["status"] >= 500:
                    held = message
                    return
            elif held is not None:
                text.extend(message.get("body", b""))
                if message.get("more_body"):
                    return
                start, body = without_address(held, bytes(text), listing)
                held = None
                await send(start)
                message = {"type": "http.response.body", "body": body}
            await send(message)

        await app(scope, receive, filtered)

    return call


def keep_for_administrators(checks: Any, refused: Callable[[int, str], Exception]) -> None:
    """在 LiteLLM 決定 proxy_admin 以外的呼叫端能呼叫什麼的 `checks` 中，於處理請求前拒絕其他人使用
    ADMIN_ROUTES。它自己的對應設定 `admin_only_routes` 只有 Enterprise 版有。"""
    allowed = checks.non_proxy_admin_allowed_routes_check
    signature = inspect.signature(allowed)
    if not {"route", "_user_role"} <= signature.parameters.keys():
        raise RuntimeError("LiteLLM's access check has changed: any key could have every model called through /health")

    def check(*args: Any, **kwargs: Any) -> None:
        asked = signature.bind(*args, **kwargs).arguments
        if asked["route"] in ADMIN_ROUTES and asked["_user_role"] != "proxy_admin_viewer":
            refusal = f"Only an administrator may call {asked['route']}, which calls every model."
            raise refused(403, f"{refusal} /health/liveliness says whether the gateway is up.")
        return allowed(*args, **kwargs)

    checks.non_proxy_admin_allowed_routes_check = staticmethod(check)


def install() -> None:
    """讓 ADMIN_ROUTES 維持限定，並包住 LiteLLM app 的堆疊。此時 Starlette 已建好堆疊，無法再加
    middleware。"""
    checks = sys.modules["litellm.proxy.auth.route_checks"].RouteChecks
    keep_for_administrators(checks, sys.modules["fastapi"].HTTPException)
    app = sys.modules["litellm.proxy.proxy_server"].app
    stack = getattr(app, "middleware_stack", None)
    if stack is None:
        raise RuntimeError("LiteLLM's app has no middleware stack to wrap: callers would see its answers as they are")
    app.middleware_stack = hiding(stack)
