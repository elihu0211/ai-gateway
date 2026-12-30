"""What the worker processes run. Arguments and results cross process boundaries.

A process loads only what its jobs need: the fast pool PP-OCRv6, Apple Vision and the layout and table
models, the dual pool also SikaDeer-Flash-OCR, the full pool the whole SikaDeer-OCR.
"""
import fcntl
import json
import os

from typing import Any, NamedTuple

import numpy as np
from PIL import Image

import vision
from aigw.queueing import Rejected
from config import load_config
from documents.render import PageRef, count_pages as pages_in, render
from pipeline.native import native
from recognizers.base import ReadOptions

config = load_config()
loaded = {}


def present(name):
    """Are the files of one model there? name: ppocr | flash | full | structure."""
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

        # load one process at a time, so memory peaks do not stack
        with open(config.models.sikadeer_full / ".load.lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            loaded["full"] = SikaDeerFullReader(config.models.sikadeer_full, config.full.device, config.full.threads)
        print(f"SikaDeer-OCR loaded on {loaded['full'].device} (pid {os.getpid()})", flush=True)
    return loaded["full"]


def warm_fast():
    native()  # now, not at the first page: an update may have changed the sources by then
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
    """An image as its bytes or as an inline data URI, or one page of an uploaded document."""
    if isinstance(source, PageRef):
        return render(source, vision.MAX_PIXELS)
    return vision.decode_image(source)


class Read(NamedTuple):
    """A page and what the caller asked of its reading. A bare source reads with the defaults."""

    source: object
    options: ReadOptions


def unpack(job):
    return (job.source, job.options) if isinstance(job, Read) else (job, ReadOptions())


def page(source):
    """-> (its size, the page as it came, the page as it is read: a faded or dark one with its levels spread out)"""
    from pipeline.preprocess.stages.lighting import full_range  # OpenCV is for the processes that read, not for the one that answers

    image = load(source)
    pixels = np.asarray(image)
    return image.size, pixels, full_range(pixels) if config.preprocess.full_range else pixels


def graded(pixels, result, engine="pp-ocr"):
    """The result with what the page is like to read from, measured on the page as it came and graded for the
    engine that read it."""
    from pipeline import quality

    result["quality"] = quality.measure(pixels, result["lines"], engine, config.preprocess.full_range)
    return result


def count_pages(upload):
    path, media_type = upload
    return pages_in(path, media_type)


def apple_vision(source):
    """apple-vision: (size, result)."""
    size, came, pixels = page(source)
    lines = vision.vision_lines(Image.fromarray(pixels))
    return size, graded(came, {"text": "\n".join(line["text"] for line in lines), "lines": lines,
                               "model_versions": {"apple_vision": vision.version()}}, "apple-vision")


def apple_vision_document(source):
    """Structured Apple Vision document extraction (macOS 26+ RecognizeDocumentsRequest), with fallback."""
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
    """How a page stands, as `rotation` and `model_versions` of a result: auto-ocr asks before it sends a page to the
    vision model unread."""
    _, _, pixels = page(source)
    upright = engine().orientation
    if not upright:
        return {"rotation": 0, "model_versions": {}}
    return {"rotation": upright.page_turn(pixels), "model_versions": {"orientation": upright.version}}


def pp_ocr_described(job):
    """Single-pass pp-ocr + layout/tables: decodes and renders the page once instead of twice."""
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
    """Line texts from PP-OCRv6 for fast parallel verification of kv form extraction."""
    _, _, pixels = page(source)
    return [line["text"] for line in engine().read_single(pixels)["lines"]]


def first_pass(job):
    """hybrid-ocr, first half: (size, result, crops of the disputed lines)."""
    source, options = unpack(job)
    size, came, pixels = page(source)
    result, crops = engine().first_pass(pixels, options)
    return size, graded(came, result), crops


def describe(job):
    """markdown and json: layout and tables over lines already read -> the result with Markdown and regions, and
    with the places that should carry a stamp where the caller names some."""
    source, result, task, *stamp_fields = job
    _, _, pixels = page(source)
    models = structure()
    document = models.describe(pixels, result, *stamp_fields)
    document["model_versions"] = {**result.get("model_versions", {}),
                                  "layout": models.layout.version, "table": models.table.version}
    if task == "json":
        document["text"] = json.dumps(document["regions"], ensure_ascii=False)
    return document


def unknown_entities(entities):
    """Refuses a kind of personal data that there is no rule for, before a page is read for it."""
    from redaction import ENTITIES

    unknown = [kind for kind in entities if kind not in ENTITIES]
    if unknown:
        raise Rejected(400, f"unknown redact_entities {', '.join(unknown)}; available: {', '.join(ENTITIES)}")


def personal_data(job):
    """Where personal data stands on a page that was read with character boxes: the boxes the de-identification
    service would paint, found by the same rules (services/redact/src/redaction). They never carry what was read."""
    from aigw_client.ocr import parse_result
    from redaction import Options, analyze

    source, result, entities = job
    image: Any = load(source)  # the type check sees the Pillow of each service's virtualenv as a class of its own
    reading = parse_result({**result, "width": image.width, "height": image.height, "engine": "", "seconds": 0})
    return [{"type": found.kind, "source": found.source, "bbox": list(found.box)}
            for found in analyze(image, reading, Options(entities=tuple(entities)))]


def read_disputed(crops):
    """Disputed line crops -> for each, the decoder's text and the version of its weights; crops may come from several
    requests, and each gets back its own part of the list."""
    reader = full()
    return [(text, reader.version) for text in reader.read_lines(crops)]


def orientation():
    """The page direction model for the full pool, or None when it or a text model is missing."""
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
    """Fast kv path: run only llm_read('kv') on the full model; caller verifies fields against PP-OCRv6 lines."""
    size, _, pixels = page(source)
    upright = orientation()
    turn = upright.page_turn(pixels) if upright else 0
    if turn:
        pixels = np.ascontiguousarray(np.rot90(pixels, turn // 90))
    reader = full()
    versions = {"sikadeer_full": reader.version, **({"orientation": upright.version} if upright else {})}
    return size, {**reader.read_kv_fast(pixels), "rotation": turn, "model_versions": versions}


def read_page(job):
    """The full model on a whole page, turned upright first: it reads nothing on a sideways one."""
    source, task = job
    size, _, pixels = page(source)
    upright = orientation()
    turn = upright.page_turn(pixels) if upright else 0
    if turn:
        pixels = np.ascontiguousarray(np.rot90(pixels, turn // 90))
    reader = full()
    versions = {"sikadeer_full": reader.version, **({"orientation": upright.version} if upright else {})}
    return size, {**reader.read(pixels, task), "rotation": turn, "model_versions": versions}
