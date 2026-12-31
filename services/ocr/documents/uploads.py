"""分段續傳：tus 1.0（https://tus.io），片段由官方伺服器 tusd 保存，最後一段到齊就建立文件。

tusd 寫出的是明文，所以它的資料夾必須在記憶體磁碟上（services/ocr/run.sh 掛載），重開機就消失。呼叫端碰不到 tusd：它只聽
一個只有本使用者能開的 unix socket，每個請求先在這裡驗金鑰與擁有者。
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from starlette.requests import ClientDisconnect

from aigw.options import listed
from documents import api
from documents.identity import Caller

VERSION = "1.0.0"
CHUNK_TYPE = "application/offset+octet-stream"
FIELDS = {"filename", "model", "task", "dpi", "pages", "metadata"}
UNUSED = {"filetype", "name", "type"}  # tus 客戶端慣例會附上，格式以內容判斷
IDLE = 3600  # 這麼久沒有新片段就丟棄
CAPACITY = 900 * 1024 * 1024  # 未完成上傳宣告大小的總和上限；記憶體磁碟是 1 GiB
SWEEP = 300
ID = re.compile(r"[0-9a-f]{16,64}")
# tusd 的回應標頭中只轉這些
KEPT = ("upload-offset", "upload-length", "cache-control")

log = logging.getLogger("uvicorn.error")


@dataclass
class Record:
    owner: str
    length: int
    fields: dict[str, str]
    touched: float
    document: str | None = None


class Uploads:
    def __init__(self, folder: Path, binary: Path, clock: Callable[[], float] = time.time):
        self.folder, self.binary, self.clock = Path(folder), Path(binary), clock
        self.data, self.records = self.folder / "data", self.folder / "records"
        for path in (self.data, self.records):
            path.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.locks: dict[str, asyncio.Lock] = {}

    async def start(self) -> None:
        # socket 路徑上限約 100 字元，資料夾的路徑放不下
        self.run = Path(tempfile.mkdtemp(prefix="tusd-"))
        socket = self.run / "s"
        self.process = subprocess.Popen(
            [str(self.binary), "-unix-sock", str(socket), "-upload-dir", str(self.data), "-base-path", "/files/",
             "-disable-download", "-disable-concatenation", "-disable-cors", "-show-greeting=false",
             "-expose-metrics=false"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # 它的日誌帶著上傳 id 與位址
        for _ in range(100):
            if socket.exists() or self.process.poll() is not None:
                break
            await asyncio.sleep(0.1)
        if not socket.exists():
            self.process.kill()
            shutil.rmtree(self.run, ignore_errors=True)
            raise RuntimeError("tusd did not start")
        self.client = httpx.AsyncClient(transport=httpx.AsyncHTTPTransport(uds=str(socket)), base_url="http://tusd",
                                        headers={"Tus-Resumable": VERSION}, timeout=httpx.Timeout(3600, connect=5))
        self.sweeper = asyncio.create_task(self._sweep_forever())

    async def stop(self) -> None:
        self.sweeper.cancel()
        await self.client.aclose()
        self.process.terminate()
        try:
            await asyncio.to_thread(self.process.wait, 10)
        except subprocess.TimeoutExpired:
            self.process.kill()
        shutil.rmtree(self.run, ignore_errors=True)

    def path(self, folder: Path, name: str) -> Path:
        """`folder` 底下以上傳編號命名的檔案。編號來自呼叫端，所以正規化後還要在資料夾內。"""
        root = os.path.normpath(folder)
        full = os.path.normpath(os.path.join(root, name))
        if not full.startswith(root + os.sep):
            raise HTTPException(404, "no such upload")
        return Path(full)

    def lock(self, upload_id: str) -> asyncio.Lock:
        return self.locks.setdefault(upload_id, asyncio.Lock())

    def load(self, upload_id: str) -> Record | None:
        if not ID.fullmatch(upload_id):
            return None
        try:
            return Record(**json.loads(self.path(self.records, upload_id).read_text(encoding="utf-8")))
        except FileNotFoundError:
            return None

    def save(self, upload_id: str, record: Record) -> None:
        part = self.path(self.records, f"{upload_id}.part")
        part.write_text(json.dumps(asdict(record), ensure_ascii=False), encoding="utf-8")
        part.replace(self.path(self.records, upload_id))

    def all(self) -> dict[str, Record]:
        found = {path.name: self.load(path.name) for path in self.records.iterdir()}
        return {upload_id: record for upload_id, record in found.items() if record}

    def pending(self) -> list[Record]:
        return [record for record in self.all().values() if not record.document]

    async def discard_data(self, upload_id: str) -> None:
        reply = await self.client.delete(f"/files/{upload_id}")
        if reply.status_code not in (204, 404, 410):
            log.error("an upload could not be removed: tusd answered %s", reply.status_code)

    async def remove(self, upload_id: str) -> None:
        await self.discard_data(upload_id)
        self.path(self.records, upload_id).unlink(missing_ok=True)
        self.locks.pop(upload_id, None)

    async def sweep(self) -> None:
        for upload_id, record in self.all().items():
            if record.touched < self.clock() - IDLE and not self.lock(upload_id).locked():
                await self.remove(upload_id)

    async def _sweep_forever(self) -> None:
        while True:
            await asyncio.sleep(SWEEP)
            try:
                await self.sweep()
            except (OSError, httpx.HTTPError) as error:
                log.error("expired uploads could not be removed: %s", type(error).__name__)


router = APIRouter(prefix=f"{api.PATH}/uploads", tags=["documents"])


def service(request: Request) -> Uploads:
    uploads = getattr(request.app.state, "uploads", None)
    if uploads is None:
        raise HTTPException(503, "resumable upload is not available, upload the file with POST /v1/documents")
    return uploads


def speaks_tus(request: Request) -> None:
    if request.headers.get("tus-resumable") != VERSION:
        raise HTTPException(412, f"Tus-Resumable: {VERSION} is required", {"Tus-Version": VERSION})


def answer(status: int, **headers: str) -> Response:
    sent = {"Tus-Resumable": VERSION} | {name.replace("_", "-"): value for name, value in headers.items()}
    return Response(status_code=status, headers=sent)


def parse_fields(header: str) -> dict[str, str]:
    """Upload-Metadata：以逗號分隔的「名稱 base64值」。"""
    found: dict[str, str] = {}
    for pair in filter(None, (part.strip() for part in header.split(","))):
        name, _, encoded = pair.partition(" ")
        try:
            found[name] = base64.b64decode(encoded, validate=True).decode()
        except (binascii.Error, UnicodeDecodeError):
            raise HTTPException(400, f"Upload-Metadata: {name} is not base64 of UTF-8 text") from None
    return {name: value for name, value in found.items() if name not in UNUSED}


async def planned(request: Request, documents: api.Documents, caller: Caller, fields: dict[str, str]) -> api.Plan:
    """和 POST /v1/documents 相同的欄位檢查。"""
    given: dict[str, object] = {name: value for name, value in fields.items() if name not in FIELDS}
    for name in api.LISTS:
        if name in fields:
            given[name] = listed(fields[name])
    model = fields.get("model") or api.default_model(fields.get("task"))
    if model not in api.MODEL_NAMES:
        raise HTTPException(422, f"model: one of {', '.join(api.MODEL_NAMES)}")
    task = fields.get("task")
    if task is not None and task not in api.TASK_NAMES:
        raise HTTPException(422, f"task: one of {', '.join(api.TASK_NAMES)}")
    dpi = fields.get("dpi", "200")
    if not (dpi.isdecimal() and 72 <= int(dpi) <= 300):
        raise HTTPException(422, "dpi: an integer from 72 to 300")
    for name, limit in (("pages", api.MAX_SELECTION), ("metadata", api.MAX_METADATA),
                        ("document_annotation_format", api.MAX_SCHEMA)):
        if len(fields.get(name, "")) > limit:
            raise HTTPException(422, f"{name}: up to {limit} characters")
    return await api.plan(request, documents, caller, model=model, task=task, dpi=int(dpi), pages=fields.get("pages"),
                          metadata=fields.get("metadata"), given=given)


def find(uploads: Uploads, upload_id: str, caller: Caller) -> Record:
    # 別人的上傳與不存在的看起來一樣
    record = uploads.load(upload_id)
    if not record or record.owner != caller.owner:
        raise HTTPException(404, "no such upload")
    return record


async def finish(request: Request, uploads: Uploads, documents: api.Documents, caller: Caller, upload_id: str,
                 record: Record) -> str:
    """片段已到齊：建立文件並丟掉明文。呼叫端持有這個上傳的鎖。"""
    if record.document:
        return record.document
    try:
        plan = await planned(request, documents, caller, record.fields)
        with uploads.path(uploads.data, upload_id).open("rb") as source:
            job, _ = await api.accept(documents, caller, plan, source, record.fields.get("filename"),
                                      f"upload:{upload_id}")
    except HTTPException as error:
        if error.status_code not in (429, 503):  # 重傳同一份也不會成功
            await uploads.remove(upload_id)
        raise
    record.document = job["id"]
    uploads.save(upload_id, record)
    await uploads.discard_data(upload_id)
    return job["id"]


def created_document(job_id: str) -> dict[str, str]:
    return {"Document_Id": job_id, "Content_Location": f"{api.PATH}/{job_id}"}


@router.options("", status_code=204, include_in_schema=False)
async def capabilities(uploads: Uploads = Depends(service), documents: api.Documents = Depends(api.service)):
    return answer(204, Tus_Version=VERSION, Tus_Extension="creation,termination",
                  Tus_Max_Size=str(documents.max_bytes))


@router.post("", status_code=201, summary="建立分段續傳", response_class=Response,
             responses=api.errors(400, 401, 403, 413, 422, 429, 503))
async def create_upload(request: Request, caller: Caller = Depends(api.current_caller),
                        documents: api.Documents = Depends(api.service), uploads: Uploads = Depends(service)):
    """tus 1.0 的建立請求：`Upload-Length` 是檔案大小，`Upload-Metadata` 帶 `filename` 與和 `POST /v1/documents` 相同的欄位
    （多值欄位以逗號分隔）。之後以 `PATCH` 傳到 `Location`。"""
    speaks_tus(request)
    declared = request.headers.get("upload-length", "")
    if not declared.isdecimal() or int(declared) < 1:
        raise HTTPException(400, "Upload-Length: the size of the file in bytes")
    length = int(declared)
    if length > documents.max_bytes:
        raise HTTPException(413, f"file larger than {documents.max_bytes // 1024 // 1024} MB")
    fields = parse_fields(request.headers.get("upload-metadata", ""))
    await planned(request, documents, caller, fields)  # 傳完才知道欄位錯就太遲了
    await uploads.sweep()
    pending = uploads.pending()
    if (sum(record.owner == caller.owner for record in pending) >= documents.max_active
            or sum(record.length for record in pending) + length > CAPACITY):
        raise HTTPException(429, "too many unfinished uploads, retry later", {"Retry-After": "60"})
    reply = await uploads.client.post("/files/", headers={"Upload-Length": str(length)})
    if reply.status_code != 201:
        raise HTTPException(503, "the upload could not be created, retry later")
    upload_id = reply.headers["location"].rstrip("/").rsplit("/", 1)[-1]
    uploads.save(upload_id, Record(caller.owner, length, fields, uploads.clock()))
    return answer(201, Location=f"{api.PATH}/uploads/{upload_id}")


@router.head("/{upload_id}", summary="已傳到哪裡", response_class=Response,
             responses=api.errors(401, 403, 404, 413, 415, 429, 503))
async def upload_status(upload_id: str, request: Request, caller: Caller = Depends(api.current_caller),
                        documents: api.Documents = Depends(api.service), uploads: Uploads = Depends(service)):
    speaks_tus(request)
    async with uploads.lock(upload_id):
        record = find(uploads, upload_id, caller)
        offset = record.length
        if not record.document:
            reply = await uploads.client.head(f"/files/{upload_id}")
            if reply.status_code != 200:
                raise HTTPException(404 if reply.status_code in (404, 410) else 503, "no such upload")
            offset = int(reply.headers["upload-offset"])
        extra: dict[str, str] = {}
        # 傳完但當時建不了文件（例如佇列滿了）的上傳，在這裡補建
        if offset == record.length:
            extra = created_document(await finish(request, uploads, documents, caller, upload_id, record))
    return answer(200, Upload_Offset=str(offset), Upload_Length=str(record.length), Cache_Control="no-store", **extra)


@router.patch("/{upload_id}", status_code=204, summary="傳送一段", response_class=Response,
              responses=api.errors(400, 401, 403, 404, 413, 415, 429, 503),
              openapi_extra={"requestBody": {"required": True, "content": {CHUNK_TYPE: {
                  "schema": {"type": "string", "format": "binary"}}}}})
async def upload_chunk(upload_id: str, request: Request, caller: Caller = Depends(api.current_caller),
                       documents: api.Documents = Depends(api.service), uploads: Uploads = Depends(service)):
    """從 `Upload-Offset` 起接著傳。最後一段到齊時建立文件，回應的 `Document-Id` 即文件編號。"""
    speaks_tus(request)
    if request.headers.get("content-type") != CHUNK_TYPE:
        raise HTTPException(415, f"Content-Type: {CHUNK_TYPE} is required")
    sent = {name: request.headers[name] for name in ("upload-offset", "content-type", "content-length")
            if name in request.headers}
    async with uploads.lock(upload_id):
        record = find(uploads, upload_id, caller)
        if record.document:
            raise HTTPException(409, "the upload is already complete")
        record.touched = uploads.clock()
        uploads.save(upload_id, record)
        try:
            reply = await uploads.client.patch(f"/files/{upload_id}", headers=sent, content=request.stream())
        except ClientDisconnect:  # tusd 留著已收到的部分，呼叫端用 HEAD 查
            return answer(204)
        if reply.status_code != 204:
            status = reply.status_code if reply.status_code in (400, 404, 409, 413) else 503
            raise HTTPException(status, {409: "Upload-Offset does not match; ask with HEAD",
                                         413: "more bytes than Upload-Length"}.get(status, "the piece was not stored"))
        offset = reply.headers["upload-offset"]
        extra: dict[str, str] = {}
        if int(offset) == record.length:
            extra = created_document(await finish(request, uploads, documents, caller, upload_id, record))
    return answer(204, Upload_Offset=offset, **extra)


@router.delete("/{upload_id}", status_code=204, summary="放棄上傳", response_class=Response,
               responses=api.errors(401, 403, 404, 503))
async def cancel_upload(upload_id: str, request: Request, caller: Caller = Depends(api.current_caller),
                        uploads: Uploads = Depends(service)):
    """丟掉已傳的片段。已建立的文件不受影響，要刪除請用 `DELETE /v1/documents/{id}`。"""
    speaks_tus(request)
    async with uploads.lock(upload_id):
        find(uploads, upload_id, caller)
        await uploads.remove(upload_id)
    return answer(204)
