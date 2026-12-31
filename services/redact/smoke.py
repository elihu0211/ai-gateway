"""對執行中的服務塗抹一頁真實頁面與一個真實 PDF；任一失敗就以非零結束。

健康檢查端點只證明程序有回應。本腳本證明整條鏈路仍可運作：OCR 服務讀頁面，版面與 Apple Vision 尋找非文字
內容，pdfium 渲染並重建 PDF，回來的結果大小相同。`scripts/update.sh` 會回復弄壞它的更新。
"""
import base64
import io
import json
import pathlib
import sys
import urllib.request
from typing import Any

from PIL import Image

root = pathlib.Path(__file__).resolve().parents[2]
source = (root / "samples/hello.png").read_bytes()


def redact(raw: bytes, media_type: str, **fields: Any) -> dict[str, Any]:
    page = f"data:{media_type};base64," + base64.b64encode(raw).decode()
    body = {"model": "redact", "ocr_model": "apple-vision", **fields,
            "messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": page}}]}]}
    request = urllib.request.Request(f"http://127.0.0.1:{sys.argv[1]}/v1/chat/completions", json.dumps(body).encode(),
                                     {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=300) as reply:
        return json.loads(json.load(reply)["choices"][0]["message"]["content"])


def decoded(uri: str) -> bytes:
    return base64.b64decode(uri.partition(",")[2])


size = Image.open(io.BytesIO(source)).size
result = redact(source, "image/png", visual=["faces", "barcodes"])
painted = Image.open(io.BytesIO(decoded(result["image"])))
if painted.size != size or painted.size != (result["width"], result["height"]):
    sys.exit("smoke test: redact returned a picture of another size")
print("smoke test: redact image ok")

document = io.BytesIO()
Image.open(io.BytesIO(source)).convert("RGB").save(document, "PDF", resolution=72)
result = redact(document.getvalue(), "application/pdf", dpi=72)
if not decoded(result["pdf"]).startswith(b"%PDF-") or [(p["width"], p["height"]) for p in result["pages"]] != [size]:
    sys.exit("smoke test: redact returned no PDF of the same page")
print("smoke test: redact pdf ok")
