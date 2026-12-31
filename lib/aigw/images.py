"""各服務接受的影像格式。"""

# 給 Pillow 的 Image.open(formats=...) 用。它預設會開約 40 種格式，其中大多沒有人拿來掃描，而每一種都是
# 惡意檔案可以下手的一個解析器；機器上有 Ghostscript 時，EPS 甚至會啟動它。
FORMATS = ("PNG", "JPEG", "TIFF", "WEBP", "BMP")
HEIC_BRANDS = (b"heic", b"heix", b"hevc", b"hevx", b"mif1", b"msf1")
NAMES = "PNG, JPEG, TIFF, WebP, BMP or HEIC"
PILLOW_NAMES = "PNG, JPEG, TIFF, WebP or BMP"
DOCUMENT_TYPES = frozenset({
    "application/pdf", "image/png", "image/jpeg", "image/tiff", "image/webp", "image/bmp", "image/heic",
})


def media_type(head: bytes) -> str | None:
    """依內容判斷，不看檔名，也不看呼叫端的宣稱。"""
    if head.startswith(b"%PDF-"):
        return "application/pdf"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith((b"II*\x00", b"MM\x00*")):
        return "image/tiff"
    if head.startswith(b"RIFF") and head[8:12] == b"WEBP":
        return "image/webp"
    if head.startswith(b"BM"):
        return "image/bmp"
    if len(head) >= 12 and head[4:8] == b"ftyp" and head[8:12] in HEIC_BRANDS:
        return "image/heic"
    return None
