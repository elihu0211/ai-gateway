"""One contract for the public API, whichever route of LiteLLM a request takes.

LiteLLM answers an error of a service in three ways: as it came (/v1/documents), as text inside its own message
(/v1/ocr) or spread over fields of its own (/v1/chat/completions), with the HTTP status as `code` and `Retry-After`
under another name. Its own errors look different again. Here all of them become the error of lib/aigw/errors.py, and
an answer with a request ID also has it under `x-request-id`, the name the OpenAI SDK reads.

/v1/ocr drops the options LiteLLM does not know without a word, unless they are inside `extra_body`. Here they are put
there, the misspelt ones too, so the service can use them or say that they had no effect.

gateway/run.sh names `install` last in LITELLM_WORKER_STARTUP_HOOKS: what an answer may not tell is taken out first
(hide_internals.py). A LiteLLM that no longer has what this needs does not start.
"""
import ast
import http.client
import inspect
import json
import re
import sys
from collections.abc import Awaitable, Callable, Collection, Mapping, MutableMapping
from typing import Any

from aigw import errors
from hide_internals import OF_THE_BODY, App, Message, Send, plain

# the documented routes; the Admin UI and the other APIs of LiteLLM keep the answers their clients expect
PUBLIC = re.compile(r"(?:/v1)?/(?:ocr|chat/completions|models)|/v1/documents(?:/.*)?")
# what LiteLLM writes around the message of a service
BEFORE = re.compile(r"litellm\.\w+: (?:\w+(?: Error)?: )?(?:(?:\w+(?:Exception|Error))? - )?")
AFTER = "\n\nLiteLLM: model group "

# the codes of an error that no service wrote. A 500 is one LiteLLM got no answer from, as while it restarts
OWN = {429: errors.RATE_LIMITED, 500: "unavailable"}

# LiteLLM reads every field of a form as JSON and keeps the last of a repeated one
TEXTS = ("banned_chars",)
LISTS = ("stamp_fields", "redact_entities")
# the fields of a request LiteLLM uses itself, besides those in its own list (`all_litellm_params`)
READ = frozenset({"model", "document", "extra_body", "extra_headers", "req_format", "timeout", "user"})


def said(text: str) -> Mapping[str, Any]:
    """The error object in the body of an answer, or one with that text as its message."""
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
    """The error of a service as the service wrote it, out of the message LiteLLM made of it; any other as it is."""
    before = BEFORE.match(error["message"])
    if before is None:
        return error
    message = error["message"][before.end():]
    message = message.rpartition(AFTER)[0] or message
    spread = error.get("provider_specific_fields")
    if isinstance(spread, dict) and "retryable" in spread:
        return {**spread, "message": message}
    if message.startswith("("):  # "(429, '{...}')", as Python prints it
        try:
            _, body = ast.literal_eval(message)
            return said(body)
        except (ValueError, SyntaxError, TypeError, MemoryError, RecursionError):
            pass
    return {**error, "message": message}


def contract(status: int, text: str, headers: Mapping[str, str]) -> tuple[bytes, dict[str, str]]:
    """(the body, the headers to set) for an error. `headers` have names in lower case."""
    error = unwrapped(said(text))
    # only a service says `retryable`, and only its `code` is one of ours: LiteLLM's is the HTTP status
    code = error.get("code") if "retryable" in error else OWN.get(status)
    wait = headers.get("retry-after") or headers.get("llm_provider-retry-after")
    param = error.get("param")
    body, sent = errors.answer(status, error["message"] or http.client.responses.get(status, "error"),
                               {"Retry-After": wait} if wait else None, code=code if isinstance(code, str) else None,
                               param=param if isinstance(param, str) else None)
    return json.dumps(body, ensure_ascii=False).encode(), sent


def under_contract(app: App) -> App:
    """`app`, with the errors and the request ID of the public routes as documented."""
    async def call(scope: MutableMapping[str, Any], receive: Callable[[], Awaitable[Message]], send: Send) -> None:
        if scope["type"] != "http" or not PUBLIC.fullmatch(scope["path"]):
            await app(scope, receive, send)
            return
        held: Message | None = None  # the start of an error, until all of its text is here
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


def listed(value: str) -> list[Any]:
    """`a,b` or `["a", "b"]`"""
    try:
        found = json.loads(value)
    except ValueError:
        found = None
    return found if isinstance(found, list) else [part.strip() for part in value.split(",") if part.strip()]


def with_options(data: Mapping[str, Any], form: Any, known: Collection[str]) -> dict[str, Any]:
    """A request to /v1/ocr with every option LiteLLM would drop inside `extra_body`, where one given there wins.
    `form` is the one of an upload, `known` the names LiteLLM uses itself."""
    data = dict(data)
    document = data.get("document")
    if isinstance(document, dict) and isinstance(document.get("image_url"), dict):  # Mistral takes both
        data["document"] = {**document, "image_url": document["image_url"].get("url")}
    if form is not None:
        for name in TEXTS:
            if name in form:
                data[name] = form[name]
        for name in LISTS:
            if name in form:
                data[name] = [part for value in form.getlist(name) for part in listed(str(value))]
    extra = data.get("extra_body") or {}
    if not isinstance(extra, dict):
        return data  # LiteLLM refuses it
    options = {name: data.pop(name) for name in list(data) if name not in known and name not in READ}
    if options:
        data["extra_body"] = {**options, **extra}
    return data


def carry_options(endpoints: Any, known: Collection[str]) -> None:
    """Has the endpoint of /v1/ocr go on with `with_options` of what it read."""
    parse = endpoints._parse_ocr_request
    if not inspect.iscoroutinefunction(parse) or list(inspect.signature(parse).parameters) != ["request"]:
        raise RuntimeError("LiteLLM reads a /v1/ocr request in another way: options would be dropped without a word")

    async def parsed(request: Any) -> dict[str, Any]:
        data = await parse(request)
        upload = "multipart/form-data" in request.headers.get("content-type", "").lower()
        # Starlette keeps the form it has read
        return with_options(data, await request.form() if upload else None, known)

    endpoints._parse_ocr_request = parsed


def install() -> None:
    carry_options(sys.modules["litellm.proxy.ocr_endpoints.endpoints"],
                  frozenset(sys.modules["litellm.types.utils"].all_litellm_params))
    app = sys.modules["litellm.proxy.proxy_server"].app
    if getattr(app, "middleware_stack", None) is None:
        raise RuntimeError("LiteLLM's app has no middleware stack to wrap: callers would see its errors as they are")
    app.middleware_stack = under_contract(app.middleware_stack)
