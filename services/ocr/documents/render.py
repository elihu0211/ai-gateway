"""把上傳的檔案轉成頁面影像。在 worker 行程中執行：損壞或惡意的檔案因此只能拖垮正在讀它的行程。PDF 還要再隔一個行程，在沙箱
中解析（aigw/pdf.py）。
"""
from __future__ import annotations

import atexit
import io
import math
import os
import threading
import time
from pathlib import Path
from typing import NamedTuple, cast

from PIL import Image, UnidentifiedImageError

from aigw import pdf
from aigw.images import FORMATS
from aigw.queueing import Rejected
from documents.encryption import stored
from pipeline.pixels import to_rgb

# 頁碼清單的字元數或其中數字的個數上限：拆解一份和請求上限一樣長的清單要耗掉數 GB
MAX_SELECTION = 1000


class PageRef(NamedTuple):
    """已儲存上傳檔的一頁；夠小，可交給 worker 行程。"""

    path: str
    media_type: str
    number: int
    dpi: int
    key: bytes = b""  # 文件金鑰；空的表示檔案是明文


def parse_pages(spec: str) -> list[tuple[int, int]]:
    """"1-3,5" -> [(1, 3), (5, 5)]"""
    ranges = []
    for part in spec.split(","):
        first, dash, last = part.strip().partition("-")
        last = last if dash else first
        if not (first.isdecimal() and last.isdecimal() and 0 < int(first) <= int(last)):
            raise Rejected(400, 'pages must be page numbers and ranges from 1, such as "1-3,5"')
        ranges.append((int(first), int(last)))
    return ranges


def select_pages(spec: str | None, count: int) -> list[int]:
    """要求的頁碼，依序且不重複；None：全部 `count` 頁。"""
    if spec is None:
        return list(range(1, count + 1))
    chosen: set[int] = set()
    for first, last in parse_pages(spec):
        if last > count:
            raise Rejected(400, f"page {last} was asked for, the file has {count}")
        chosen.update(range(first, last + 1))
    return sorted(chosen)


def count_pages(path: str, kind: str, key: bytes = b"") -> int:
    if kind == "application/pdf":
        with _open_pdf(stored(path, key)) as document:
            return document.count
    if kind != "image/tiff":
        return 1
    try:
        with _open_image(stored(path, key)) as image:
            return getattr(image, "n_frames", 1)
    except (UnidentifiedImageError, OSError) as error:
        raise Rejected(400, "cannot decode the image") from error


def render(page: PageRef, max_pixels: int) -> Image.Image:
    if page.media_type == "application/pdf":
        return _render_pdf(page, max_pixels)
    if page.media_type == "image/heic":
        # HEIC 由 macOS ImageIO 解碼，只在讀取用的行程載入
        from vision import decode_image
        source = stored(page.path, page.key)
        return decode_image(source if isinstance(source, bytes) else Path(source).read_bytes())
    try:
        with _open_image(stored(page.path, page.key)) as image:
            image.seek(page.number - 1)
            if image.width * image.height > max_pixels:
                raise Rejected(413, f"image larger than {max_pixels // 1_000_000} megapixels")
            return to_rgb(image)
    except (UnidentifiedImageError, Image.DecompressionBombError, EOFError, OSError) as error:
        raise Rejected(400, "cannot decode the image") from error


def oversize(page: PageRef, max_pixels: int) -> bool:
    """這頁 PDF 照 `page.dpi` 渲染會超過 `max_pixels`，也就是 render() 會把它縮小。"""
    with _pdf_turn:
        width, height = _pdf_cache.get(page.path, max_pixels, page.key).size(page.number - 1)
    return width * height * (page.dpi / 72) ** 2 > max_pixels


def _open_image(source: str | bytes) -> Image.Image:
    return Image.open(io.BytesIO(source) if isinstance(source, bytes) else source, formats=FORMATS)


def _open_pdf(source: str | bytes, max_pixels: int = 0) -> pdf.Document:
    try:
        return pdf.Document(source, max_pixels=max_pixels)
    except pdf.Unreadable as error:
        raise Rejected(400, "cannot open the PDF: it is damaged or needs a password") from error


PDF_CACHE_TTL = 15.0  # 閒置的沙箱 PDF 解析器在 worker 行程中保持開啟的秒數


class _PdfCache:
    """每個 worker 最多保留一個沙箱 PDF 解析器開啟，讓多頁算繪能重用。"""

    def __init__(self, ttl: float = PDF_CACHE_TTL) -> None:
        self.ttl = ttl
        self._lock = threading.Lock()
        self._key: tuple[str, int, int, int] | None = None
        self._doc: pdf.Document | None = None
        self._used_at = 0.0

    def close(self) -> None:
        with self._lock:
            self._close_locked()

    def _close_locked(self) -> None:
        if self._doc is not None:
            self._doc.close()
            self._doc = None
            self._key = None

    def get(self, path: str, max_pixels: int, file_key: bytes = b"") -> pdf.Document:
        stat = os.stat(path)
        key = (path, stat.st_mtime_ns, stat.st_size, max_pixels)
        now = time.monotonic()
        with self._lock:
            if self._doc is not None and (self._key != key or now - self._used_at > self.ttl):
                self._close_locked()
            if self._doc is None:
                self._doc = _open_pdf(stored(path, file_key), max_pixels)
                self._key = key
            self._used_at = now
            return self._doc

    def discard(self) -> None:
        with self._lock:
            self._close_locked()


_pdf_cache = _PdfCache()
# 一個解析器一次只回答一個問題，而回答的行程會從多個執行緒算繪。
_pdf_turn = threading.Lock()
atexit.register(_pdf_cache.close)


def close_pdf_cache() -> None:
    _pdf_cache.close()


def _render_pdf(page: PageRef, max_pixels: int) -> Image.Image:
    with _pdf_turn:
        try:
            document = _pdf_cache.get(page.path, max_pixels, page.key)
            width, height = document.size(page.number - 1)  # 單位為點，72 點 = 1 英吋
            # 超大紙張縮小算繪，而非拒絕
            scale = min(page.dpi / 72, math.sqrt(max_pixels / (width * height)))
            # lib/ 是依另一個環境的 Pillow 做型別檢查
            return cast("Image.Image", document.render(page.number - 1, scale))
        except pdf.Unreadable as error:
            _pdf_cache.discard()
            raise Rejected(400, f"cannot render page {page.number} of the PDF") from error
        except OSError as error:
            _pdf_cache.discard()
            raise Rejected(400, "cannot open the PDF: it is damaged or needs a password") from error
        except BaseException:
            _pdf_cache.discard()
            raise
