"""影像解碼與 Apple Vision（綁 CPU）。在 worker 行程中執行。

Vision 在行程內序列化其工作，因此吞吐量來自多行程並行：四個辨識的頁數約為一個的三倍。
"""
import base64
import contextlib
import importlib
import io
import json
import os
import platform
import subprocess
import tempfile
from pathlib import Path

from typing import Any

from PIL import Image, UnidentifiedImageError

from aigw.images import FORMATS, NAMES, media_type
from aigw.queueing import Rejected
from aigw.settings import Ocr, load
from pipeline.apple import bind_to_cpu
from pipeline.chars import whole, word_spans, words
from pipeline.layout import reading_order
from pipeline.pixels import to_rgb

# PyObjC 沒有型別：其模組為 `Any`，從中出來的東西在使用處檢查
objc: Any = importlib.import_module("objc")
Quartz: Any = importlib.import_module("Quartz")
Vision: Any = importlib.import_module("Vision")
Foundation: Any = importlib.import_module("Foundation")
NSData: Any = Foundation.NSData

settings = load(Ocr)
LANGUAGES = settings.ocr_languages.split(",")
MAX_PIXELS = settings.ocr_max_megapixels * 1_000_000
SRGB = Quartz.CGColorSpaceCreateWithName(Quartz.kCGColorSpaceSRGB)


def _decode_heic(raw: bytes) -> Image.Image:
    """經 macOS ImageIO 原生解碼 HEIC/HEIF 影像（不增加 Python 相依）。"""
    with objc.autorelease_pool():
        data = NSData.dataWithBytes_length_(raw, len(raw))
        src = Quartz.CGImageSourceCreateWithData(data, None)
        if src is None or Quartz.CGImageSourceGetCount(src) < 1:
            raise Rejected(400, f"cannot decode image: it is damaged or not {NAMES}")
        props = Quartz.CGImageSourceCopyPropertiesAtIndex(src, 0, None) or {}
        width = int(props.get("PixelWidth", 0) or 0)
        height = int(props.get("PixelHeight", 0) or 0)
        if width <= 0 or height <= 0:
            raise Rejected(400, f"cannot decode image: it is damaged or not {NAMES}")
        if width * height > MAX_PIXELS:
            raise Rejected(413, f"image larger than {MAX_PIXELS // 1_000_000} megapixels")
        out = Foundation.NSMutableData.data()
        dest = Quartz.CGImageDestinationCreateWithData(out, "public.png", 1, None)
        if dest is None:
            raise Rejected(400, "cannot initialize HEIC decoder")
        Quartz.CGImageDestinationAddImageFromSource(dest, src, 0, None)
        if not Quartz.CGImageDestinationFinalize(dest):
            raise Rejected(400, f"cannot decode image: it is damaged or not {NAMES}")
        png_bytes = bytes(out)
    return Image.open(io.BytesIO(png_bytes), formats=("PNG",))


@contextlib.contextmanager
def open_image(source: str | bytes):
    """影像檔位元組，或含它們的 data URI：服務絕不抓遠端位址。解碼前產出影像。"""
    if isinstance(source, str):
        head, _, payload = source.partition(",")
        if not (head.startswith("data:") and head.endswith(";base64")):
            raise Rejected(400, "image_url must be an inline data:...;base64, URI")
        try:
            raw = base64.b64decode(payload, validate=True)
        except ValueError as error:  # binascii.Error 是其一；非 ASCII 文字拋另一種
            raise Rejected(400, f"cannot decode image: {error}") from error
    else:
        raw = source
    try:
        if media_type(raw[:16]) == "image/heic":
            yield _decode_heic(raw)
            return
        image = Image.open(io.BytesIO(raw), formats=FORMATS)
        if image.width * image.height > MAX_PIXELS:
            raise Rejected(413, f"image larger than {MAX_PIXELS // 1_000_000} megapixels")
        yield image
    except UnidentifiedImageError as error:
        raise Rejected(400, f"cannot decode image: it is damaged or not {NAMES}") from error
    except (Image.DecompressionBombError, OSError) as error:
        raise Rejected(400, f"cannot decode image: {error}") from error


def decode_image(source: str | bytes) -> Image.Image:
    with open_image(source) as image:
        return to_rgb(image)


def version() -> str | None:
    """apple-vision 用什麼讀。辨識器是 macOS 的一部分，沒有我們的權重，因此以系統版本與新請求採用的 revision 命名；macOS 不
    告知版本時為 None。"""
    system = platform.mac_ver()[0]
    if not system:
        return None
    with objc.autorelease_pool():
        return f"macOS {system}, revision {Vision.VNRecognizeTextRequest.alloc().init().revision()}"


def _vision_words(best: Any, line: dict, width: int, height: int) -> list[dict]:
    """行中各詞（以空白分開的片段）由 Apple Vision 給的框。Vision 沒有逐詞信心值，用該行的；任一詞要不到框時整行算一個
    詞。"""
    text, spans, boxes = line["text"], word_spans(line["text"]), []
    for start, end in spans:
        # NSRange 以 UTF-16 單位計，罕用漢字占兩個
        first, length = (len(part.encode("utf-16-le")) // 2 for part in (text[:start], text[start:end]))
        found, _ = best.boundingBoxForRange_error_(Foundation.NSMakeRange(first, length), None)
        if found is None:
            x0, y0, x1, y1 = line["bbox"]
            return whole(text, line["confidence"], [[x0, y0], [x1, y0], [x1, y1], [x0, y1]])
        corners = (found.topLeft(), found.topRight(), found.bottomRight(), found.bottomLeft())
        boxes.append({"confidence": line["confidence"],
                      "polygon": [[min(width, max(0, round(at.x * width))),
                                   min(height, max(0, round((1 - at.y) * height)))] for at in corners]})
    return words(text, spans, boxes)


def vision_lines(image: Image.Image):
    """對解碼像素執行 Apple Vision；框為左上起算的 [x0, y0, x1, y1]。"""
    width, height = image.size
    with objc.autorelease_pool():
        # 原樣交出像素：先編成 PNG 在照片上比辨識本身還貴
        pixels = image.tobytes()
        data = NSData.dataWithBytes_length_(pixels, len(pixels))
        picture = Quartz.CGImageCreate(
            width, height, 8, 24, width * 3, SRGB, Quartz.kCGImageAlphaNone,
            Quartz.CGDataProviderCreateWithCFData(data), None, False, Quartz.kCGRenderingIntentDefault,
        )
        request = Vision.VNRecognizeTextRequest.alloc().init()
        request.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
        request.setRecognitionLanguages_(LANGUAGES)
        request.setUsesLanguageCorrection_(True)
        bind_to_cpu(request)
        handler = Vision.VNImageRequestHandler.alloc().initWithCGImage_options_(picture, None)
        ok, error = handler.performRequests_error_([request], None)
        if not ok:
            raise RuntimeError(f"Apple Vision failed: {error}")
        lines = []
        for observation in request.results() or []:
            best = observation.topCandidates_(1)[0]
            box = observation.boundingBox()
            x0 = max(0, int(box.origin.x * width))
            x1 = min(width, int((box.origin.x + box.size.width) * width) + 1)
            y0 = max(0, int((1 - box.origin.y - box.size.height) * height))
            y1 = min(height, int((1 - box.origin.y) * height) + 1)
            if x1 > x0 and y1 > y0:
                line = {"text": str(best.string()), "confidence": round(float(best.confidence()), 2),
                        "bbox": [x0, y0, x1, y1]}
                line["words"] = _vision_words(best, line, width, height)
                lines.append(line)
    return reading_order(lines)


# Jobs：worker 行程執行的內容。引數與結果跨行程邊界。

VISION_DOCS_BIN = Path(__file__).resolve().parent / "vision-docs-native"


def vision_docs_available() -> bool:
    """原生 Swift RecognizeDocumentsRequest 輔助程式已編譯且可執行時為 True。"""
    return VISION_DOCS_BIN.is_file() and os.access(VISION_DOCS_BIN, os.X_OK)


def format_document_markdown(doc: dict[str, Any]) -> str:
    """把 RecognizeDocumentsRequest 的段落、清單與表格算繪成 Markdown。"""
    blocks: list[str] = []
    for paragraph in doc.get("paragraphs", []):
        text = str(paragraph).strip()
        if text:
            blocks.append(text)
    for items in doc.get("lists", []):
        rendered = [f"- {str(item).strip()}" for item in items if str(item).strip()]
        if rendered:
            blocks.append("\n".join(rendered))
    for table in doc.get("tables", []):
        rows = [[str(cell).replace("\n", " ").strip() for cell in row] for row in table if row]
        if not rows:
            continue
        width = max(len(r) for r in rows)
        padded = [r + [""] * (width - len(r)) for r in rows]
        lines = [
            "| " + " | ".join(padded[0]) + " |",
            "| " + " | ".join(["---"] * width) + " |",
        ]
        for row in padded[1:]:
            lines.append("| " + " | ".join(row) + " |")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def vision_document(image: Image.Image, *, timeout: float = 30.0) -> dict[str, Any] | None:
    """經 Swift CLI 執行原生 macOS 26+ RecognizeDocumentsRequest，不可用時回傳 None。"""
    if not vision_docs_available():
        return None
    with tempfile.NamedTemporaryFile(suffix=".png", delete=True) as tmp:
        image.save(tmp.name, format="PNG")
        cmd = [str(VISION_DOCS_BIN), tmp.name]
        if LANGUAGES:
            cmd.extend(["--languages", ",".join(LANGUAGES)])
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
        except (OSError, subprocess.SubprocessError):
            return None
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict) or not data.get("supported"):
        return None
    data["markdown"] = format_document_markdown(data)
    return data


def warm():
    """現在載入 Vision 模型，使第一個請求不必等。"""
    vision_lines(Image.new("RGB", (64, 64), "white"))

