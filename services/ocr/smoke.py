"""對執行中的服務每個引擎做一次真實辨識；任一失敗即以非零結束。

健康端點只證明行程有回應。這個檢查證明它仍能做事，讓 `scripts/update.sh` 能回復弄壞推論的更新。
"""
import base64
import json
import pathlib
import sys
import urllib.request

root = pathlib.Path(__file__).resolve().parents[2]
sys.path[:0] = [str(root / "lib"), str(root / "services" / "ocr" / "src")]
from config import load_config  # noqa: E402

folders = load_config().models
base = f"http://127.0.0.1:{sys.argv[1]}"
image = "data:image/png;base64," + base64.b64encode((root / "samples/hello.png").read_bytes()).decode()

models = ["apple-vision", "pp-ocr"]
if (folders.ppocr / "det/inference.onnx").is_file() and (folders.ppocr / "rec/inference.onnx").is_file():
    models.append("auto-ocr")
if (folders.sikadeer / "onnx/flash.int8.onnx").is_file():
    models.append("hybrid-ocr")
if (folders.sikadeer_full / "model.safetensors").is_file():
    models.append("sikadeer-ocr")

checks = [(model, "text") for model in models]
# markdown 也會執行版面與表格模型
if (folders.structure / "layout/inference.onnx").is_file():
    checks.append(("pp-ocr", "markdown"))

for model, task in checks:
    body = {"model": model, "task": task,
            "messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": image}}]}]}
    request = urllib.request.Request(f"{base}/v1/chat/completions", json.dumps(body).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=300) as reply:
        text = json.load(reply)["choices"][0]["message"]["content"]
    if not text.strip():
        sys.exit(f"smoke test: {model} {task} returned no text")
    print(f"smoke test: {model} {task} ok")
