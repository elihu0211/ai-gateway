"""文件 API：上傳、追蹤、取回與刪除。見 docs/zh-TW/documents-api.md。"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import tempfile
import threading
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Literal, get_args

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Query, Request, Response, Security, UploadFile
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse
from fastapi.security import HTTPBearer
from pydantic import BaseModel, Field
from starlette.datastructures import Headers

from aigw import document as document_v1
from aigw.images import DOCUMENT_TYPES, media_type
from aigw.options import listed
from aigw.queueing import Rejected
from annotation import Annotation
from documents.encryption import SealedWriter, new_key
from documents.identity import Caller, Gateway
from documents.records import Signer, SigningError
from documents.render import MAX_SELECTION, parse_pages
from documents.results import as_json, as_markdown, as_text, document, public, summary
from documents.scheduler import Scheduler
from documents.store import COMPLETED, FAILED, IdempotencyConflict, NotDeleted, Store

PATH = "/v1/documents"
Model = Literal["hybrid-ocr", "pp-ocr", "sikadeer-ocr", "apple-vision", "auto-ocr"]
Task = Literal["text", "markdown", "json", "kv", "redact"]
Status = Literal["queued", "processing", "completed", "failed"]
MODEL_NAMES, TASK_NAMES = get_args(Model), get_args(Task)
HEARTBEAT = 15.0
MERGING = threading.Lock()  # pdfium 一次只能在一個執行緒裡用
# OpenAI `metadata` 的限制
MAX_PAIRS, MAX_KEY, MAX_VALUE, MAX_METADATA = 16, 64, 512, 16_384
# 上傳表單中不屬於讀取選項的欄位
JOB_FIELDS = frozenset({"file", "model", "task", "dpi", "pages", "metadata"})
LISTS = ("stamp_fields", "redact_entities", "redact_visual")
REDACT = "redact"  # task，也是金鑰要有權限的模型名稱
MAX_SCHEMA = 65_536  # document_annotation_format 的字元數
POLL_AFTER = 2  # 呼叫端再次詢問未完成文件前應等待的秒數
log = logging.getLogger("uvicorn.error")


@dataclass
class Documents:
    """路由所需的東西；服務會把一個實例放在 app.state.documents。"""

    store: Store
    scheduler: Scheduler
    gateway: Gateway
    max_bytes: int
    max_active: int  # 單一呼叫者的未完成工作
    max_queued: int  # 所有人的未完成工作
    unavailable: Callable[[str, str], str | None]  # (model, task) -> 目前無法執行的原因
    signer: Signer  # 為刪除紀錄簽章
    # (model, task) -> 由完整模型自己讀頁面，因此工作在它的佇列道中等待
    full_model: Callable[[str, str], bool] = lambda model, task: model == "sikadeer-ocr" or task != "text"
    # (request, model, task 或 None, 其他欄位) -> (task, 要保留的讀取選項)；拒絕模型做不到的事
    prepare: Callable[[Request, str, str | None, dict[str, object]],
                      Awaitable[tuple[str, dict[str, object]]]] | None = None


class PageCount(BaseModel):
    total: int | None = Field(description="檔案開啟前未知")
    completed: int
    failed: int


class PageStatus(BaseModel):
    page: int
    status: Literal["pending", "processing", "completed", "failed"]
    review_lines: int
    error: str | None


class DocumentSummary(BaseModel):
    id: str
    object: Literal["document"]
    status: Status
    model: Model | None = Field(default=None, description="只有主金鑰的回應有這個欄位")
    task: Task
    filename: str
    bytes: int
    metadata: dict[str, str] = Field(description="呼叫端隨上傳送來的內容")
    pages: PageCount
    review_lines: int = Field(description="仍需人工核對的行數（sikadeer-ocr 為處數）")
    error: str | None
    created_at: int
    updated_at: int
    expires_at: int = Field(description="超過此 Unix 時間後，工作與結果會刪除")


class Document(DocumentSummary):
    page_status: list[PageStatus]


class DocumentList(BaseModel):
    object: Literal["list"]
    data: list[DocumentSummary]
    first_id: str | None
    last_id: str | None = Field(description="取下一頁時放在 `after`")
    has_more: bool


class ReviewLine(BaseModel):
    page: int
    line: int
    text: str = Field(description="該行或其周圍文字，不確定處寫成 ⟦a|b⟧")
    bbox: list[float] | None = Field(description="sikadeer-ocr 的結果沒有行框，為 null")


class DocumentResult(BaseModel):
    id: str
    object: Literal["document.result"]
    status: Status
    model: Model | None = Field(default=None, description="只有主金鑰的回應有這個欄位")
    task: Task
    metadata: dict[str, str]
    error: str | None = Field(description="文件失敗時設定；已讀到的頁面仍在")
    pages: list[dict] = Field(description="逐頁：page、status、error、text、lines，以及讀取時加上的內容。"
                                          "主金鑰另有 model_versions：讀過它的每個模型與其權重的 SHA-256 前綴，無法得知時為 null")
    review: list[ReviewLine]
    findings: list[dict] | None = Field(default=None, description="僅 task=redact：塗了什麼、在哪裡（type、source、box、page）")
    counts: dict[str, int] | None = Field(default=None, description="僅 task=redact：各種類的數量")


class DeletionRecord(BaseModel):
    statement: str = Field(description="被簽署的文字，本身是 JSON：先驗簽再解析")
    signature: str = Field(description="對 statement 的 SSH 簽章，namespace 為 deletion-record")
    key_id: str = Field(description="驗證用公鑰的指紋")


class Deleted(BaseModel):
    id: str
    object: Literal["document"]
    deleted: bool
    record: DeletionRecord | None = Field(description="目前無法簽署時為 null；稍後再取")


class ErrorDetail(BaseModel):  # lib/aigw/errors.py 寫出的內容
    message: str
    type: str = Field(description="429 為 rate_limit_error，其餘為 invalid_request_error，500 以上為 server_error")
    param: str | None = Field(description="出錯的欄位（閘道有指明時）")
    code: str = Field(description="跨版本不變；請依它判斷，不要依訊息")
    retryable: bool = Field(description="同一請求之後能否成功")
    retry_after: int | None = Field(description="秒數，同 Retry-After；每個可重試的錯誤都有")


class Error(BaseModel):
    error: ErrorDetail


def errors(*codes: int) -> dict:
    meaning = {400: "請求或檔案有問題", 401: "API 金鑰無效",
               403: "金鑰不得執行此操作", 404: "此呼叫端沒有這份文件",
               409: "尚未完成、什麼都沒讀到，或尚未刪除", 413: "過大",
               415: "不是 PDF 或支援的影像",
               422: "欄位無效，或 Idempotency-Key 重複用於不同請求",
               429: "未完成的文件過多", 500: "檔案暫時無法刪除",
               503: "模型或閘道無法使用，或紀錄無法簽署"}
    return {code: {"model": Error, "description": meaning[code]} for code in codes}


bearer = HTTPBearer(auto_error=False, description="閘道的虛擬金鑰")
router = APIRouter(prefix=PATH, tags=["documents"])


def service(request: Request) -> Documents:
    return request.app.state.documents


async def current_caller(request: Request, documents: Documents = Depends(service),
                         _: object = Security(bearer)) -> Caller:
    caller = await documents.gateway.identify(request.headers)
    request.state.master = caller.master  # 錯誤訊息要不要帶引擎名稱，由服務的錯誤處理決定
    return caller


def find(documents: Documents, document_id: str, caller: Caller) -> dict:
    # 別人的文件與不存在的文件看起來一樣
    job = documents.store.get(document_id, caller.owner)
    if not job:
        raise HTTPException(404, "no such document")
    return job


def shown(caller: Caller, content: dict) -> dict:
    return content if caller.master else public(content)


def view(documents: Documents, caller: Caller, job: dict) -> dict:
    return shown(caller, document(job, documents.store.page_states(job["id"])))


def signed(documents: Documents, statement: str) -> dict:
    return {"statement": statement, "signature": documents.signer.sign(statement),
            "key_id": documents.signer.key_id}


def save(source: BinaryIO, folder: Path, limit: int) -> tuple[Path, int, str, str, bytes]:
    """把上傳檔加密寫到儲存區旁；回傳 (path, bytes, sha256, media type, 文件金鑰)。"""
    digest, size, head = hashlib.sha256(), 0, b""
    handle, name = tempfile.mkstemp(dir=folder)
    path, key = Path(name), new_key()
    try:
        with os.fdopen(handle, "wb") as target:
            sealed = SealedWriter(key, target)
            while chunk := source.read(1 << 20):
                size += len(chunk)
                if size > limit:
                    raise HTTPException(413, f"file larger than {limit // 1024 // 1024} MB")
                head = head or chunk[:16]
                digest.update(chunk)
                sealed.write(chunk)
            sealed.finish()
        if not size:
            raise HTTPException(400, "the file is empty")
        kind = media_type(head)
        if kind not in DOCUMENT_TYPES:
            raise HTTPException(415, "not a PDF, PNG, JPEG, TIFF, WebP, BMP or HEIC file")
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return path, size, digest.hexdigest(), kind, key


def parse_metadata(given: str | None) -> str | None:
    """字串組成的 JSON 物件 -> 以單一寫法呈現的相同內容；裡面沒有東西時回傳 None。"""
    if not given:
        return None
    try:
        found = json.loads(given)
    except ValueError:
        raise HTTPException(422, "metadata: a JSON object of strings") from None
    if not (isinstance(found, dict) and len(found) <= MAX_PAIRS and all(
            0 < len(key) <= MAX_KEY and isinstance(value, str) and len(value) <= MAX_VALUE
            for key, value in found.items())):
        raise HTTPException(422, f"metadata: a JSON object of up to {MAX_PAIRS} pairs, names of up to {MAX_KEY} "
                                 f"characters and values that are strings of up to {MAX_VALUE}")
    return json.dumps(found, ensure_ascii=False, sort_keys=True) if found else None


@dataclass
class Plan:
    """檢查過、可以建立工作的請求。"""

    model: str
    task: str
    dpi: int
    pages: str | None
    labels: str | None
    options: str | None


def default_model(task: str | None) -> str:
    return "pp-ocr" if task == REDACT else "hybrid-ocr"


async def plan(request: Request, documents: Documents, caller: Caller, *, model: str, task: str | None, dpi: int,
               pages: str | None, metadata: str | None, given: dict[str, object]) -> Plan:
    """收檔案之前能做的檢查。`given` 是檔案與工作本身欄位以外的欄位。"""
    # 去識別化要的是 `redact` 的權限；由誰讀頁面是它內部的事，和同步端點一樣
    needed = REDACT if task == REDACT else model
    if not caller.may_use(needed):
        raise HTTPException(403, f"this key may not use {needed}")
    asked_options: dict[str, object] = {}
    reading: str = task or "text"
    if documents.prepare:
        reading, asked_options = await documents.prepare(request, model, task, given)
    if reading not in ("text", REDACT) and model not in ("hybrid-ocr", "sikadeer-ocr") and (model != "pp-ocr" or reading == "kv"):
        raise HTTPException(400, f"{model} cannot do task {reading}; use hybrid-ocr or sikadeer-ocr")
    if pages is not None:
        try:
            parse_pages(pages)  # 檔案是否有這些頁，要開啟後才知道
        except Rejected as error:
            raise HTTPException(error.status, error.message) from error
    labels = parse_metadata(metadata)
    reason = documents.unavailable(model, "text" if reading == REDACT else reading)
    if reason:
        raise HTTPException(503, reason)
    kept = json.dumps(asked_options, ensure_ascii=False, sort_keys=True) if asked_options else None
    return Plan(model, reading, dpi, pages, labels, kept)


async def accept(documents: Documents, caller: Caller, planned: Plan, source: BinaryIO, filename: str | None,
                 idempotency_key: str | None) -> tuple[dict, bool]:
    """加密儲存檔案並建立工作 -> (job, created)；重播時 created 為 False。"""
    store = documents.store
    upload, size, sha, kind, key = await asyncio.to_thread(save, source, store.incoming, documents.max_bytes)
    model, reading, dpi, pages, labels, kept = (planned.model, planned.task, planned.dpi, planned.pages,
                                                planned.labels, planned.options)
    asked = f"{sha}:{model}:{reading}:{dpi}" + ("" if pages is None else f":{pages}")
    asked += "" if labels is None else f"\nmetadata={labels}"
    asked += "" if kept is None else f"\noptions={kept}"
    fingerprint = hashlib.sha256(asked.encode()).hexdigest()
    try:
        # 即使呼叫端已達上限，重播請求仍會回應：它不增加工作量
        job = store.replay(caller.owner, idempotency_key, fingerprint) if idempotency_key else None
        created = False
        if not job:
            if store.active(caller.owner) >= documents.max_active or store.active() >= documents.max_queued:
                raise HTTPException(429, "too many unfinished documents, retry later", {"Retry-After": "30"})
            if reading == REDACT:
                lane = REDACT
            else:
                lane = "full" if documents.full_model(model, reading) else "dual" if model == "hybrid-ocr" else "fast"
            name = "".join(c for c in os.path.basename(filename or "") if c.isprintable())[:255] or "upload"
            job, created = store.create(caller.owner, upload, lane=lane, model=model, task=reading, dpi=dpi,
                                        filename=name, media_type=kind, size=size, sha256=sha,
                                        fingerprint=fingerprint, metadata=labels, options=kept,
                                        idempotency_key=idempotency_key, page_selection=pages, key=key)
    except IdempotencyConflict:
        raise HTTPException(422, "this Idempotency-Key was used for a different request") from None
    finally:
        upload.unlink(missing_ok=True)  # 儲存區接手後就已不在
    documents.scheduler.wake()
    return job, created


@router.post("", status_code=202, response_model=Document, response_model_exclude_unset=True, summary="上傳文件",
             responses={202: {"headers": {"Retry-After": {
                 "description": "查詢進度前要等待的秒數", "schema": {"type": "integer"}}}},
                 **errors(400, 401, 403, 413, 415, 422, 429, 503)})
async def create_document(
    request: Request,
    response: Response,
    file: UploadFile = File(description="PDF、PNG、JPEG、TIFF、WebP、BMP 或 HEIC"),
    model: Model | None = Form(None, description="省略時 hybrid-ocr；task=redact 時 pp-ocr"),
    task: Task | None = Form(None, description=(
        "省略時為 text，要求欄位或蓋章檢查時為 markdown。apple-vision 與 auto-ocr 只讀文字；"
        "kv 需要 hybrid-ocr 或 sikadeer-ocr；redact 塗掉個資，不回傳原文，金鑰要有 redact 的權限")),
    dpi: int = Form(200, ge=72, le=300, description="PDF 頁面的渲染解析度"),
    pages: str | None = Form(None, max_length=MAX_SELECTION,
                             description='要讀的頁面，從 1 起算，例如 "1-3,5"；省略時全部'),
    document_annotation_format: str | None = Form(None, max_length=MAX_SCHEMA, description=(
        "要擷取欄位的 JSON Schema；format=document.v1 的結果中放在 "
        "document_annotation")),
    stamp_fields: list[str] | None = Form(None, description=(
        "應蓋紅章或藍章位置的標籤；可重複給，或以逗號分隔")),
    redact_entities: list[str] | None = Form(None, description=(
        "要找的個資種類；可重複給，或以逗號分隔。task=redact 時省略為全部，空字串為不找文字")),
    redact_visual: list[str] | None = Form(None, description=(
        "僅 task=redact：另外要塗的非文字內容 seal、image、red_seal、faces、barcodes")),
    mask_review: bool | None = Form(None, description="僅 task=redact 與 hybrid-ocr：待複核的行也塗掉"),
    pad: int | None = Form(None, description="僅 task=redact：每個框外加的像素，0 到 64，預設 4"),
    fill: str | None = Form(None, max_length=20, description="僅 task=redact：black（預設）、#RRGGBB 或 background"),
    dry_run: bool | None = Form(None, description="僅 task=redact：只找不塗"),
    banned_chars: str | None = Form(None, description="任何讀取器都不得寫出的字元；僅 pp-ocr 與 hybrid-ocr"),
    char_boxes: bool | None = Form(None, description="加上 lines[].chars；僅 pp-ocr 與 hybrid-ocr"),
    dewarp: bool | None = Form(None, description="false 時，拍照的頁面照原樣讀取"),
    metadata: str | None = Form(None, max_length=MAX_METADATA, description=(
        f"最多 {MAX_PAIRS} 個字串的 JSON 物件，隨文件與其 webhook 回傳")),
    idempotency_key: str | None = Header(None, alias="Idempotency-Key", min_length=1, max_length=255),
    caller: Caller = Depends(current_caller),
    documents: Documents = Depends(service),
):
    """儲存檔案後立即回傳。頁面接著在背景同時讀取數頁。"""
    # 表單中其他欄位照原樣保留，拼錯的也一樣，以免任何欄位被無聲丟棄
    form = await request.form()
    given: dict[str, object] = {name: value for name, value in form.items() if name not in JOB_FIELDS}
    for name in LISTS:
        if name in form:
            given[name] = [part for value in form.getlist(name) if isinstance(value, str) for part in listed(value)]
    planned = await plan(request, documents, caller, model=model or default_model(task), task=task, dpi=dpi, pages=pages,
                         metadata=metadata, given=given)
    job, created = await accept(documents, caller, planned, file.file, file.filename, idempotency_key)
    response.headers["Location"] = f"{PATH}/{job['id']}"
    if not created:
        response.headers["Idempotent-Replayed"] = "true"
    if job["status"] not in (COMPLETED, FAILED):
        response.headers["Retry-After"] = str(POLL_AFTER)
    return view(documents, caller, job)


@router.get("", response_model=DocumentList, response_model_exclude_unset=True, summary="呼叫端的文件，最新的在前",
            responses=errors(401, 403, 422, 503))
async def list_documents(
    limit: int = Query(20, ge=1, le=100),
    after: str | None = Query(None, max_length=64, description="上一頁的 `last_id`"),
    order: Literal["desc", "asc"] = Query("desc", description="依上傳時間"),
    status: Status | None = Query(None, description="只列此狀態的文件"),
    caller: Caller = Depends(current_caller),
    documents: Documents = Depends(service),
):
    jobs, more = documents.store.list(caller.owner, limit, after, order, status)
    counts = documents.store.page_counts([job["id"] for job in jobs])
    # 不附各頁狀態：那會和文件一樣長，GET /v1/documents/{id} 有提供
    data = [shown(caller, summary(job, *counts.get(job["id"], (0, 0, 0)))) for job in jobs]
    return {"object": "list", "data": data, "first_id": data[0]["id"] if data else None,
            "last_id": data[-1]["id"] if data else None, "has_more": more}


@router.get("/{document_id}", response_model=Document, response_model_exclude_unset=True, summary="進度與每頁狀態",
            responses={200: {"headers": {"Retry-After": {
                "description": "再次查詢前要等待的秒數；僅在文件排隊或處理中時提供",
                "schema": {"type": "integer"}}}}, **errors(401, 403, 404, 503)})
async def get_document(document_id: str, response: Response, caller: Caller = Depends(current_caller),
                       documents: Documents = Depends(service)):
    job = find(documents, document_id, caller)
    if job["status"] not in (COMPLETED, FAILED):
        response.headers["Retry-After"] = str(POLL_AFTER)
    return view(documents, caller, job)


def with_fields(job: dict, out: dict) -> dict:
    """結果附上要求的表單欄位，由讀到的欄位填入。"""
    wanted = json.loads(job["options"]).get("document_annotation_format") if job.get("options") else None
    if not wanted:
        return out
    found, warnings = Annotation(wanted).fill(out["pages"])
    return {**out, "warnings": out["warnings"] + warnings, "document_annotation": json.dumps(found, ensure_ascii=False)}


def event(name: str, data: dict, number: int | None = None) -> str:
    head = f"id: {number}\n" if number is not None else ""
    return f"{head}event: {name}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


async def follow(documents: Documents, document_id: str, caller: Caller, heartbeat: float = HEARTBEAT):
    """page：完成一頁。progress：計數改變。done：最終狀態；串流結束。
    新連線會先重播目前為止發生的事，因此重新連線不會遺漏任何內容。"""
    reported: set[int] = set()
    last = None
    yield "retry: 3000\n\n"
    while True:
        changed = documents.scheduler.changed(document_id)
        job = documents.store.get(document_id, caller.owner)
        if not job:
            yield event("deleted", {"id": document_id})
            return
        state = view(documents, caller, job)
        for page in state["page_status"]:
            if page["status"] in ("completed", "failed") and page["page"] not in reported:
                reported.add(page["page"])
                yield event("page", page)
        progress = {key: state[key] for key in ("id", "status", "pages", "review_lines")}
        if progress != last:
            last = progress
            yield event("progress", progress, len(reported))
        if job["status"] in (COMPLETED, FAILED):
            yield event("done", state)
            return
        try:
            await asyncio.wait_for(changed.wait(), heartbeat)
        except TimeoutError:
            yield ": keepalive\n\n"


@router.get("/{document_id}/events", summary="以 Server-Sent Events 傳送進度", response_class=StreamingResponse,
            responses={200: {"content": {"text/event-stream": {"schema": {"type": "string"}}},
                             "description": "事件 page、progress、done 與 deleted"},
                       **errors(401, 403, 404, 503)})
async def document_events(document_id: str, caller: Caller = Depends(current_caller),
                          documents: Documents = Depends(service)):
    find(documents, document_id, caller)  # 在串流開始前回 404
    return StreamingResponse(follow(documents, document_id, caller), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


def redacted_file(documents: Documents, job: dict) -> Response:
    """塗好的文件。缺任何一頁就什麼都不給：部分塗好的文件不交出去。"""
    if job["status"] != COMPLETED:
        raise HTTPException(409, f"there is no redacted file, the document did not finish: {job['error']}")
    pages = documents.store.outputs(job["id"])
    if len(pages) != job["pages"]:
        raise HTTPException(409, "there is no redacted file: dry_run paints nothing")
    if job["media_type"] != "application/pdf" and job["pages"] == 1:
        content, media, name = pages[0], "image/png", "redacted.png"
    else:
        from redaction import merge

        with MERGING:
            content, media, name = merge(pages), "application/pdf", "redacted.pdf"
    return Response(content, media_type=media, headers={
        "Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})


@router.get("/{document_id}/result", summary="辨識出的文字或塗好的文件",
            responses={200: {"model": DocumentResult,
                             "description": "依 `format` 回 JSON、純文字、Markdown 或塗好的檔案",
                             "content": {"application/pdf": {"schema": {"type": "string", "format": "binary"}},
                                         "image/png": {"schema": {"type": "string", "format": "binary"}},
                                         "text/plain": {"schema": {"type": "string"}},
                                         "text/markdown": {"schema": {"type": "string"}}}},
                       **errors(401, 403, 404, 409, 422, 503)})
async def document_result(document_id: str,
                          format: Literal["json", "text", "markdown", "document.v1", "redacted"] = "json",
                          caller: Caller = Depends(current_caller), documents: Documents = Depends(service)):
    job = find(documents, document_id, caller)
    if job["status"] not in (COMPLETED, FAILED):
        raise HTTPException(409, "the document is not finished; poll it or follow its events")
    if job["task"] == REDACT and format not in ("json", "redacted"):
        raise HTTPException(422, "a redaction returns no text: use format=json or format=redacted")
    if format == "redacted":
        if job["task"] != REDACT:
            raise HTTPException(422, "format=redacted is for task redact")
        return await asyncio.to_thread(redacted_file, documents, job)
    pages = documents.store.pages(document_id)
    if not pages:  # 在任何頁面之前就失敗：空結果看起來會像空文件
        raise HTTPException(409, f"nothing was read: {job['error']}")
    if format == "text":
        return PlainTextResponse(as_text(pages))
    if format == "markdown":
        return PlainTextResponse(as_markdown(job, pages), media_type="text/markdown; charset=utf-8")
    if format == "document.v1":
        return JSONResponse(shown(caller, with_fields(job, document_v1.of_job(job, pages))))
    return JSONResponse(shown(caller, as_json(job, pages)))


@router.delete("/{document_id}", response_model=Deleted, summary="取消並刪除",
               responses=errors(401, 403, 404, 500, 503))
async def delete_document(document_id: str, caller: Caller = Depends(current_caller),
                          documents: Documents = Depends(service)):
    """停止剩餘頁面，移除檔案與所有結果。僅在檔案確實消失時才確認，接著以簽章的刪除紀錄回應。"""
    try:
        found = documents.store.delete(document_id, caller.owner)
    except NotDeleted:
        documents.scheduler.cancel(document_id)
        raise HTTPException(500, "the results are deleted, but the file could not be; the service tries again every "
                                 "minute, and repeating this request tells whether it is gone") from None
    if not found:
        raise HTTPException(404, "no such document")
    documents.scheduler.cancel(document_id)
    record, statement = None, documents.store.record(document_id, caller.owner)
    if statement:
        try:
            record = await asyncio.to_thread(signed, documents, statement)
        except SigningError as error:  # 刪除仍然已經完成
            log.error("the record of document %s could not be signed: %s", document_id, error)
    return {"id": document_id, "object": "document", "deleted": True, "record": record}


@router.get("/{document_id}/deletion-record", response_model=DeletionRecord, summary="刪除的簽章紀錄",
            responses=errors(401, 403, 404, 409, 503))
async def deletion_record(document_id: str, caller: Caller = Depends(current_caller),
                          documents: Documents = Depends(service)):
    """已消失文件（由呼叫端刪除或過期）的處理紀錄，由本伺服器簽章。"""
    statement = documents.store.record(document_id, caller.owner)
    if statement is None:
        if documents.store.pending_deletion(document_id, caller.owner):
            raise HTTPException(409, "the document has not been deleted; there is no record yet")
        raise HTTPException(404, "no such document")
    try:
        return await asyncio.to_thread(signed, documents, statement)
    except SigningError as error:
        log.error("the record of document %s could not be signed: %s", document_id, error)
        raise HTTPException(503, "the record could not be signed, retry later") from None


class DocumentsRouteOnly:
    """閘道的 documents 路由轉發時不檢查金鑰，因此經由它只提供 /v1/documents，不論路徑怎麼拼寫。閘道會加上該 header；呼叫端
    無法移除。"""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and "x-gateway-route" in Headers(scope=scope):
            path = scope["path"]
            if not (path == PATH or path.startswith(PATH + "/")):
                refusal = {"error": {"message": "not found", "type": "invalid_request_error"}}
                return await JSONResponse(refusal, 404)(scope, receive, send)
        await self.app(scope, receive, send)


class GuardUpload:
    """在上傳抵達時檢查金鑰與大小，於解析或儲存任何內容之前。"""

    def __init__(self, app, limit: int):
        self.app, self.limit = app, limit

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] != PATH or scope["method"] != "POST":
            return await self.app(scope, receive, send)
        received, checked = 0, False

        async def refuse(message, error: HTTPException):
            # 先把其餘資料讀完：提早回應只會讓呼叫端看到斷掉的管線
            while message.get("more_body"):
                message = await receive()
            raise error

        async def guarded():
            nonlocal received, checked
            message = await receive()
            if not checked:
                checked = True
                try:
                    await scope["app"].state.documents.gateway.identify(Headers(scope=scope))
                except HTTPException as error:
                    await refuse(message, error)
            received += len(message.get("body", b""))
            if received > self.limit:
                await refuse(message, HTTPException(413, f"upload larger than {self.limit // 1024 // 1024} MB"))
            return message

        await self.app(scope, guarded, send)
