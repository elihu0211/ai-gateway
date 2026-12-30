"""Keeps for an administrator where the services and the database listen, the version of the gateway and its health check.

LiteLLM puts the address of a service and its version in two response headers, the address of a service or of the
database in the text of some errors, and the address of a service in its model information, failed health checks and
spend log, which an ordinary key may read. Its own switch for the headers (`litellm_settings.include_litellm_headers`)
drops every x-litellm-* one, the request ID and the limits of a key included. This wraps its app instead, so it covers
both public entries, of which WireGuard could not change an answer.

GET /health has every model do real work, outside the rate limits of a key, so this also refuses it to everyone else.

An administrator (the master key, the Admin UI) gets the answers as LiteLLM writes them, so nothing here stands in the
way of running or debugging the gateway. The exception is uploading to /v1/documents, which LiteLLM does not
authenticate (`auth: false` in config.yaml), so it knows no caller to be an administrator. The full text of an error is
in the gateway's log too. gateway/run.sh names `install` in LITELLM_WORKER_STARTUP_HOOKS: LiteLLM runs it in every
worker before the first request, and does not start when it fails.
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
ADMINS = frozenset({"platform_admin", "platform_viewer"})  # LiteLLM's proxy_admin and proxy_admin_viewer
# every service and the database listen on loopback, so a text that names it says where they are
LOOPBACK = re.compile(rb"(?:127\.0\.0\.1|localhost|\[::1\]|::1\b)(?:(?::|', )\d+)?")  # the port goes with the host
# the answers that list the services or what was sent to them: they keep their shape, without the address
LISTINGS = re.compile(r"/model/info$|^/(health|spend/logs)(/|$)")
ADMIN_ROUTES = frozenset({"/health"})  # /health/liveliness and /health/readiness call no model and stay open
MESSAGE = "The gateway could not complete this request. The reason is in the gateway's log."
OF_THE_BODY = frozenset({b"content-type", b"content-length", b"content-encoding"})


def is_admin(scope: MutableMapping[str, Any]) -> bool:
    """Whether LiteLLM authenticated an administrator. It records who the caller is before it answers: a request
    without that record is not an administrator's."""
    principal = scope["state"].get("principal")
    return not ADMINS.isdisjoint(getattr(principal, "roles", ()))


def plain(start: Message, body: bytes) -> bytes:
    """The text of an answer. LiteLLM compresses a longer one for a caller who takes gzip."""
    encodings = [value for name, value in start["headers"] if name.lower() == b"content-encoding"]
    return gzip.decompress(body) if encodings == [b"gzip"] else body


def without_address(start: Message, body: bytes, listing: bool) -> tuple[Message, bytes]:
    """An answer as it was, unless its text names the loopback address: then a listing says `hidden` in its place, and
    an error gets a message of its own."""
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
    """`app`, answering everyone but an administrator without the hidden headers and without the loopback address in
    its errors and listings."""
    async def call(scope: MutableMapping[str, Any], receive: Callable[[], Awaitable[Message]], send: Send) -> None:
        if scope["type"] != "http":
            await app(scope, receive, send)
            return
        scope.setdefault("state", {})  # where LiteLLM records who the caller is
        listing = LISTINGS.search(scope["path"]) is not None
        held: Message | None = None  # the start of an answer to look into, until all of its text is here
        text = bytearray()

        async def filtered(message: Message) -> None:
            nonlocal held
            if message["type"] == "http.response.start" and not is_admin(scope):
                headers = [pair for pair in message.get("headers", []) if pair[0].lower() not in HIDDEN]
                message = {**message, "headers": headers}
                # only these: a caller's own input may name such an address, and so may the text read from a page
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
    """Refuses ADMIN_ROUTES to the others in `checks`, where LiteLLM decides what a caller other than a proxy_admin may
    call, before the request is handled. Its own setting for this, `admin_only_routes`, is Enterprise only."""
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
    """Keep ADMIN_ROUTES, and wrap the stack of LiteLLM's app. Starlette has built it by now, so no middleware can be
    added to it any more."""
    checks = sys.modules["litellm.proxy.auth.route_checks"].RouteChecks
    keep_for_administrators(checks, sys.modules["fastapi"].HTTPException)
    app = sys.modules["litellm.proxy.proxy_server"].app
    stack = getattr(app, "middleware_stack", None)
    if stack is None:
        raise RuntimeError("LiteLLM's app has no middleware stack to wrap: callers would see its answers as they are")
    app.middleware_stack = hiding(stack)
