"""Tests for gateway/api_contract.py. The messages are those LiteLLM 1.114.3 answered in front of a stand-in service.
Standard library only: python3 -m unittest discover -s tests"""
import asyncio
import gzip
import json
import pathlib
import sys
import types
import unittest
from typing import Any
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "gateway"), str(ROOT / "lib")]
import api_contract  # noqa: E402
from aigw import errors  # noqa: E402

AFTER = "\n\nLiteLLM: model group 'pp-ocr' failed with the error above. No fallback was attempted."
WAIT = {"llm_provider-retry-after": "7"}


def of_litellm(message: str, status: int, **more: Any) -> dict[str, Any]:
    return {"error": {"message": message, "type": "throttling_error", "param": None, "code": str(status), **more}}


def through(status: int, body: Any, headers: dict[str, str] | None = None, path: str = "/v1/ocr",
            encoding: str = "") -> tuple[int, dict[str, str], Any]:
    """What a caller gets when LiteLLM answers `body`: (the status, the headers, the body)."""
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    raw = gzip.compress(raw) if encoding else raw
    given = {"content-type": "application/json", "content-length": str(len(raw)), **(headers or {}),
             **({"content-encoding": encoding} if encoding else {})}
    sent: list[Any] = []

    async def app(scope: Any, receive: Any, send: Any) -> None:
        await send({"type": "http.response.start", "status": status,
                    "headers": [(name.encode(), value.encode()) for name, value in given.items()]})
        await send({"type": "http.response.body", "body": raw[:5], "more_body": True})
        await send({"type": "http.response.body", "body": raw[5:]})

    async def send(message: Any) -> None:
        sent.append(message)

    async def receive() -> Any:
        return {}

    async def call() -> None:
        await api_contract.under_contract(app)({"type": "http", "path": path}, receive, send)

    asyncio.run(call())
    start, *rest = sent
    names = [name for name, _ in start["headers"]]
    assert len(names) == len(set(names)), names
    text = b"".join(message.get("body", b"") for message in rest)
    answered = {name.decode(): value.decode() for name, value in start["headers"]}
    assert answered["content-length"] == str(len(text))
    return start["status"], answered, json.loads(text)


class Errors(unittest.TestCase):
    def test_the_error_of_a_service_arrives_as_it_wrote_it_on_every_route(self):
        for status, message, wait in ((429, "queue full (1 jobs), retry later", "7"),
                                      (422, "task: Input should be 'text' — 「甲」\n\"x\"", None),
                                      (500, r"the page 'it' could not be \"read\"", None)):
            wrote, _ = errors.answer(status, message, {"Retry-After": wait} if wait else None)
            spread = {name: wrote["error"][name] for name in ("code", "retryable", "retry_after")}
            renamed = WAIT if wait else {}
            for route, body, headers in (
                ("/v1/ocr", of_litellm(f"litellm.RateLimitError: RateLimitError: MistralException - "
                                       f"{(status, json.dumps(wrote, ensure_ascii=False))}{AFTER}", status), renamed),
                ("/v1/chat/completions", of_litellm(f"litellm.APIError: APIError: OpenAIException - {message}{AFTER}",
                                                    status, provider_specific_fields=spread), renamed),
                ("/v1/documents/doc_1", wrote, {"retry-after": wait} if wait else {}),
            ):
                with self.subTest(status=status, route=route):
                    answered, sent, error = through(status, body, headers, route)
                    self.assertEqual((answered, error, sent.get("retry-after")), (status, wrote, wait))

    def test_the_gateways_own_errors_have_the_same_shape(self):
        for status, body, headers, code, param, wait in (
            (401, of_litellm("Authentication Error, Invalid API key provided.", 401), {}, "unauthenticated", None, None),
            (403, of_litellm("not available for this API key", 403, param="model"), {}, "permission_denied", "model", None),
            (429, of_litellm("Rate limit exceeded", 429), {"retry-after": "60"}, "rate_limited", None, 60),
            (429, of_litellm("Rate limit exceeded", 429), {}, "rate_limited", None, 5),
            (503, of_litellm("Worker at capacity", 503), {"retry-after": "1"}, "unavailable", None, 1),
            (408, of_litellm("Request timed out.", 408), {}, "timeout", None, None),
            # the service is restarting: LiteLLM says 500, and it passes
            (500, of_litellm("Connection error.", 500), {}, "unavailable", None, 5),
            (405, {"detail": "Method Not Allowed"}, {}, "invalid_request", None, None),
            (400, {"detail": {"error": "req_format: unknown"}}, {}, "invalid_request", None, None),
            (500, b"Internal Server Error", {}, "unavailable", None, 5),
            (404, b"", {}, "not_found", None, None),
        ):
            with self.subTest(status=status, body=body):
                answered, sent, got = through(status, body, headers)
                error = got["error"]
                self.assertEqual((answered, error["code"], error["param"], error["retry_after"]),
                                 (status, code, param, wait))
                self.assertEqual(sent.get("retry-after"), None if wait is None else str(wait))
                self.assertEqual(error["retryable"], wait is not None)
                self.assertTrue(error["message"])

    def test_what_litellm_writes_around_a_message_is_left_out(self):
        for wrote, message in (
            ("litellm.BadRequestError:  - invalid OCR request field: x" + AFTER, "invalid OCR request field: x"),
            ("litellm.BadRequestError: MistralException - extra_body must be an object" + AFTER,
             "extra_body must be an object"),
            ("litellm.Timeout: Timeout Error: MistralException - upstream request timed out", "upstream request timed out"),
            ("litellm.InternalServerError: InternalServerError: MistralException - (500, 'it broke')" + AFTER, "it broke"),
            ("litellm.BadRequestError: MistralException - (400, 'cut o" + AFTER, "(400, 'cut o"),
            ("page 3 - bad (1, 'x')", "page 3 - bad (1, 'x')"),
        ):
            self.assertEqual(through(400, of_litellm(wrote, 400))[2]["error"]["message"], message)

    def test_a_compressed_error_is_read(self):
        _, headers, body = through(403, of_litellm("no", 403), encoding="gzip")
        self.assertEqual((body["error"]["code"], "content-encoding" in headers), ("permission_denied", False))

    def test_other_routes_and_answers_stay_as_they_are(self):
        body = of_litellm("no", 403)
        for path in ("/key/generate", "/v1/messages", "/v1/ocrs", "/v1/documentsx", "/ui/v1/ocr"):
            self.assertEqual(through(403, body, WAIT, path)[1:], (
                {"content-type": "application/json", "content-length": str(len(json.dumps(body))), **WAIT}, body))
        self.assertEqual(through(200, {"pages": []})[2], {"pages": []})

    def test_the_request_id_has_the_name_an_sdk_reads(self):
        for status in (200, 202, 429):
            _, headers, _ = through(status, {}, {"x-litellm-call-id": "abc", "x-request-id": "of the service"})
            self.assertEqual((headers["x-request-id"], headers["x-litellm-call-id"]), ("abc", "abc"))
        self.assertNotIn("x-request-id", through(401, {})[1])  # LiteLLM gives a refused caller none


class Form(dict[str, list[str]]):
    """As Starlette's: the last of a repeated field, and `getlist` for all."""
    def __getitem__(self, name: str) -> Any:
        return super().__getitem__(name)[-1]

    def getlist(self, name: str) -> list[str]:
        return super().__getitem__(name)


class Options(unittest.TestCase):
    KNOWN = frozenset({"metadata", "id"})

    def test_an_option_at_the_top_reaches_the_service(self):
        given = {"model": "pp-ocr", "document": {"type": "image_url", "image_url": "data:"}, "metadata": {}, "id": "a",
                 "user": "u", "timeout": 5}
        self.assertEqual(api_contract.with_options({**given, "task": "json", "tsk": 1, "pages": [0]}, None, self.KNOWN),
                         {**given, "extra_body": {"task": "json", "tsk": 1, "pages": [0]}})
        self.assertEqual(api_contract.with_options(given, None, self.KNOWN), given)

    def test_one_inside_extra_body_wins(self):
        for extra, expected in (({"dpi": 100}, {"dpi": 100, "task": "json"}), (None, {"dpi": 300, "task": "json"})):
            given = {"model": "pp-ocr", "dpi": 300, "task": "json", "extra_body": extra}
            self.assertEqual(api_contract.with_options(given, None, self.KNOWN), {"model": "pp-ocr", "extra_body": expected})
        given = {"model": "pp-ocr", "dpi": 300, "extra_body": "{oops"}  # LiteLLM says what is wrong with it
        self.assertEqual(api_contract.with_options(given, None, self.KNOWN), given)

    def test_an_image_may_be_an_object(self):
        document = {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA", "detail": "high"}}
        self.assertEqual(api_contract.with_options({"document": document}, None, self.KNOWN),
                         {"document": {"type": "image_url", "image_url": "data:image/png;base64,AA"}})

    def test_the_fields_of_an_upload_keep_what_was_written(self):
        form = Form(banned_chars=["1e5"], stamp_fields=["姓名, 電話", "地址"], redact_entities=['["tw_id", "arc"]'], dpi=["300"],
                    page_range=["3"])
        read = {"banned_chars": 100000.0, "stamp_fields": "地址", "redact_entities": ["tw_id", "arc"], "dpi": 300,
                "page_range": 3}
        self.assertEqual(api_contract.with_options(read, form, self.KNOWN)["extra_body"], {
            "banned_chars": "1e5", "stamp_fields": ["姓名", "電話", "地址"], "redact_entities": ["tw_id", "arc"], "dpi": 300,
            "page_range": "3"})


class Install(unittest.TestCase):
    def modules(self, parse: Any, stack: Any) -> dict[str, Any]:
        return {"litellm.proxy.ocr_endpoints.endpoints": types.SimpleNamespace(_parse_ocr_request=parse),
                "litellm.types.utils": types.SimpleNamespace(all_litellm_params=["metadata"]),
                "litellm.proxy.proxy_server": types.SimpleNamespace(app=types.SimpleNamespace(middleware_stack=stack))}

    def test_both_parts_are_in_place(self):
        async def parse(request: Any) -> Any:
            return {"model": "pp-ocr", "stamp_fields": "b", "metadata": {}}

        async def read() -> Form:
            return Form(stamp_fields=["a", "b"])

        modules = self.modules(parse, parse)
        with mock.patch.dict(sys.modules, modules):
            api_contract.install()
        self.assertIsNot(modules["litellm.proxy.proxy_server"].app.middleware_stack, parse)
        endpoint = modules["litellm.proxy.ocr_endpoints.endpoints"]._parse_ocr_request
        for kind, fields in (("multipart/form-data; boundary=x", ["a", "b"]), ("application/json", "b")):
            request = types.SimpleNamespace(headers={"content-type": kind}, form=read)
            self.assertEqual(asyncio.run(endpoint(request)),
                             {"model": "pp-ocr", "metadata": {}, "extra_body": {"stamp_fields": fields}})

    def test_a_changed_litellm_does_not_start(self):
        async def parse(request: Any) -> Any: ...
        async def other(scope: Any, receive: Any) -> Any: ...
        for modules in (self.modules(parse, None), self.modules(other, parse), self.modules(lambda request: {}, parse)):
            with mock.patch.dict(sys.modules, modules), self.assertRaises(RuntimeError):
                api_contract.install()


if __name__ == "__main__":
    unittest.main()
