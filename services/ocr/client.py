"""範例用戶端。用法：client.py <model> <圖片或 PDF> [text|markdown|json|kv]"""
import base64
import io
import mimetypes
import os
import sys

from openai import OpenAI

if len(sys.argv) < 3:
    sys.exit(__doc__)

client = OpenAI(
    base_url=os.environ.get("OCR_BASE_URL", "http://127.0.0.1:4000/v1"),
    api_key=os.environ["OCR_API_KEY"],
    # 佇列滿時會回 429，因此讓 SDK 退避後重試；一頁可能在佇列中等上數分鐘
    max_retries=8,
    timeout=600,
)


def pages(path):
    """Data URI。PDF 逐頁算繪（有文字層的頁面不需要 OCR）。"""
    if path.lower().endswith(".pdf"):
        import pypdfium2

        for page in pypdfium2.PdfDocument(path):
            buffer = io.BytesIO()
            page.render(scale=200 / 72).to_pil().save(buffer, "PNG")
            yield "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode()
    else:
        mime = mimetypes.guess_type(path)[0] or "image/png"
        with open(path, "rb") as file:
            yield f"data:{mime};base64," + base64.b64encode(file.read()).decode()


model, path = sys.argv[1], sys.argv[2]
extra = {"task": sys.argv[3]} if len(sys.argv) > 3 else {}
for url in pages(path):
    reply = client.chat.completions.create(
        model=model,
        messages=[{"role": "user", "content": [{"type": "image_url", "image_url": {"url": url}}]}],
        extra_body=extra,
    )
    print(reply.choices[0].message.content)
