"""一個請求在 worker 程序中的工作：透過 OCR 服務讀頁面、找出個資、塗掉。
這裡不寫任何東西到磁碟或紀錄：頁面與上面的內容只留在記憶體。"""
import base64
import importlib
import io
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from typing import NotRequired, TypedDict

import aigw_client
import redaction
from aigw.images import FORMATS, PILLOW_NAMES
from aigw.queueing import Rejected
from aigw.settings import Redact, load
from PIL import Image, UnidentifiedImageError

settings = load(Redact)
OCR_URL = settings.redact_ocr_url
OCR_TIMEOUT = settings.redact_ocr_timeout
NAME_MODEL = settings.redact_name_model  # 以及地址
MAX_PIXELS = settings.redact_max_megapixels * 1_000_000
MAX_PAGES = settings.redact_max_pages
PDF_DPI = settings.redact_pdf_dpi


class Report(TypedDict):
    """一個已塗的框：它是什麼、在哪裡。絕不含原文。"""
    type: str
    source: str
    box: list[int]
    page: NotRequired[int]  # 在 PDF 中


class PageReport(TypedDict):
    page: int
    width: int
    height: int
    review: int
    truncated: bool
    name_model: bool | None
    address_model: bool | None


class Result(TypedDict):
    image: str | None  # 塗過的頁面（data URI），用於影像
    pdf: str | None  # 塗過的各頁（data URI），用於 PDF
    findings: list[Report]
    counts: dict[str, int]
    width: int | None
    height: int | None
    pages: list[PageReport] | None
    dpi: int | None
    ocr_model: str
    review: int  # hybrid-ocr 無法判定的行，以及任一引擎中位於紅章下的行
    truncated: bool  # 讀取超時，所以可能缺行
    # Apple 的模型是否在全部文字中找過姓名；未要求姓名時為 None
    name_model: bool | None
    address_model: bool | None  # 地址同上


class Answer(Result):
    fill: str
    dry_run: bool
    seconds: float


@dataclass(frozen=True)
class Job:
    url: str  # 頁面或 PDF，內嵌的 data URI
    ocr_model: str  # 讀它的 OCR 模型
    options: redaction.Options
    dry_run: bool  # 只找，不塗
    dpi: int = 0  # PDF 頁面的渲染解析度；0 表示 PDF_DPI
    priority: str = ""  # 呼叫端的 X-Priority，讀頁面時照樣帶給 OCR 服務


def warm() -> None:
    """現在就載入 Apple Vision 的綁定，讓第一個要找人臉或條碼的請求不必等。
    缺少它們時文字部分仍可用，需要它們的請求到來時會被拒絕。"""
    try:
        importlib.import_module("Quartz")
        importlib.import_module("Vision")
    except ImportError:
        pass


def open_uri(url: str) -> tuple[bytes, str]:
    """內嵌 data URI 的（位元組, 媒體類型）。服務絕不抓取任何位址。"""
    head, _, payload = url.partition(",")
    if not (head.startswith("data:") and head.endswith(";base64")):
        raise Rejected(400, "image_url must be an inline data:...;base64, URI")
    try:
        return base64.b64decode(payload, validate=True), head[len("data:"):-len(";base64")] or "image/png"
    except ValueError as error:  # binascii.Error 是其中一種；非 ASCII 的文字會引發另一種
        raise Rejected(400, f"cannot decode image: {error}") from error


def decode(raw: bytes) -> Image.Image:
    try:
        image = Image.open(io.BytesIO(raw), formats=FORMATS)
        if image.width * image.height > MAX_PIXELS:
            raise Rejected(413, f"image larger than {MAX_PIXELS // 1_000_000} megapixels")
        image.load()
    except UnidentifiedImageError as error:
        raise Rejected(400, f"cannot decode image: it is damaged or not {PILLOW_NAMES}") from error
    except (Image.DecompressionBombError, OSError) as error:
        raise Rejected(400, f"cannot decode image: {error}") from error
    return image


def png(image: Image.Image) -> bytes:
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


def data_uri(media_type: str, data: bytes) -> str:
    return f"data:{media_type};base64," + base64.b64encode(data).decode("ascii")


def upstream(error: Exception) -> Rejected:
    """頁面讀不了或偵測器無法執行時，告訴呼叫端的內容。"""
    if isinstance(error, redaction.NoVision):
        return Rejected(503, str(error))
    if isinstance(error, (aigw_client.RateLimited, aigw_client.Unavailable)):
        return Rejected(503, f"the OCR service cannot read the page now: {error}")
    if isinstance(error, aigw_client.Rejected) and error.status in (400, 413, 422):
        return Rejected(error.status, error.message)
    # 不用 `str(error)`：無效讀取的訊息會引用頁面中的一行
    return Rejected(502, "the OCR service gave no usable reading")


def report(finding: redaction.Finding, page: int | None = None) -> Report:
    out = Report(type=finding.kind, source=finding.source, box=list(finding.box))
    if page is not None:
        out["page"] = page
    return out


def run(job: Job) -> Answer:
    """一頁或一個 PDF -> {影像或 pdf, findings, ...}。findings 只說是什麼、在哪裡，絕不說原文。"""
    started = time.perf_counter()
    raw, media_type = open_uri(job.url)
    client = aigw_client.OcrClient(OCR_URL, "unused", model=job.ocr_model, timeout=OCR_TIMEOUT, max_retries=2,
                                   headers={"X-Priority": job.priority} if job.priority else None)
    try:
        result: Result
        if redaction.is_pdf(raw):
            result = run_pdf(job, raw, client)
        else:
            result = run_image(job, raw, media_type, client)
    except (aigw_client.GatewayError, redaction.NoVision) as error:
        raise upstream(error) from None  # 不串接例外：traceback 會帶出原例外的訊息
    except redaction.SizeMismatch as error:
        raise Rejected(502, f"the OCR service read another picture: {error}") from None
    except redaction.PdfRefused as error:
        raise Rejected(error.status, str(error)) from None
    return Answer(**result, fill=job.options.fill, dry_run=job.dry_run,
                  seconds=round(time.perf_counter() - started, 3))


def readings(client: aigw_client.OcrClient, job: Job, raw: bytes, media_type: str) -> list[aigw_client.Reading]:
    """頁面要依什麼塗。拍照的頁面會先攤平再讀，這讓多數頁面讀到更多、有些讀到更少，所以也照原樣讀一次：
    任一次讀到的內容都塗掉。"""
    layout = any(kind in redaction.REGION_KINDS for kind in job.options.visual)

    def read(dewarp: bool) -> aigw_client.Reading:
        return client.read(raw, media_type, char_boxes=job.ocr_model != "apple-vision",
                           task="json" if layout else "text", dewarp=dewarp)

    first = read(True)
    return [first, read(False)] if first.dewarped else [first]


def told_of(job: Job, read: list[aigw_client.Reading]
            ) -> tuple[list[dict[str, tuple[str, ...]]], bool | None, bool | None]:
    """（模型在各次讀取文字中依種類找到的內容、是否在全部文字中找過姓名、地址亦同）。每次讀取各自保留：某次
    讀錯的姓名不能取代另一次讀對的那個。"""
    told: list[dict[str, tuple[str, ...]]] = [{} for _ in read]

    def look(kind: str, finder: Callable[[str], redaction.Looked]) -> bool | None:
        if kind not in job.options.entities:
            return None
        if not NAME_MODEL:
            return False
        looked = [finder("\n".join(line.text for line in reading.lines)) for reading in read]
        for own, each in zip(told, looked):
            own[kind] = each.found
        return all(each.complete for each in looked)

    return told, look("name", redaction.find_names), look("address", redaction.find_addresses)


def run_image(job: Job, raw: bytes, media_type: str, client: aigw_client.OcrClient) -> Result:
    image = decode(raw)
    read = readings(client, job, raw, media_type)
    told, name_model, address_model = told_of(job, read)
    (reading, own), *also = zip(read, told)
    painted: Image.Image | None
    if job.dry_run:
        painted, findings = None, redaction.analyze(image, reading, job.options, told=own, also=also)
    else:
        painted, findings = redaction.redact(image, reading, job.options, told=own, also=also)
    return Result(
        image=data_uri("image/png", png(painted)) if painted is not None else None,
        pdf=None,
        findings=[report(f) for f in findings],
        counts=dict(Counter(f.kind for f in findings)),
        width=reading.width, height=reading.height,
        pages=None, dpi=None,
        ocr_model=reading.engine,
        review=max(r.review for r in read),
        truncated=any(r.truncated for r in read),  # 某次讀取超時，所以可能缺行
        name_model=name_model,
        address_model=address_model,
    )


def run_pdf(job: Job, raw: bytes, client: aigw_client.OcrClient) -> Result:
    """逐頁渲染、讀取、塗抹；塗過的頁面組成沒有文字層的新 PDF。"""
    dpi = job.dpi or PDF_DPI
    findings: list[Report] = []
    pages: list[PageReport] = []
    painted_pages: list[bytes] = []
    engine = job.ocr_model
    with redaction.open_pages(raw, dpi, MAX_PAGES, MAX_PIXELS) as (_, rendered):
        for number, image in enumerate(rendered, start=1):
            read = readings(client, job, png(image), "image/png")
            told, name_model, address_model = told_of(job, read)
            (reading, own), *also = zip(read, told)
            if job.dry_run:
                found = redaction.analyze(image, reading, job.options, told=own, also=also)
            else:
                painted, found = redaction.redact(image, reading, job.options, told=own, also=also)
                painted_pages.append(redaction.page_pdf(painted, dpi))
            engine = reading.engine
            findings += [report(f, number) for f in found]
            pages.append(PageReport(page=number, width=reading.width, height=reading.height,
                                    review=max(r.review for r in read), truncated=any(r.truncated for r in read),
                                    name_model=name_model, address_model=address_model))
    return Result(
        image=None,
        pdf=data_uri("application/pdf", redaction.merge(painted_pages)) if not job.dry_run else None,
        findings=findings,
        counts=dict(Counter(f["type"] for f in findings)),
        width=None, height=None,
        pages=pages, dpi=dpi,
        ocr_model=engine,
        review=sum(p["review"] for p in pages),
        truncated=any(p["truncated"] for p in pages),
        name_model=None if "name" not in job.options.entities else all(p["name_model"] for p in pages),
        address_model=None if "address" not in job.options.entities else all(p["address_model"] for p in pages),
    )
