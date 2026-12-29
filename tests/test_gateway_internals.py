"""Tests for gateway/hide_internals.py. Standard library only: python3 -m unittest discover -s tests"""
import asyncio
import enum
import gzip
import json
import pathlib
import sys
import types
import unittest
from typing import Any
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "gateway"))
import hide_internals  # noqa: E402

START = {
    "type": "http.response.start",
    "status": 200,
    "headers": [
        (b"content-type", b"application/json"),
        (b"x-litellm-model-api-base", b"http://127.0.0.1:8001/v1"),
        (b"X-LiteLLM-Version", b"1.0.0"),
        (b"x-litellm-call-id", b"abc"),
        (b"x-ratelimit-api_key-remaining-requests", b"9"),
    ],
}
BODY = {"type": "http.response.body", "body": b"{}", "more_body": False}
# the three ways the gateway was seen to name where something listens
NAMING = (b'{"error": {"message": "Cannot connect to host 127.0.0.1:8001 [Connect call failed (\'127.0.0.1\', 8001)]"}}',
          b'{"error": {"message": "400, message=\'Bad status line\', url=\'http://127.0.0.1:8001/v1/documents\'"}}',
          b'{"error": {"message": "Can\'t reach database server at `localhost:5432`"}}')


class Role(str, enum.Enum):  # as LiteLLM's own, which is what it puts on a request
    PLATFORM_ADMIN = "platform_admin"
    PLATFORM_VIEWER = "platform_viewer"
    ORG_ADMIN = "org_admin"
    TEAM_MEMBER = "team_member"


def answer(app: hide_internals.App, kind: str = "http", path: str = "/v1/chat/completions") -> list[Any]:
    """What a server receives from `app`."""
    sent: list[Any] = []

    async def receive() -> Any:
        return {}

    async def send(message: Any) -> None:
        sent.append(message)

    async def call() -> None:
        await app({"type": kind, "path": path}, receive, send)

    asyncio.run(call())
    return sent


def answering(*messages: dict[str, Any], roles: list[Role] | None = None) -> hide_internals.App:
    async def app(scope: Any, receive: Any, send: Any) -> None:
        if roles is not None:  # authenticating happens in here, after the wrapper has been called
            scope["state"]["principal"] = types.SimpleNamespace(roles=roles)
        for message in messages:
            await send(message)

    return app


def answered(status: int, *chunks: bytes, encoding: bytes = b"", path: str = "/v1/chat/completions",
             roles: list[Role] | None = None) -> tuple[int, dict[bytes, bytes], bytes]:
    """What arrives when the app answers `status` with `chunks` as its body."""
    headers = [(b"content-type", b"text/plain"), (b"content-length", str(len(b"".join(chunks))).encode()),
               (b"x-litellm-call-id", b"abc"), *([(b"content-encoding", encoding)] if encoding else [])]
    bodies = [{"type": "http.response.body", "body": chunk, "more_body": True} for chunk in chunks]
    bodies[-1]["more_body"] = False
    app = answering({**START, "status": status, "headers": headers}, *bodies, roles=roles)
    start, *rest = answer(hide_internals.hiding(app), path=path)
    return start["status"], dict(start["headers"]), b"".join(message["body"] for message in rest)


class Headers(unittest.TestCase):
    def test_only_the_address_and_the_version_are_dropped(self):
        start, body = answer(hide_internals.hiding(answering(START, BODY)))
        self.assertEqual([name for name, _ in start["headers"]],
                         [b"content-type", b"x-litellm-call-id", b"x-ratelimit-api_key-remaining-requests"])
        self.assertEqual((start["status"], body), (200, BODY))

    def test_other_messages_pass_as_they_are(self):
        done = {"type": "lifespan.startup.complete"}
        self.assertEqual(answer(hide_internals.hiding(answering(done)), "lifespan"), [done])


class Errors(unittest.TestCase):
    def test_an_error_that_names_the_address_gets_a_message_of_its_own(self):
        for text in NAMING:
            for chunks in ((text,), (text[:40], text[40:])):
                status, headers, body = answered(500, *chunks)
                self.assertEqual(json.loads(body), {"error": {
                    "message": hide_internals.MESSAGE, "type": "internal_server_error", "param": None, "code": "500"}})
                self.assertEqual((status, headers), (500, {
                    b"x-litellm-call-id": b"abc", b"content-type": b"application/json",
                    b"content-length": str(len(body)).encode()}))

    def test_a_compressed_one_is_read_too(self):
        _, headers, body = answered(503, gzip.compress(NAMING[0]), encoding=b"gzip")
        self.assertEqual(json.loads(body)["error"]["code"], "503")
        self.assertNotIn(b"content-encoding", headers)

    def test_every_other_answer_arrives_as_it_was(self):
        busy = b'{"error": {"message": "queue full", "code": "queue_full"}}'
        for status, chunks in ((503, (busy,)), (500, (busy[:5], busy[5:])),
                               # the caller's own words and the text read from a page may name such an address
                               (400, NAMING[:1]), (200, NAMING[:1])):
            _, headers, body = answered(status, *chunks)
            self.assertEqual(body, b"".join(chunks), status)
            self.assertEqual(headers[b"content-type"], b"text/plain")


class Listings(unittest.TestCase):
    MODELS = (b'{"data": [{"model_name": "pp-ocr", "litellm_params": {"api_base": "http://127.0.0.1:8001/v1"}},'
              b' {"raw_request_api_base": "http://localhost:8004/v1/", "error": "no answer"}]}')

    def test_a_listing_keeps_its_shape_and_loses_the_address(self):
        for path in ("/model/info", "/v1/model/info", "/v2/model/info", "/health", "/health/latest",
                     "/spend/logs", "/spend/logs/v2", "/spend/logs/ui"):
            for status in (200, 503):
                got, headers, body = answered(status, self.MODELS[:50], self.MODELS[50:], path=path)
                self.assertEqual(json.loads(body), {"data": [
                    {"model_name": "pp-ocr", "litellm_params": {"api_base": "http://hidden/v1"}},
                    {"raw_request_api_base": "http://hidden/v1/", "error": "no answer"}]}, path)
                self.assertEqual((got, headers[b"content-length"]), (status, str(len(body)).encode()))

    def test_the_port_goes_with_the_host(self):
        for named in (b"127.0.0.1:8001", b"[::1]:8001", b"Connect call failed ('127.0.0.1', 8001)"):
            body = answered(200, b'{"error": "' + named + b'"}', path="/health")[2]
            self.assertNotIn(b"8001", body, named)
            self.assertIn(b"hidden", body)

    def test_no_other_answer_that_succeeds_is_rewritten(self):
        for path in ("/model_group/info", "/v1/models", "/v1/documents/doc_0/result", "/healthy"):
            self.assertEqual(answered(200, self.MODELS, path=path)[2], self.MODELS, path)


class Administrators(unittest.TestCase):
    def test_an_administrator_gets_every_answer_as_it_is_written(self):
        for role in (Role.PLATFORM_ADMIN, Role.PLATFORM_VIEWER):
            for status, path in ((500, "/v1/documents"), (200, "/model/info")):
                _, headers, body = answered(status, NAMING[0], path=path, roles=[role])
                self.assertEqual((body, headers[b"content-type"]), (NAMING[0], b"text/plain"))
            start, _ = answer(hide_internals.hiding(answering(START, BODY, roles=[role])))
            self.assertEqual(start["headers"], START["headers"])

    def test_nobody_else_counts_as_one(self):
        for roles in ([], [Role.ORG_ADMIN], [Role.TEAM_MEMBER]):
            start, _ = answer(hide_internals.hiding(answering(START, BODY, roles=roles)))
            self.assertNotIn(b"x-litellm-model-api-base", dict(start["headers"]))
            self.assertNotIn(b"127.0.0.1", answered(200, NAMING[0], path="/model/info", roles=roles)[2])


def access_checks() -> tuple[type, list[str]]:
    """LiteLLM's access check as far as it matters here, and the routes it was asked about."""
    asked: list[str] = []

    class RouteChecks:
        @staticmethod
        def non_proxy_admin_allowed_routes_check(user_obj: Any, _user_role: Any, route: str, request: Any,
                                                 valid_token: Any, request_data: Any) -> None:
            asked.append(route)

    return RouteChecks, asked


class Refused(Exception):  # stands for FastAPI's HTTPException
    def __init__(self, status_code: int, detail: str):
        self.status_code = status_code


class HealthCheck(unittest.TestCase):
    def setUp(self):
        self.checks, self.asked = access_checks()
        hide_internals.keep_for_administrators(self.checks, Refused)

    def call(self, role: str | None, route: str) -> None:
        self.checks.non_proxy_admin_allowed_routes_check(
            user_obj=None, _user_role=role, route=route, request=None, valid_token=None, request_data={})

    def test_only_an_administrator_has_every_model_called(self):
        for role in (None, "internal_user", "internal_user_viewer", "org_admin"):
            with self.assertRaises(Refused) as refused:
                self.call(role, "/health")
            self.assertEqual(refused.exception.status_code, 403, role)
        self.assertEqual(self.asked, [])
        self.call("proxy_admin_viewer", "/health")
        self.assertEqual(self.asked, ["/health"])

    def test_everything_else_is_decided_as_before(self):
        routes = ["/health/liveliness", "/health/readiness", "/v1/models", "/v1/chat/completions"]
        for route in routes:
            self.call("internal_user", route)
        # LiteLLM's admin MCP passes them by position
        self.checks.non_proxy_admin_allowed_routes_check(None, None, "/key/info", None, None, {})
        self.assertEqual(self.asked, [*routes, "/key/info"])


class Install(unittest.TestCase):
    @staticmethod
    def litellm(app: Any, checks: type | None = None) -> Any:
        return mock.patch.dict(sys.modules, {
            "fastapi": types.SimpleNamespace(HTTPException=Refused),
            "litellm.proxy.proxy_server": types.SimpleNamespace(app=app),
            "litellm.proxy.auth.route_checks": types.SimpleNamespace(RouteChecks=checks or access_checks()[0])})

    def test_install_wraps_the_stack_the_app_has_built(self):
        app = types.SimpleNamespace(middleware_stack=answering(START, BODY))
        with self.litellm(app):
            hide_internals.install()
        self.assertNotIn(b"x-litellm-model-api-base", dict(answer(app.middleware_stack)[0]["headers"]))

    def test_the_gateway_does_not_start_when_there_is_nothing_to_wrap(self):
        for app in (types.SimpleNamespace(middleware_stack=None), types.SimpleNamespace()):
            with self.litellm(app):
                with self.assertRaises(RuntimeError):
                    hide_internals.install()

    def test_the_gateway_does_not_start_when_the_access_check_has_changed(self):
        class Changed:
            @staticmethod
            def non_proxy_admin_allowed_routes_check(path: str) -> None:
                pass

        app = types.SimpleNamespace(middleware_stack=answering(START, BODY))
        with self.litellm(app, Changed), self.assertRaises(RuntimeError):
            hide_internals.install()


if __name__ == "__main__":
    unittest.main()
