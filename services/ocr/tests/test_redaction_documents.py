"""task=redact 的文件：真的 HTTP、儲存區、排程與頁面處理，去識別化服務用替身。

    services/ocr/.venv/bin/python -m unittest discover -s services/ocr/tests
"""
import asyncio
import base64
import contextlib
import io
import json
import pathlib
import sqlite3
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from typing import Any
from unittest import mock

import httpx
from PIL import Image

from test_documents_api import EVERY, KEYS, ROOT, Served, multipart

# 服務的 run.sh 也把這兩個放在路徑上
sys.path[:0] = [str(ROOT / "services" / "redact" / "src"), str(ROOT / "clients" / "python" / "src")]

import worker  # noqa: E402
from documents import redactor  # noqa: E402
from documents.store import Store  # noqa: E402

CALLERS = {"sk-redact": ("rita", [*EVERY, "redact"]), "sk-only-redact": ("ron", ["redact"])}


def picture(colour: str, form: str = "PNG", pages: int = 1) -> bytes:
    images = [Image.new("RGB", (60, 40), colour) for _ in range(pages)]
    out = io.BytesIO()
    images[0].save(out, form, **({"save_all": True, "append_images": images[1:]} if pages > 1 else {}))
    return out.getvalue()


PAINTED = picture("black")


class Service:
    """去識別化服務的替身：記下每個請求，依序回 `statuses`，用完後回 200。"""

    def __init__(self):
        self.asked: list[dict] = []
        self.headers: list[httpx.Headers] = []
        self.statuses: list[int] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.asked.append(body)
        self.headers.append(request.headers)
        status = self.statuses.pop(0) if self.statuses else 200
        if status != 200:
            return httpx.Response(status, json={"error": {"message": "refused here"}}, headers={"Retry-After": "0"})
        result = {"image": None if body.get("dry_run") else "data:image/png;base64," + base64.b64encode(PAINTED).decode(),
                  "findings": [{"type": "tw_id", "source": "text", "box": [1, 2, 3, 4]}], "width": 60, "height": 40,
                  "review": 1, "truncated": False, "name_model": True, "address_model": True, "ocr_model": "pp-ocr"}
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(result)}}]})


class Redaction(Served):
    async def asyncSetUp(self):
        async def inline(pool: str, function, payload, **_: Any):
            return function(payload)

        async def checked(function, payload, request):
            return function(payload)

        self.service = Service()
        for patch in (mock.patch.dict(KEYS, CALLERS), mock.patch.object(worker.PoolReader, "run", staticmethod(inline)),
                      mock.patch.object(worker, "run_fast", checked),
                      mock.patch.object(worker, "unavailable", lambda model, task: None)):
            patch.start()
            self.addCleanup(patch.stop)
        client = httpx.AsyncClient(base_url="http://redact", transport=httpx.MockTransport(self.service))
        self.addAsyncCleanup(client.aclose)
        worker.state["redact"] = client
        self.addCleanup(worker.state.pop, "redact", None)
        await super().asyncSetUp()
        self.documents.prepare = worker.prepare_document
        self.scheduler.reader = worker.PoolReader(self.store)
        await self.scheduler.stop()
        self.scheduler.runners = {"fast": 1, "redact": 1}
        await self.scheduler.start()

    async def upload(self, file: bytes, key: str = "sk-redact", **fields: Any) -> tuple[int, Any]:
        body, content_type = multipart(file, {"task": "redact", **fields})
        status, _, job = await self.call("POST", "/v1/documents", key, body, {"content-type": content_type})
        return status, job

    async def done(self, file: bytes, **fields: Any) -> dict:
        status, job = await self.upload(file, **fields)
        self.assertEqual(status, 202, job)
        for _ in range(500):
            _, _, job = await self.call("GET", f"/v1/documents/{job['id']}", "sk-redact")
            if job["status"] in ("completed", "failed"):
                return job
            await asyncio.sleep(0.01)
        self.fail("the document never finished")

    async def result(self, job: dict, query: str = "") -> tuple[int, Any]:
        status, _, body = await self.call("GET", f"/v1/documents/{job['id']}/result{query}", "sk-redact")
        return status, body

    async def download(self, job: dict) -> tuple[int, str, bytes]:
        request = urllib.request.Request(f"{self.base}/v1/documents/{job['id']}/result?format=redacted",
                                         headers={"authorization": "Bearer sk-redact"})

        def send():
            try:
                with urllib.request.urlopen(request, timeout=20) as reply:
                    return reply.status, reply.headers.get_content_type(), reply.read()
            except urllib.error.HTTPError as error:
                return error.code, error.headers.get_content_type(), error.read()

        return await asyncio.to_thread(send)

    async def test_an_image_comes_back_painted_with_places_and_no_text(self):
        source = picture("white")
        job = await self.done(source)
        self.assertEqual((job["status"], job["task"], job["review_lines"]), ("completed", "redact", 1), job)
        [asked] = self.service.asked
        url = asked["messages"][0]["content"][0]["image_url"]["url"]
        self.assertEqual(url, "data:image/png;base64," + base64.b64encode(source).decode())  # 和同步端點收到的一樣
        self.assertEqual(asked["ocr_model"], "pp-ocr")
        self.assertNotIn("entities", asked)  # 省略是全部
        self.assertEqual(self.service.headers[0]["x-priority"], "low")
        self.assertEqual(await self.download(job), (200, "image/png", PAINTED))
        _, out = await self.result(job)
        self.assertEqual(out["findings"], [{"type": "tw_id", "source": "text", "box": [1, 2, 3, 4], "page": 1}])
        self.assertEqual(out["counts"], {"tw_id": 1})
        [page] = out["pages"]
        self.assertEqual((page["name_model"], page["address_model"], page["truncated"]), (True, True, False))
        self.assertNotIn("text", page)
        for form in ("text", "markdown", "document.v1"):
            status, body = await self.result(job, f"?format={form}")
            self.assertEqual(status, 422, body)

    async def test_every_page_of_a_pdf_is_in_the_painted_pdf(self):
        job = await self.done(picture("white", "PDF", pages=3), pages="1,3")
        self.assertEqual(job["status"], "completed", job)
        self.assertEqual(len(self.service.asked), 2)
        status, media, content = await self.download(job)
        self.assertEqual((status, media, content[:5]), (200, "application/pdf", b"%PDF-"))
        import pypdfium2

        document = pypdfium2.PdfDocument(content)
        self.addCleanup(document.close)
        self.assertEqual(len(document), 2)

    async def test_the_painting_fields_go_to_the_service(self):
        await self.done(picture("white"), redact_entities="", redact_visual="red_seal,faces", pad="9",
                        fill="background", model="hybrid-ocr", mask_review="true")
        [asked] = self.service.asked
        self.assertEqual({name: asked[name] for name in ("entities", "visual", "pad", "fill", "ocr_model", "mask_review")},
                         {"entities": [], "visual": ["red_seal", "faces"], "pad": 9, "fill": "background",
                          "ocr_model": "hybrid-ocr", "mask_review": True})

    async def test_one_page_that_fails_withholds_the_whole_file(self):
        self.service.statuses = [200, 400]
        job = await self.done(picture("white", "PDF", pages=2))
        self.assertEqual(job["status"], "failed", job)
        status, _, content = await self.download(job)
        self.assertEqual(status, 409, content)

    async def test_a_busy_service_is_waited_for_not_counted_as_a_failure(self):
        self.service.statuses = [429, 503, 429, 429]
        with mock.patch.object(redactor, "pause", lambda reply: 0.0):
            job = await self.done(picture("white"))
        self.assertEqual((job["status"], len(self.service.asked)), ("completed", 5), job)

    async def test_dry_run_paints_nothing(self):
        job = await self.done(picture("white"), dry_run="true")
        self.assertEqual(job["status"], "completed", job)
        status, _, content = await self.download(job)
        self.assertEqual(status, 409, content)
        self.assertEqual((await self.result(job))[1]["counts"], {"tw_id": 1})

    async def test_what_cannot_be_asked_is_refused_before_anything_is_kept(self):
        refusals: list[tuple[int, str, dict[str, Any]]] = [
            (403, "sk-alice", {}),  # 沒有 redact 的權限
            (400, "sk-redact", {"model": "sikadeer-ocr"}),
            (400, "sk-redact", {"stamp_fields": "章"}),
            (400, "sk-redact", {"fill": "red"}),
            (400, "sk-redact", {"pad": "65"}),
            (400, "sk-redact", {"redact_entities": "shoe_size"}),
            (400, "sk-redact", {"redact_entities": ""}),  # 什麼都不找
            (400, "sk-redact", {"model": "apple-vision", "redact_visual": "seal"}),
            (400, "sk-redact", {"task": "text", "model": "pp-ocr", "redact_visual": "faces"})]
        for expected, key, fields in refusals:
            status, body = await self.upload(picture("white"), key, **fields)
            self.assertEqual(status, expected, (fields, body))
        self.assertEqual(self.store.active(), 0)
        status, job = await self.upload(picture("white"), "sk-only-redact")  # 只有 redact 權限就夠
        self.assertEqual(status, 202, job)

    async def test_a_reading_has_no_painted_file(self):
        with mock.patch.object(worker.PoolReader, "read_page",
                               mock.AsyncMock(return_value={"text": "a", "lines": [], "review": 0})):
            job = await self.done(picture("white"), task="text", model="pp-ocr")
        status, _, content = await self.download(job)
        self.assertEqual(status, 422, content)

    async def test_painted_pages_are_sealed_and_go_with_the_document(self):
        job = await self.done(picture("white"))
        database = self.store.folder / "documents.db"
        [stored] = self.store.outputs(job["id"])
        self.assertEqual(stored, PAINTED)
        for path in self.store.folder.glob("documents.db*"):
            self.assertNotIn(PAINTED, path.read_bytes())
        status, _, body = await self.call("DELETE", f"/v1/documents/{job['id']}", "sk-redact")
        self.assertEqual(status, 200, body)
        with contextlib.closing(sqlite3.connect(database)) as db:
            self.assertEqual(db.execute("select count(*) from pages").fetchone(), (0,))


class Upgraded(unittest.TestCase):
    def test_a_database_from_before_gets_the_column(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        with contextlib.closing(sqlite3.connect(pathlib.Path(folder.name) / "documents.db")) as db, db:
            db.execute("create table pages (job_id text not null, number integer not null, status text not null,"
                       " attempts integer not null default 0, review integer not null default 0, result text,"
                       " error text, updated real not null, primary key (job_id, number))")
        store = Store(pathlib.Path(folder.name), ttl=60, key=bytes(32))
        self.addCleanup(store.close)
        self.assertEqual(store.outputs("doc_none"), [])


if __name__ == "__main__":
    unittest.main()
