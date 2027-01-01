"""worker 行程執行的內容。引數與結果跨行程邊界傳遞。

行程只載入其工作所需的東西：fast 池載入 PP-OCRv6、Apple Vision 與版面、表格模型，dual 池另載 SikaDeer-Flash-OCR，full 池
載入整個 SikaDeer-OCR。
"""
import fcntl
import io
import json
import os
from pathlib import Path

from typing import Any, NamedTuple

import numpy as np
from PIL import Image

import vision
from aigw.queueing import Rejected
from config import load_config
from documents.encryption import stored
from documents.render import PageRef, count_pages as pages_in, oversize, render
from pipeline.native import native
from recognizers.base import ReadOptions

config = load_config()
loaded = {}


def present(name):
    """某個模型的檔案是否存在？name：ppocr | flash | full | structure。"""
    models = config.models
    if name == "ppocr":
        return all((models.ppocr / part / "inference.onnx").is_file() for part in ("det", "rec"))
    if name == "flash":
        weights = "onnx/flash.int8.onnx" if config.recognizer.b_backend == "onnx" else "model.safetensors"
        return (models.sikadeer / weights).is_file() and (models.sikadeer / "charset.json").is_file()
    if name == "structure":
        return all((models.structure / part / "inference.onnx").is_file() for part in ("layout", "table"))
    return (models.sikadeer_full / "model.safetensors").is_file()


def structure():
    if "structure" not in loaded:
        from pipeline.structure import Structure

        loaded["structure"] = Structure(config.models.structure, config.cpu.det_threads)
    return loaded["structure"]


def engine():
    if "engine" not in loaded:
        from pipeline.dual_read_engine import DualReadEngine

        loaded["engine"] = DualReadEngine(config)
    return loaded["engine"]


def full():
    if "full" not in loaded:
        from recognizers.sikadeer_full_reader import SikaDeerFullReader

        # 一次載入一個行程，讓記憶體峰值不疊加
        with open(config.models.sikadeer_full / ".load.lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            loaded["full"] = SikaDeerFullReader(config.models.sikadeer_full, config.full.device, config.full.threads)
        print(f"SikaDeer-OCR loaded on {loaded['full'].device} (pid {os.getpid()})", flush=True)
    return loaded["full"]


def warm_fast():
    native()  # 在此刻而非第一頁時：屆時更新可能已改了原始碼
    vision.warm()
    if present("ppocr"):
        engine()


def warm_dual():
    native()
    if present("ppocr") and present("flash"):
        engine().reader_b


def warm_full():
    native()
    if present("full"):
        full()


def load(source):
    """位元組或內嵌 data URI 形式的圖片，或上傳文件中的一頁。"""
    if isinstance(source, PageRef):
        return render(source, vision.MAX_PIXELS)
    return vision.decode_image(source)


class Read(NamedTuple):
    """一頁以及呼叫端對讀取它的要求。只給來源時以預設值讀取。"""

    source: object
    options: ReadOptions


def unpack(job):
    return (job.source, job.options) if isinstance(job, Read) else (job, ReadOptions())


def page(source):
    """-> (其尺寸, 原樣的頁面, 讀取用的頁面：褪色或偏暗者已展開階調)"""
    from pipeline.preprocess.stages.lighting import full_range  # OpenCV 供讀取的行程使用，而非負責回應的那個

    image = load(source)
    pixels = np.asarray(image)
    return image.size, pixels, full_range(pixels) if config.preprocess.full_range else pixels


def graded(pixels, result, engine="pp-ocr"):
    """附上頁面好不好讀的結果，依原樣頁面量測，並按讀它的引擎評級。"""
    from pipeline import quality

    result["quality"] = quality.measure(pixels, result["lines"], engine, config.preprocess.full_range)
    return result


def count_pages(upload):
    path, media_type, key = upload
    return pages_in(path, media_type, key)


def apple_vision(source):
    """apple-vision：(size, result)。"""
    size, came, pixels = page(source)
    lines = vision.vision_lines(Image.fromarray(pixels))
    return size, graded(came, {"text": "\n".join(line["text"] for line in lines), "lines": lines,
                               "model_versions": {"apple_vision": vision.version()}}, "apple-vision")


def apple_vision_document(source):
    """結構化的 Apple Vision 文件擷取（macOS 26+ RecognizeDocumentsRequest），附備援。"""
    size, came, pixels = page(source)
    doc = vision.vision_document(Image.fromarray(pixels))
    if doc is None:
        return apple_vision(source)
    text = doc["markdown"] or "\n".join(doc.get("paragraphs", []))
    return size, {
        "text": text,
        "markdown": doc["markdown"],
        "document": doc,
        "lines": [],
        "model_versions": {"apple_vision": vision.version(), "apple_vision_documents": "native"},
    }


def pp_ocr(job):
    source, options = unpack(job)
    size, came, pixels = page(source)
    return size, graded(came, engine().read_single(pixels, options))


def page_turn(source):
    """頁面的狀態，以結果中的 `rotation` 與 `model_versions` 呈現：auto-ocr 在未讀就把頁面送給視覺模型之前會先詢問。"""
    _, _, pixels = page(source)
    upright = engine().orientation
    if not upright:
        return {"rotation": 0, "model_versions": {}}
    return {"rotation": upright.page_turn(pixels), "model_versions": {"orientation": upright.version}}


def pp_ocr_described(job):
    """單趟的 pp-ocr + layout／表格：頁面只解碼算繪一次，而非兩次。"""
    source, options, task, stamp_fields = job
    size, came, pixels = page(source)
    result = graded(came, engine().read_single(pixels, options))
    models = structure()
    document = models.describe(pixels, result, stamp_fields)
    document["model_versions"] = {**result.get("model_versions", {}),
                                  "layout": models.layout.version, "table": models.table.version}
    if task == "json":
        document["text"] = json.dumps(document["regions"], ensure_ascii=False)
    return size, document


def pp_ocr_lines(source):
    """取自 PP-OCRv6 的行文字，供快速平行驗證 kv 表單擷取。"""
    _, _, pixels = page(source)
    return [line["text"] for line in engine().read_single(pixels)["lines"]]


def first_pass(job):
    """hybrid-ocr 前半段：(size, result, 爭議行的裁切圖)。"""
    source, options = unpack(job)
    size, came, pixels = page(source)
    result, crops = engine().first_pass(pixels, options)
    return size, graded(came, result), crops


def describe(job):
    """markdown 與 json：對已讀的行做版面與表格分析 -> 含 Markdown 與區域的結果；呼叫端指名時，附上應蓋章的位置。"""
    source, result, task, *stamp_fields = job
    _, _, pixels = page(source)
    models = structure()
    document = models.describe(pixels, result, *stamp_fields)
    document["model_versions"] = {**result.get("model_versions", {}),
                                  "layout": models.layout.version, "table": models.table.version}
    if task == "json":
        document["text"] = json.dumps(document["regions"], ensure_ascii=False)
    return document


def invoices(job):
    """(來源, 讀取結果) -> 這一頁上的發票與收據。條碼在原始頁面上找：攤平與縮圖之前。"""
    import zxingcpp

    from aigw import registry
    from pipeline.invoices import Code, of_page

    source, result = job
    image: Any = load(source)
    codes = []
    for found in zxingcpp.read_barcodes(image, formats=zxingcpp.BarcodeFormats(zxingcpp.BarcodeFormat.QRCode)):
        corners = (found.position.top_left, found.position.top_right,
                   found.position.bottom_right, found.position.bottom_left)
        across, down = [point.x for point in corners], [point.y for point in corners]
        codes.append(Code(bytes(found.bytes), [min(across), min(down), max(across), max(down)]))
    return of_page(result["lines"], codes, result.get("rotation", 0), image.size, registry.name_of)


def unknown_entities(entities):
    """在為此讀任何頁面之前，拒絕沒有對應規則的個資類型。"""
    from redaction import ENTITIES

    unknown = [kind for kind in entities if kind not in ENTITIES]
    if unknown:
        raise Rejected(400, f"unknown redact_entities {', '.join(unknown)}; available: {', '.join(ENTITIES)}")


def personal_data(job):
    """以字元框讀取的頁面上個資的位置：去識別化服務會塗黑的框，依相同規則找出（services/redact/src/redaction）。它們絕不帶
    有讀到的內容。"""
    from aigw_client.ocr import parse_result
    from redaction import Options, analyze

    source, result, entities = job
    image: Any = load(source)  # 型別檢查把各服務 virtualenv 的 Pillow 視為各自不同的類別
    reading = parse_result({**result, "width": image.width, "height": image.height, "engine": "", "seconds": 0})
    return [{"type": found.kind, "source": found.source, "bbox": list(found.box)}
            for found in analyze(image, reading, Options(entities=tuple(entities)))]


def refused_redaction(asked):
    """task=redact 的上傳在讀任何頁面前就拒絕做不到的要求，規則與去識別化服務的同步端點相同。"""
    from redaction import refused

    entities, visual, ocr_model, mask_review, pad, fill = asked
    reason = refused(entities, visual, ocr_model, mask_review, pad, fill, None)  # dpi 已由上傳表單檢查
    if reason:
        raise Rejected(400, reason)


# 去識別化服務直接收的影像格式
SENT_AS_IS = ("image/png", "image/jpeg", "image/webp", "image/bmp", "image/tiff")


def redaction_picture(job):
    """(PageRef, 文件頁數) -> (交給去識別化服務的位元組, 媒體類型)。單頁影像原樣送出，和同步端點收到的一樣；其他渲染
    成 PNG。塗好的頁面要保持原來的大小，所以過大的 PDF 頁面拒絕而非縮小。"""
    source, pages = job
    if source.media_type in SENT_AS_IS and pages == 1 and (
            source.media_type != "image/tiff" or pages_in(source.path, source.media_type, source.key) == 1):
        stored_as = stored(source.path, source.key)
        return stored_as if isinstance(stored_as, bytes) else Path(stored_as).read_bytes(), source.media_type
    if source.media_type == "application/pdf" and oversize(source, vision.MAX_PIXELS):
        raise Rejected(413, f"page {source.number} is larger than {vision.MAX_PIXELS // 1_000_000} megapixels "
                            f"at {source.dpi} dpi")
    out = io.BytesIO()
    load(source).save(out, "PNG")
    return out.getvalue(), "image/png"


def painted_page(job):
    """(塗好的 PNG, dpi) -> 紙張大小與原頁相同的單頁 PDF。"""
    from redaction import page_pdf

    picture, dpi = job
    image: Any = Image.open(io.BytesIO(picture))
    return page_pdf(image, dpi)


def read_disputed(crops):
    """爭議行裁切圖 -> 各自的 decoder 文字與其權重版本；裁切圖可能來自多個請求，每個請求取回自己那段清單。"""
    reader = full()
    return [(text, reader.version) for text in reader.read_lines(crops)]


def orientation():
    """full 池用的頁面方向模型；它或某個文字模型缺少時為 None。"""
    if "orientation" not in loaded:
        from pipeline.detector import TextDetector
        from pipeline.orientation import Orientation
        from recognizers import ppocr_v6_reader

        folder, detector = config.models.orientation, config.models.ppocr / "det"
        wanted = config.preprocess.orientation and all(
            (part / "inference.onnx").is_file() for part in (folder, detector, config.models.ppocr / "rec"))
        loaded["orientation"] = Orientation(folder, config.cpu.det_threads, TextDetector(
            detector, config.detector, config.cpu.det_threads, config.coreml),
            ppocr_v6_reader.from_config(config).read) if wanted else None
    return loaded["orientation"]


def read_kv_fast(source):
    """快速 kv 路徑：只在完整模型上執行 llm_read('kv')；由呼叫端拿 PP-OCRv6 的行驗證欄位。"""
    size, _, pixels = page(source)
    upright = orientation()
    turn = upright.page_turn(pixels) if upright else 0
    if turn:
        pixels = np.ascontiguousarray(np.rot90(pixels, turn // 90))
    reader = full()
    versions = {"sikadeer_full": reader.version, **({"orientation": upright.version} if upright else {})}
    return size, {**reader.read_kv_fast(pixels), "rotation": turn, "model_versions": versions}


def read_page(job):
    """完整模型處理整頁，先轉正：它對橫躺的頁面什麼都讀不到。"""
    source, task = job
    size, _, pixels = page(source)
    upright = orientation()
    turn = upright.page_turn(pixels) if upright else 0
    if turn:
        pixels = np.ascontiguousarray(np.rot90(pixels, turn // 90))
    reader = full()
    versions = {"sikadeer_full": reader.version, **({"orientation": upright.version} if upright else {})}
    return size, {**reader.read(pixels, task), "rotation": turn, "model_versions": versions}
