"""Webhooks of the documents API: who is told, what is signed, and what happens when nobody answers.

    services/ocr/.venv/bin/python -m unittest discover -s services/ocr/tests
"""
import base64
import contextlib
import hashlib
import hmac
import io
import json
import pathlib
import shlex
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "lib"), str(ROOT / "services" / "ocr" / "src"), str(ROOT / "services" / "ocr")]

from documents import webhooks  # noqa: E402
from documents.store import Store  # noqa: E402


class Signature(unittest.TestCase):
    def test_the_published_example(self):
        """The example of the Standard Webhooks libraries: what a receiver built on them expects."""
        self.assertEqual(webhooks.signature("whsec_MfKQ9r8GKYqrTwjUPD8ILPZIo2LaLaSw", "msg_p5jXN8AQM9LWM0D4loKWxJek",
                                            1614265330, b'{"test": 2432232314}'),
                         "v1,g0hM9SsE+OTPJTGt/tmIKtSyZlE3uFJELVlNIOLJ1OE=")


class Registrations(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.endpoints = webhooks.Endpoints(pathlib.Path(folder.name) / webhooks.FILE)

    def url_of(self, user: str) -> str:
        found = self.endpoints.of(f"user:{user}")
        assert found is not None
        return found["url"]

    def test_only_addresses_a_document_may_be_announced_to(self):
        for url in ("https://hooks.example.com/ocr", "http://127.0.0.1:9000/x", "http://localhost/x"):
            self.assertEqual(webhooks.check_url(url), url)
        for url in ("http://hooks.example.com/x", "ftp://example.com", "https://", "https://me:pw@example.com/x",
                    "https://example.com:port", "hooks.example.com"):
            with self.subTest(url), self.assertRaises(ValueError):
                webhooks.check_url(url)

    def test_the_secret_stays_with_the_user_until_rotated(self):
        first = self.endpoints.set("alice", "https://a.example.com")
        self.assertTrue(first.startswith("whsec_"))
        self.assertEqual(self.endpoints.set("alice", "https://b.example.com"), first)
        self.assertNotEqual(self.endpoints.set("alice", "https://b.example.com", rotate=True), first)
        self.assertEqual(stat.S_IMODE(self.endpoints.path.stat().st_mode), 0o600)
        self.assertEqual(self.url_of("alice"), "https://b.example.com")
        self.assertIsNone(self.endpoints.of("user:bob"))
        self.assertIsNone(self.endpoints.of("key:alice"))  # a key is not a user, whatever it is called
        self.assertEqual((self.endpoints.remove("alice"), self.endpoints.remove("alice")), (True, False))
        self.assertIsNone(self.endpoints.of("user:alice"))

    def test_a_broken_file_sends_nothing_and_is_not_written_over(self):
        self.endpoints.path.write_text("{not json")
        with self.assertLogs("uvicorn.error", "ERROR"):
            self.assertIsNone(self.endpoints.of("user:alice"))
        with self.assertRaises(ValueError):
            self.endpoints.set("alice", "https://a.example.com")
        self.assertEqual(self.endpoints.path.read_text(), "{not json")

    def test_the_command(self):
        environment = {"DOCUMENTS_DIR": str(self.endpoints.path.parent)}
        with mock.patch.dict("os.environ", environment), contextlib.redirect_stdout(io.StringIO()) as out, \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(webhooks.main(["set", "alice", "https://a.example.com/in"]), 0)
            found = self.endpoints.of("user:alice")
            assert found is not None
            secret = found["secret"]
            self.assertNotIn(secret, out.getvalue())
            command = shlex.split(out.getvalue().splitlines()[-1])  # what it says to read the secret with
            self.assertEqual(subprocess.run(command, capture_output=True, text=True, check=True).stdout.strip(), secret)
            out.truncate(0)
            out.seek(0)
            self.assertEqual(webhooks.main(["list"]), 0)
            self.assertIn("alice\thttps://a.example.com/in", out.getvalue())
            self.assertNotIn(secret, out.getvalue())
            self.assertEqual(webhooks.main(["set", "default_user_id", "https://a.example.com"]), 1)
            self.assertEqual(webhooks.main(["set", "alice", "http://elsewhere.example.com"]), 1)
            self.assertEqual(webhooks.main(["remove", "nobody"]), 1)
            self.assertEqual(webhooks.main([]), 2)


class Delivery(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        folder = pathlib.Path(folder.name)
        self.now = 1_000_000.0
        self.store = Store(folder, ttl=3600, clock=lambda: self.now)
        self.addCleanup(self.store.close)
        self.endpoints = webhooks.Endpoints(folder / webhooks.FILE)
        self.received: list[tuple[dict[str, str], bytes]] = []
        self.status = 204
        self.url = self.receiver()
        self.secret = self.endpoints.set("alice", self.url)
        self.notifier = webhooks.Notifier(self.store, self.endpoints, backoff=(5, 30))

    def receiver(self) -> str:
        test = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["content-length"]))
                test.received.append(({name.lower(): value for name, value in self.headers.items()}, body))
                self.send_response(test.status)
                if test.status == 302:
                    self.send_header("Location", "/elsewhere")
                self.send_header("content-length", "0")
                self.end_headers()

            def log_message(self, format, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_address[1]}/in"

    def finish(self, owner: str = "user:alice", failed: bool = False, **more: Any) -> str:
        upload = self.store.incoming / "upload"
        upload.write_bytes(b"x")
        job, _ = self.store.create(owner, upload, lane="fast", model="pp-ocr", task="text", dpi=200,
                                   filename="secret name.pdf", media_type="application/pdf", size=1, sha256="0" * 64,
                                   fingerprint="f", idempotency_key=None, **more)
        self.store.claim("fast")
        self.store.set_pages(job["id"], 1)
        self.store.claim("fast")
        if failed:
            self.store.page_failed(job["id"], 1, "not read", retry=False)
        else:
            self.store.page_done(job["id"], 1, {"text": "王小明", "review": 0})
        return job["id"]

    async def test_a_finished_document_is_announced_once_without_what_was_read(self):
        job = self.finish(metadata='{"case": "A-1"}')
        await self.notifier.round()
        await self.notifier.round()
        self.assertEqual(len(self.received), 1)
        headers, body = self.received[0]
        key = base64.b64decode(self.secret.removeprefix("whsec_"))
        signed = f"{headers['webhook-id']}.{headers['webhook-timestamp']}.".encode() + body
        self.assertEqual(headers["webhook-signature"],
                         "v1," + base64.b64encode(hmac.new(key, signed, hashlib.sha256).digest()).decode())
        event = json.loads(body)
        self.assertEqual((event["id"], event["type"], event["object"]), (headers["webhook-id"], "document.completed", "event"))
        self.assertEqual((event["data"]["id"], event["data"]["status"], event["data"]["metadata"]),
                         (job, "completed", {"case": "A-1"}))
        self.assertNotIn("王小明", body.decode())
        self.assertNotIn("secret name", body.decode())

    async def test_a_failed_document_says_so(self):
        self.finish(failed=True)
        await self.notifier.round()
        self.assertEqual(json.loads(self.received[0][1])["type"], "document.failed")

    async def test_who_is_not_registered_gets_nothing_queued(self):
        self.finish("user:bob")
        self.finish("key:alice")
        self.assertEqual(self.store.due_events(10), [])

    async def test_it_is_tried_again_and_then_given_up(self):
        self.status = 500
        self.finish()
        await self.notifier.round()
        await self.notifier.round()  # not due again yet
        self.assertEqual(len(self.received), 1)
        self.now += 5
        await self.notifier.round()
        self.now += 30
        with self.assertLogs("uvicorn.error", "WARNING"):
            await self.notifier.round()
        self.assertEqual(len(self.received), 3)
        self.now += 3000
        await self.notifier.round()
        self.assertEqual(len(self.received), 3)
        self.assertEqual({headers["webhook-id"] for headers, _ in self.received}, {self.received[0][0]["webhook-id"]})

    async def test_a_redirect_is_not_followed(self):
        self.status = 302
        self.finish()
        await self.notifier.round()
        self.assertEqual(len(self.received), 1)
        self.now += 5
        self.assertEqual(len(self.store.due_events(10)), 1)  # not received: it stays

    async def test_a_deleted_document_is_not_announced(self):
        job = self.finish()
        self.store.delete(job, "user:alice")
        await self.notifier.round()
        self.assertEqual((self.received, self.store.due_events(10)), ([], []))


if __name__ == "__main__":
    unittest.main()
