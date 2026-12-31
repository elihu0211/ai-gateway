"""透過真實 HTTP 測試 documents API，閘道與 worker pool 用替身。

    services/ocr/.venv/bin/python -m unittest discover -s services/ocr/tests
"""
import ast
import asyncio
import hashlib
import io
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from email.message import Message
from typing import Any
import urllib.error
import urllib.request
import uuid

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "lib"), str(ROOT / "services" / "ocr" / "src"), str(ROOT / "services" / "ocr")]

import uvicorn  # noqa: E402
from PIL import Image  # noqa: E402

import export_openapi  # noqa: E402
import worker  # noqa: E402
from documents import api, render  # noqa: E402
from documents.identity import Gateway  # noqa: E402
from documents.records import NAMESPACE, Signer  # noqa: E402
from documents.scheduler import Scheduler  # noqa: E402
from documents.store import Store  # noqa: E402

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64
EVERY = ["hybrid-ocr", "pp-ocr", "sikadeer-ocr", "apple-vision"]
KEYS = {"sk-alice": ("alice", EVERY), "sk-alice-2": ("alice", EVERY), "sk-bob": (None, EVERY),
        "sk-limited": ("carol", ["apple-vision"])}
# 閘道未列出任何模型的金鑰：(user, does the user have a record)
NO_LIST = {"sk-ui-admin": ("default_user_id", False), "sk-ghost": ("ghost", False), "sk-barred": ("dave", True)}


def gateway_answers(path, headers):
    """LiteLLM 對該金鑰會怎麼說。"""
    key = headers.get("authorization", "").removeprefix("Bearer ")
    if key == "sk-master":  # 被接受，但不是資料庫中的金鑰
        return (200, {"data": [{"id": m} for m in EVERY]}) if path == "/v1/models" else (404, {})
    if key == "sk-closed":  # 收緊到讀不到自己紀錄的金鑰
        return (200, {"data": [{"id": m} for m in EVERY]}) if path == "/v1/models" else (403, {})
    if key in NO_LIST:
        user, registered = NO_LIST[key]
        if path == "/v1/models":
            return 200, {"data": []}
        if path.startswith("/user/info"):
            return (200, {}) if registered else (404, {})
        return 200, {"key": f"hashed-{key}", "info": {"user_id": user, "models": [], "allowed_routes": []}}
    if key not in KEYS:
        return 401, {}
    user, models = KEYS[key]
    if path == "/v1/models":
        return 200, {"data": [{"id": m} for m in models]}
    return 200, {"key": f"hashed-{key}", "info": {"user_id": user or "default_user_id", "allowed_routes": []}}


class Reader:
    def __init__(self):
        self.pages, self.release = 2, asyncio.Event()
        self.release.set()

    async def count_pages(self, job):
        return self.pages

    async def read_page(self, job, number):
        await self.release.wait()
        marked = "重量⟦3|8⟧0公斤"
        return {"text": marked, "review": 1, "width": 100, "height": 50, "lines": [
            {"text": "重量30公斤", "marked": marked, "status": "review", "bbox": [1, 2, 3, 4]}]}


def multipart(file: bytes | None, fields: dict) -> tuple[bytes, str]:
    boundary = uuid.uuid4().hex
    out = io.BytesIO()
    for name, value in fields.items():
        out.write(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
    if file is not None:
        out.write(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="../scan.png"\r\n'
                  "Content-Type: application/octet-stream\r\n\r\n".encode() + file + b"\r\n")
    out.write(f"--{boundary}--\r\n".encode())
    return out.getvalue(), f"multipart/form-data; boundary={boundary}"


class Served(unittest.IsolatedAsyncioTestCase):
    """真的服務在真的 HTTP 上，閘道與讀頁是替身。"""

    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = Store(pathlib.Path(folder.name), ttl=3600, key=bytes(32))
        self.addCleanup(self.store.close)
        self.reader = Reader()
        self.signer = Signer(pathlib.Path(folder.name) / "record-key")
        self.signer.prepare()
        self.scheduler = Scheduler(self.store, self.reader, {"fast": 1, "dual": 1, "full": 1}, max_pages=5)
        self.documents = api.Documents(
            self.store, self.scheduler, Gateway("http://unused", get=gateway_answers),
            max_bytes=10_000, max_active=2, max_queued=3, unavailable=lambda model, task: None,
            signer=self.signer)
        worker.app.state.documents = self.documents
        await self.scheduler.start()
        self.base = await self.serve(worker.app)

    async def asyncTearDown(self):
        self.reader.release.set()
        await self.scheduler.stop()

    async def serve(self, app):
        server = uvicorn.Server(uvicorn.Config(app, port=0, lifespan="off", log_level="critical",
                                               timeout_graceful_shutdown=1))
        task = asyncio.create_task(server.serve())
        while not server.started:
            await asyncio.sleep(0.01)

        async def stop():
            server.should_exit = True
            await task

        self.addAsyncCleanup(stop)
        return f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"

    async def call(self, method: str, path: str, key: str | None = "sk-alice", body: bytes | None = None,
                   headers: dict[str, str] | None = None, base: str | None = None) -> tuple[int, "Message[str, str]", Any]:
        headers = {**({"authorization": f"Bearer {key}"} if key else {}), **(headers or {})}
        request = urllib.request.Request((base or self.base) + path, data=body, method=method, headers=headers)

        def send():
            try:
                with urllib.request.urlopen(request, timeout=20) as reply:
                    return reply.status, reply.headers, reply.read()
            except urllib.error.HTTPError as error:
                return error.code, error.headers, error.read()

        status, reply_headers, raw = await asyncio.to_thread(send)
        text = raw.decode()
        return status, reply_headers, json.loads(text) if text and "json" in reply_headers.get("content-type", "") else text


class Api(Served):
    async def upload(self, file: bytes | None = PNG, key: str | None = "sk-alice", headers: dict[str, str] | None = None,
                     base: str | None = None, **fields: Any) -> tuple[int, "Message[str, str]", Any]:
        body, content_type = multipart(file, fields)
        return await self.call("POST", "/v1/documents", key, body, {"content-type": content_type, **(headers or {})},
                               base=base)

    async def finished(self, job_id, key="sk-alice"):
        for _ in range(500):
            _, _, job = await self.call("GET", f"/v1/documents/{job_id}", key)
            if job["status"] in ("completed", "failed"):
                return job
            await asyncio.sleep(0.01)
        self.fail("the document never finished")

    async def test_upload_follow_and_fetch(self):
        status, headers, job = await self.upload()
        self.assertEqual((status, headers["Location"]), (202, f"/v1/documents/{job['id']}"))
        self.assertEqual(job["filename"], "scan.png")  # 呼叫端給的路徑一律不保留
        done = await self.finished(job["id"])
        self.assertEqual((done["status"], done["pages"]), ("completed", {"total": 2, "completed": 2, "failed": 0}))
        self.assertEqual(done["review_lines"], 2)
        path = f"/v1/documents/{job['id']}/result"
        _, _, result = await self.call("GET", path)
        self.assertEqual([page["page"] for page in result["pages"]], [1, 2])
        self.assertEqual([(r["page"], r["line"]) for r in result["review"]], [(1, 1), (2, 1)])
        _, headers, text = await self.call("GET", path + "?format=text")
        self.assertEqual((headers.get_content_type(), text), ("text/plain", "重量⟦3|8⟧0公斤\f重量⟦3|8⟧0公斤"))
        _, headers, markdown = await self.call("GET", path + "?format=markdown")
        self.assertEqual(headers.get_content_type(), "text/markdown")
        self.assertIn("## 第 2 頁", markdown)

    async def test_an_upload_takes_the_read_options(self):
        self.documents.prepare = worker.prepare_document
        read_page = self.reader.read_page

        async def with_fields(job, number):
            field = {"label": "姓名", "key": "姓名", "value": "王小明", "text": "王小明", "confidence": None,
                     "bbox": [1, 2, 3, 4], "review": False}
            return {**await read_page(job, number), "fields": [field],
                    "stamp_places": [{"field": "章", "way": 0, "label": "章", "status": "missing", "stamps": [],
                                      "bbox": [0, 0, 9, 9]}]}

        self.reader.read_page = with_fields
        schema = {"type": "json_schema", "json_schema": {"name": "f", "schema": {
            "type": "object", "properties": {"姓名": {"type": "string"}}}}}
        status, _, job = await self.upload(document_annotation_format=json.dumps(schema), stamp_fields="章,簽名",
                                           pages="2", tsk="x", model="pp-ocr")
        self.assertEqual((status, job["task"]), (202, "markdown"), job)
        await self.finished(job["id"])
        _, _, out = await self.call("GET", f"/v1/documents/{job['id']}/result?format=document.v1")
        self.assertEqual([page["page"] for page in out["pages"]], [2])
        self.assertEqual(json.loads(out["document_annotation"]), {"姓名": "王小明"})
        self.assertEqual([(c["field"], c["status"]) for c in out["stamp_checks"]],
                         [("章", "missing"), ("簽名", "unknown")])
        self.assertIn({"page": 2, "code": "ignored_tsk"}, out["warnings"])

    async def test_what_an_upload_cannot_do_is_refused(self):
        self.documents.prepare = worker.prepare_document
        schema = json.dumps({"type": "json_schema", "json_schema": {"schema": {
            "type": "object", "properties": {"a": {"type": "string"}}}}})
        refusals: list[tuple[int, dict[str, Any]]] = [(400, {"model": "apple-vision", "document_annotation_format": schema}),
                               (400, {"model": "pp-ocr", "task": "text", "stamp_fields": "章"}),
                               (400, {"model": "sikadeer-ocr", "banned_chars": "1"}),
                               (422, {"document_annotation_format": "{oops"}),
                               (422, {"char_boxes": "perhaps"})]
        for status, fields in refusals:
            got, _, body = await self.upload(**fields)
            self.assertEqual(got, status, (fields, body))
        self.assertEqual(self.store.active(), 0)

    async def test_markdown_unless_another_task_or_an_engine_without_it_is_asked_for(self):
        schema = {"type": "json_schema", "json_schema": {"name": "f", "schema": {"type": "object"}}}
        for model, task, asked, expected in (("pp-ocr", None, True, "markdown"), ("hybrid-ocr", None, False, "text"),
                                             ("apple-vision", None, False, "text"), ("pp-ocr", "json", True, "json"),
                                             ("sikadeer-ocr", None, True, "kv")):
            fields: dict[str, object] = {"document_annotation_format": json.dumps(schema)} if asked else {}
            chosen, _ = await worker.prepare_document(mock.Mock(), model, task, fields)
            self.assertEqual(chosen, expected, (model, task, asked))

    async def test_only_the_master_key_is_told_which_models_read(self):
        read_page = self.reader.read_page

        async def engines(job, number):
            return {**await read_page(job, number), "model_versions": {"pp_ocrv6": "0a1b"}, "routed_to": "pp-ocr",
                    "route_reason": "fast_ok"}

        self.reader.read_page = engines
        names = ("hybrid-ocr", "pp-ocr", "pp_ocr", "sikadeer", "model_versions", '"model"', "routed_to")
        for key, told in (("sk-alice", False), ("sk-master", True)):
            _, _, job = await self.upload(key=key)
            await self.finished(job["id"], key)
            path = f"/v1/documents/{job['id']}"
            said = [job]
            for suffix in ("", "/result", "/result?format=document.v1", "/events"):
                said.append((await self.call("GET", path + suffix, key))[2])
            said.append((await self.call("GET", "/v1/documents", key))[2])
            for body in said:
                text = body if isinstance(body, str) else json.dumps(body)
                if not told:
                    self.assertFalse([name for name in names if name in text], text)
            self.assertEqual("model" in said[1], told)
            self.assertEqual("model_versions" in said[2]["pages"][0], told)
        status, _, body = await self.upload(model="whisper")
        self.assertEqual(status, 422)
        self.assertNotIn("hybrid-ocr", body["error"]["message"])

    async def test_an_option_makes_it_another_request(self):
        self.documents.prepare = worker.prepare_document
        first, _, _ = await self.upload(headers={"Idempotency-Key": "k"})
        second, _, _ = await self.upload(headers={"Idempotency-Key": "k"}, dewarp="false", model="pp-ocr")
        self.assertEqual((first, second), (202, 422))

    async def test_a_stored_page_is_read_as_its_options_say(self):
        asked = []

        async def run(pool, function, payload, batch=False, tenant="default", priority=0):
            asked.append((function.__name__, payload))
            if function is worker.jobs.personal_data:
                return [{"type": "tw_id", "source": "text", "bbox": [1, 2, 3, 4]}]
            return (100, 50), {"text": "甲", "lines": [{"text": "甲", "chars": [], "bbox": [0, 0, 1, 1]}]}

        reader = worker.PoolReader(self.store)
        job = {"id": "doc_x", "media_type": "image/png", "dpi": 200, "lane": "fast", "model": "pp-ocr",
               "task": "text", "options": json.dumps({"banned_chars": "1", "redact_entities": ["tw_id"]})}
        with mock.patch.object(reader, "run", run), mock.patch.object(worker, "unavailable", lambda *a: None):
            result = await reader.read_page(job, 1)
        self.assertEqual([name for name, _ in asked], ["pp_ocr", "personal_data"])
        self.assertEqual((asked[0][1].options.banned, asked[0][1].options.char_boxes), ("1", True))
        self.assertEqual(result["redactions"][0]["type"], "tw_id")
        self.assertNotIn("chars", result["lines"][0])

    async def test_retry_after_only_while_unfinished(self):
        self.reader.release.clear()
        _, headers, job = await self.upload()
        self.assertEqual(headers["Retry-After"], str(api.POLL_AFTER))
        path = f"/v1/documents/{job['id']}"
        seen = set()
        async with asyncio.timeout(10):
            while "processing" not in seen:
                _, headers, state = await self.call("GET", path)
                self.assertEqual(headers["Retry-After"], str(api.POLL_AFTER), state["status"])
                seen.add(state["status"])
                await asyncio.sleep(0.01)
        self.reader.release.set()
        await self.finished(job["id"])
        _, headers, state = await self.call("GET", path)
        self.assertEqual((state["status"], headers["Retry-After"]), ("completed", None))
        self.reader.pages = 9  # 超過上限 5：文件失敗
        _, _, job = await self.upload()
        await self.finished(job["id"])
        _, headers, state = await self.call("GET", f"/v1/documents/{job['id']}")
        self.assertEqual((state["status"], headers["Retry-After"]), ("failed", None))

    async def test_chosen_pages_and_document_v1(self):
        self.reader.pages = 4
        _, _, job = await self.upload(pages="2,4")
        done = await self.finished(job["id"])
        self.assertEqual([page["page"] for page in done["page_status"]], [2, 4])
        self.assertEqual(done["pages"]["total"], 2)
        _, _, out = await self.call("GET", f"/v1/documents/{job['id']}/result?format=document.v1")
        self.assertEqual((out["schema"], out["id"], [page["page"] for page in out["pages"]]),
                         ("document.v1", job["id"], [2, 4]))

    async def test_a_bad_page_selection(self):
        status, _, body = await self.upload(pages="3-1")
        self.assertEqual((status, body["error"]["code"]), (400, "invalid_request"))
        _, _, job = await self.upload(pages="9")  # 檔案有 2
        self.assertEqual((await self.finished(job["id"]))["status"], "failed")

    async def test_events_replay_and_end(self):
        self.reader.release.clear()
        _, _, job = await self.upload()
        stream = asyncio.create_task(self.call("GET", f"/v1/documents/{job['id']}/events"))
        async with asyncio.timeout(10):  # 頁面讀完後才連上的串流會先重播它們
            while job["id"] not in self.scheduler.watchers:
                await asyncio.sleep(0.01)
        self.reader.release.set()
        status, headers, text = await asyncio.wait_for(stream, 10)
        names = [line.removeprefix("event: ") for line in text.splitlines() if line.startswith("event: ")]
        self.assertEqual((status, headers.get_content_type()), (200, "text/event-stream"))
        self.assertEqual((names[0], names.count("page"), names[-1]), ("progress", 2, "done"))
        _, _, again = await self.call("GET", f"/v1/documents/{job['id']}/events")
        self.assertEqual(again.count("event: page"), 2)

    async def test_the_list_is_paged_and_one_callers_own(self):
        self.documents.max_active = self.documents.max_queued = 10
        ids = []
        for number in range(3):
            _, _, job = await self.upload(metadata=json.dumps({"number": str(number)}))
            await self.finished(job["id"])
            ids.append(job["id"])
        _, _, other = await self.upload(key="sk-bob")
        _, _, page = await self.call("GET", "/v1/documents?limit=2")
        self.assertEqual((page["object"], [item["id"] for item in page["data"]], page["has_more"]),
                         ("list", ids[::-1][:2], True))
        self.assertEqual((page["first_id"], page["last_id"]), (ids[2], ids[1]))
        self.assertEqual(page["data"][0]["metadata"], {"number": "2"})
        self.assertNotIn("page_status", page["data"][0])
        self.assertNotIn(other["id"], json.dumps(page))
        await self.call("DELETE", f"/v1/documents/{page['last_id']}")  # 游標可能在下次呼叫前就消失
        _, _, rest = await self.call("GET", f"/v1/documents?limit=2&after={page['last_id']}")
        self.assertEqual(([item["id"] for item in rest["data"]], rest["has_more"]), ([ids[0]], False))
        _, _, oldest = await self.call("GET", "/v1/documents?order=asc&limit=1&status=completed")
        self.assertEqual([item["id"] for item in oldest["data"]], [ids[0]])
        _, _, empty = await self.call("GET", "/v1/documents?status=failed")
        self.assertEqual((empty["data"], empty["first_id"], empty["last_id"], empty["has_more"]), ([], None, None, False))
        for query in ("limit=0", "limit=101", "order=sideways", "status=lost"):
            status, _, body = await self.call("GET", f"/v1/documents?{query}")
            self.assertEqual((status, body["error"]["code"]), (422, "invalid_request"), query)
        status, _, _ = await self.call("GET", "/v1/documents", key=None)
        self.assertEqual(status, 401)

    async def test_metadata_comes_back_and_is_part_of_the_request(self):
        wanted = {"case": "A-1", "備註": "虛構"}
        key = {"Idempotency-Key": "m-1"}
        _, _, job = await self.upload(headers=key, metadata=json.dumps(wanted))
        self.assertEqual(job["metadata"], wanted)
        done = await self.finished(job["id"])
        _, _, result = await self.call("GET", f"/v1/documents/{job['id']}/result")
        self.assertEqual((done["metadata"], result["metadata"]), (wanted, wanted))
        _, headers, again = await self.upload(headers=key, metadata=json.dumps(wanted, ensure_ascii=False))
        self.assertEqual((again["id"], headers["Idempotent-Replayed"]), (job["id"], "true"))
        status, _, _ = await self.upload(headers=key, metadata=json.dumps({"case": "A-2"}))
        self.assertEqual(status, 422)
        for wrong in ("[1]", "{", json.dumps({"n": 1}), json.dumps({"k" * 65: ""}), json.dumps({"k": "v" * 513}),
                      json.dumps({str(n): "" for n in range(17)})):
            status, _, _ = await self.upload(metadata=wrong)
            self.assertEqual(status, 422, wrong[:40])

    async def test_callers_are_kept_apart(self):
        _, _, job = await self.upload()
        for method, path in (("GET", ""), ("GET", "/result"), ("GET", "/events"), ("DELETE", "")):
            status, _, body = await self.call(method, f"/v1/documents/{job['id']}{path}", "sk-bob")
            self.assertEqual((status, body["error"]["message"]), (404, "no such document"))
        # 同一使用者的第二把金鑰共享文件
        status, _, _ = await self.call("GET", f"/v1/documents/{job['id']}", "sk-alice-2")
        self.assertEqual(status, 200)

    async def test_keys_without_a_user_do_not_share(self):
        _, _, first = await self.upload(key="sk-bob")
        _, _, second = await self.upload(key="sk-master")
        status, _, _ = await self.call("GET", f"/v1/documents/{first['id']}", "sk-master")
        self.assertEqual(status, 404)
        status, _, _ = await self.call("GET", f"/v1/documents/{second['id']}", "sk-master")
        self.assertEqual(status, 200)

    async def test_who_may_call(self):
        status, _, _ = await self.upload(key="sk-wrong")
        self.assertEqual(status, 401)
        status, _, _ = await self.upload(key=None)
        self.assertEqual(status, 401)
        status, _, _ = await self.call("GET", "/v1/documents/doc_x", key=None)
        self.assertEqual(status, 401)
        self.assertEqual(list(self.store.incoming.iterdir()), [])
        status, _, body = await self.upload(key="sk-limited", model="hybrid-ocr")
        self.assertEqual((status, body["error"]["message"]), (403, "this key may not use the reader"))
        status, _, _ = await self.upload(key="sk-limited", model="apple-vision")
        self.assertEqual(status, 202)

    async def test_the_gateway_route_serves_documents_only(self):
        marked = {"x-gateway-route": "documents"}
        for path in ("/health", "/v1/models"):
            status, _, _ = await self.call("GET", path, headers=marked)
            self.assertEqual(status, 404, path)
        status, _, _ = await self.upload(headers=marked)
        self.assertEqual(status, 202)

    async def test_a_failing_gateway_does_not_change_the_owner(self):
        def flaky(path, headers):
            return gateway_answers(path, headers) if path == "/v1/models" else (0, {})

        self.documents.gateway = Gateway("http://unused", get=flaky)
        status, _, _ = await self.upload()
        self.assertEqual(status, 503)

    async def test_a_key_that_cannot_read_itself_is_refused(self):
        status, _, _ = await self.upload(key="sk-closed")
        self.assertEqual(status, 403)
        self.assertEqual(self.store.active(), 0)

    async def test_an_empty_model_list_means_all_only_without_a_user_record(self):
        for key, expected in (("sk-ui-admin", 202), ("sk-ghost", 202), ("sk-barred", 403)):
            status, _, body = await self.upload(key=key)
            self.assertEqual(status, expected, (key, body))

    async def test_idempotency_key(self):
        headers = {"Idempotency-Key": "upload-1"}
        _, _, first = await self.upload(headers=headers)
        status, reply, second = await self.upload(headers=headers)
        self.assertEqual((status, reply["Idempotent-Replayed"], second["id"]), (202, "true", first["id"]))
        status, _, body = await self.upload(PNG + b"more", headers=headers)
        self.assertEqual(status, 422)
        self.assertEqual(list(self.store.incoming.iterdir()), [])

    async def test_refused_uploads_leave_nothing_behind(self):
        cases: list[tuple[int, dict[str, Any]]] = [
            (415, {"file": b"just text"}),
            (415, {"file": b"GIF89a\x01\x00\x01\x00"}),
            (400, {"file": b""}),
            (413, {"file": PNG + b"0" * 20_000}),
            (400, {"model": "pp-ocr", "task": "kv"}),
            (422, {"model": "tesseract"}),
            (422, {"dpi": 1200}),
            (422, {"file": None}),
        ]
        for expected, arguments in cases:
            status, _, body = await self.upload(**arguments)
            self.assertEqual(status, expected, arguments)
            self.assertIn("message", body["error"])
        self.assertEqual((self.store.active(), list(self.store.incoming.iterdir())), (0, []))

    async def test_oversized_body_is_refused_while_it_arrives(self):
        base = await self.serve(api.GuardUpload(worker.app, limit=2_000))
        status, _, body = await self.upload(PNG + b"0" * 5_000, base=base)
        self.assertEqual((status, body["error"]["message"][:6]), (413, "upload"))

    async def test_limit_of_unfinished_jobs_and_early_result(self):
        self.reader.release.clear()
        _, _, job = await self.upload()
        await self.upload()
        status, headers, _ = await self.upload()
        self.assertEqual((status, headers["Retry-After"]), (429, "30"))
        status, _, _ = await self.call("GET", f"/v1/documents/{job['id']}/result")
        self.assertEqual(status, 409)

    async def test_a_document_that_could_not_be_opened_has_no_empty_result(self):
        self.reader.pages = 9  # 超過上限 5
        _, _, job = await self.upload()
        done = await self.finished(job["id"])
        self.assertEqual(done["status"], "failed")
        for format in ("json", "text", "markdown"):
            status, _, body = await self.call("GET", f"/v1/documents/{job['id']}/result?format={format}")
            self.assertEqual(status, 409, format)
            self.assertIn("9 pages", body["error"]["message"])

    async def test_delete_cancels_and_removes(self):
        self.reader.release.clear()
        _, _, job = await self.upload()
        await asyncio.sleep(0.05)
        status, _, body = await self.call("DELETE", f"/v1/documents/{job['id']}")
        self.assertEqual((status, body["deleted"]), (200, True))
        status, _, _ = await self.call("GET", f"/v1/documents/{job['id']}")
        self.assertEqual(status, 404)
        self.assertEqual(list(self.store.files.iterdir()), [])

    async def test_delete_is_not_confirmed_while_the_file_is_there(self):
        self.reader.release.clear()
        _, _, job = await self.upload()
        await asyncio.sleep(0.05)
        folder, path = self.store.source(job["id"]).parent, f"/v1/documents/{job['id']}"
        folder.chmod(0o500)
        self.addCleanup(lambda: folder.exists() and folder.chmod(0o700))
        with self.assertLogs("uvicorn.error", "ERROR"):
            status, _, body = await self.call("DELETE", path)
        self.assertEqual((status, body["error"]["type"]), (500, "server_error"))
        self.assertEqual((await self.call("GET", path))[0], 404)
        self.assertEqual((await self.call("DELETE", path, "sk-bob"))[0], 404)
        folder.chmod(0o700)
        status, _, body = await self.call("DELETE", path)
        self.assertEqual((status, body["deleted"], folder.exists()), (200, True, False))

    def verifies(self, record: dict) -> bool:
        """依紀錄接收端會做的方式驗證，只用公鑰。"""
        folder = self.signer.key.parent
        kind, public = self.signer.key.with_suffix(".pub").read_text().split()[:2]
        (folder / "signers").write_text(f"documents {kind} {public}\n")
        (folder / "statement.sig").write_text(record["signature"])
        return subprocess.run(["ssh-keygen", "-Y", "verify", "-f", str(folder / "signers"), "-I", "documents",
                               "-n", NAMESPACE, "-s", str(folder / "statement.sig")],
                              input=record["statement"].encode(), capture_output=True).returncode == 0

    async def test_delete_returns_a_signed_record_that_can_be_fetched_again(self):
        _, _, job = await self.upload()
        await self.finished(job["id"])
        path = f"/v1/documents/{job['id']}"
        status, _, body = await self.call("GET", path + "/deletion-record")
        self.assertEqual((status, body["error"]["message"][:30]), (409, "the document has not been dele"))
        _, _, deleted = await self.call("DELETE", path)
        record = deleted["record"]
        self.assertTrue(self.verifies(record))
        self.assertEqual(record["key_id"], self.signer.key_id)
        statement = json.loads(record["statement"])
        self.assertEqual((statement["id"], statement["sha256"], statement["reason"]),
                         (job["id"], hashlib.sha256(PNG).hexdigest(), "requested"))
        status, _, again = await self.call("GET", path + "/deletion-record")
        self.assertEqual((status, again), (200, record))
        self.assertEqual((await self.call("GET", path + "/deletion-record", "sk-bob"))[0], 404)
        self.assertEqual((await self.call("GET", "/v1/documents/doc_none/deletion-record"))[0], 404)

    async def test_a_record_that_cannot_be_signed_does_not_stop_the_deletion(self):
        _, _, job = await self.upload()
        await self.finished(job["id"])
        self.signer.key.unlink()
        path = f"/v1/documents/{job['id']}"
        with self.assertLogs("uvicorn.error", "ERROR"):
            status, _, body = await self.call("DELETE", path)
        self.assertEqual((status, body["deleted"], body["record"]), (200, True, None))
        with self.assertLogs("uvicorn.error", "ERROR"):
            status, _, _ = await self.call("GET", path + "/deletion-record")
        self.assertEqual(status, 503)


class Rendering(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = pathlib.Path(folder.name)

    def save(self, name, pages=3, **options):
        images = [Image.new("RGB", (200, 100), "white") for _ in range(pages)]
        images[0].save(self.folder / name, save_all=True, append_images=images[1:], **options)
        return str(self.folder / name)

    def test_pdf_pages_at_the_requested_resolution(self):
        path = self.save("a.pdf", resolution=100)  # 100 dpi 下 200 px 是 2 吋寬的頁面
        self.assertEqual(render.count_pages(path, "application/pdf"), 3)
        page = render.render(render.PageRef(path, "application/pdf", 3, 200), 50_000_000)
        self.assertEqual(page.size, (400, 200))
        small = render.render(render.PageRef(path, "application/pdf", 1, 200), 20_000)
        self.assertLessEqual(small.width * small.height, 20_300)

    def test_multi_page_tiff(self):
        path = self.save("a.tif")
        self.assertEqual(render.count_pages(path, "image/tiff"), 3)
        self.assertEqual(render.render(render.PageRef(path, "image/tiff", 2, 200), 50_000_000).size, (200, 100))

    def test_damaged_files_are_rejected(self):
        bad = self.folder / "bad"
        bad.write_bytes(b"%PDF-1.7 not really")
        with self.assertRaises(render.Rejected):
            render.count_pages(str(bad), "application/pdf")
        with self.assertRaises(render.Rejected):
            render.render(render.PageRef(str(bad), "image/png", 1, 200), 1_000_000)

    def test_filled_form_fields_are_drawn(self):
        """唯一墨跡是欄位值的表單。"""
        ink = b"0 0 0 rg 0 0 100 30 re f"
        objects = [
            b"<< /Type /Catalog /Pages 2 0 R /AcroForm << /Fields [4 0 R] >> >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 100] /Annots [4 0 R] >>",
            b"<< /Type /Annot /Subtype /Widget /FT /Tx /T (a) /V (x) /Rect [50 35 150 65] /P 3 0 R /AP << /N 5 0 R >> >>",
            b"<< /Type /XObject /Subtype /Form /BBox [0 0 100 30] /Length %d >>\nstream\n%s\nendstream"
            % (len(ink), ink),
        ]
        data, offsets = b"%PDF-1.6\n", []
        for number, body in enumerate(objects, 1):
            offsets.append(len(data))
            data += b"%d 0 obj\n%s\nendobj\n" % (number, body)
        table = b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
        data += (b"xref\n0 %d\n0000000000 65535 f \n%strailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF"
                 % (len(objects) + 1, table, len(objects) + 1, len(data)))
        path = self.folder / "form.pdf"
        path.write_bytes(data)
        page = render.render(render.PageRef(str(path), "application/pdf", 1, 72), 1_000_000)
        self.assertEqual(page.getpixel((100, 50)), (0, 0, 0))


class Heic(unittest.TestCase):
    def test_a_heic_image_is_taken_and_decoded(self):
        with tempfile.TemporaryDirectory() as folder:
            source, heic = pathlib.Path(folder, "page.png"), pathlib.Path(folder, "page.heic")
            Image.new("RGB", (64, 32), "white").save(source)
            subprocess.run(["sips", "-s", "format", "heic", str(source), "--out", str(heic)], check=True,
                           capture_output=True)
            with heic.open("rb") as file:
                stored, _, _, kind, key = api.save(file, pathlib.Path(folder), 1_000_000)
            self.assertEqual(kind, "image/heic")
            self.assertEqual(render.count_pages(str(stored), kind, key), 1)
            self.assertEqual(render.render(render.PageRef(str(stored), kind, 1, 200, key), 1_000_000).size, (64, 32))


class Description(unittest.TestCase):
    def test_openapi_files_match_the_code(self):
        for target, text in ((export_openapi.TARGET, export_openapi.dump(worker.app)),
                             (export_openapi.GATEWAY_TARGET, export_openapi.as_yaml(export_openapi.whole_spec(worker)))):
            self.assertEqual(target.read_text(), text, "run services/ocr/export_openapi.py")

    def test_the_whole_api_names_every_option_the_services_take(self):
        offered = set(export_openapi.whole_spec(worker)["components"]["schemas"]["ChatRequest"]["properties"])
        redact = ast.parse((export_openapi.ROOT / "services" / "redact" / "worker.py").read_text())
        redact_fields = {line.target.id for node in ast.walk(redact)
                         if isinstance(node, ast.ClassDef) and node.name == "RedactRequest"
                         for line in node.body
                         if isinstance(line, ast.AnnAssign) and isinstance(line.target, ast.Name)} - {"file"}
        self.assertTrue(redact_fields)
        self.assertLessEqual(redact_fields | set(worker.ChatRequest.model_fields), offered)


if __name__ == "__main__":
    unittest.main()
