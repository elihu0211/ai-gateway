"""PDF 轉頁面圖片再轉回。

輸出的 PDF 只由塗過的圖片組成。原檔的文字層、表單欄位、註解、附件與文件資訊都不在裡面，所以黑框下沒有東西
可藏，其他東西也不會帶過去。頁面逐一建立、最後合併，長文件不會同時以解碼後的圖片全部保留在記憶體。

呼叫端的 PDF 在它自己的沙箱程序中解析（aigw/pdf.py）；只有本程序中塗過的圖片在這裡轉成 PDF。
"""
from __future__ import annotations

import io
import math
from collections.abc import Iterator
from contextlib import contextmanager

import pypdfium2
from aigw import pdf as sandbox
from PIL import Image


class PdfRefused(ValueError):
    """無法接收這個 PDF。`status` 是告訴呼叫端原因的 HTTP 狀態碼。"""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def is_pdf(raw: bytes) -> bool:
    """依內容判斷，不看呼叫端的宣稱。"""
    return raw.startswith(b"%PDF-")


@contextmanager
def open_pages(raw: bytes, dpi: int, max_pages: int, max_pixels: int):
    """產出（頁數, 以 `dpi` 渲染成 RGB 圖片的頁面迭代器）。

    在渲染第一頁之前檢查頁數與每頁尺寸，讓會被拒絕的 PDF 在讀任何內容前就被拒絕。過大的頁面拒絕而非縮小：
    圖片與由它們組成的 PDF 必須保持頁面尺寸。"""
    try:
        document = sandbox.Document(raw, max_pixels=max_pixels)
    except sandbox.Unreadable as error:
        raise PdfRefused(400, "cannot open the PDF: it is damaged or needs a password") from error
    with document:
        count = document.count
        if count == 0:
            raise PdfRefused(400, "the PDF has no pages")
        if count > max_pages:
            raise PdfRefused(413, f"the PDF has {count} pages; the limit is {max_pages}")
        scale = dpi / 72
        for number in range(count):
            try:
                width, height = document.size(number)  # 單位為點，每英寸 72 點
            except sandbox.Unreadable as error:
                raise PdfRefused(400, f"cannot read page {number + 1} of the PDF") from error
            if math.ceil(width * scale) * math.ceil(height * scale) > max_pixels:
                raise PdfRefused(413, f"page {number + 1} is larger than {max_pixels // 1_000_000} megapixels "
                                      f"at {dpi} dpi")

        def render() -> Iterator[Image.Image]:
            for number in range(count):
                try:
                    yield document.render(number, scale)
                except sandbox.Unreadable as error:
                    raise PdfRefused(400, f"cannot render page {number + 1} of the PDF") from error

        yield count, render()


def page_pdf(image: Image.Image, dpi: int) -> bytes:
    """裝這張圖片的單頁 PDF，紙張大小與渲染來源頁面相同。"""
    out = io.BytesIO()
    image.convert("RGB").save(out, "PDF", resolution=dpi, quality=95)
    return out.getvalue()


def merge(pages: list[bytes]) -> bytes:
    """由多個單頁 PDF 組成一個 PDF。pdfium 只用頁面建立：單頁帶的文件資訊不保留。"""
    merged = pypdfium2.PdfDocument.new()
    try:
        for data in pages:
            single = pypdfium2.PdfDocument(data)
            try:
                merged.import_pages(single)
            finally:
                single.close()
        out = io.BytesIO()
        merged.save(out)
        return out.getvalue()
    finally:
        merged.close()
