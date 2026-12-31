"""呼叫端離開就停止工作：閘道結束它對服務的呼叫，服務隨即丟掉排隊中的 job。

使用鎖定版本的 LiteLLM 搭配 gateway/config.yaml 與 gateway/run.sh 的啟動 hook、不接資料庫，擺在永不自行回應的替身
服務之前。需要 gateway/.venv（scripts/setup.sh），沒有時略過。
"""
import base64
import json
import os
import select
import socket
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LITELLM = ROOT / "gateway/.venv/bin/litellm"
KEY = "sk-disconnect-test"
IMAGE = "data:image/png;base64," + base64.b64encode((ROOT / "samples/hello.png").read_bytes()).decode()


class Stub(BaseHTTPRequestHandler):
    """扣住每個 POST 直到呼叫端關閉連線，並回報此事。"""

    arrived = threading.Semaphore(0)
    closed = threading.Semaphore(0)

    def do_POST(self):
        self.rfile.read(int(self.headers.get("content-length", 0)))
        type(self).arrived.release()
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if select.select([self.connection], [], [], 0.1)[0] and not self.connection.recv(1, socket.MSG_PEEK):
                type(self).closed.release()
                break
        self.close_connection = True

    def log_message(self, format, *args):
        pass


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@unittest.skipUnless(LITELLM.exists(), "the gateway is not installed (scripts/setup.sh)")
class Disconnect(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        stub = ThreadingHTTPServer(("127.0.0.1", 0), Stub)
        stub.daemon_threads = True
        threading.Thread(target=stub.serve_forever, daemon=True).start()
        cls.addClassCleanup(stub.server_close)
        cls.addClassCleanup(stub.shutdown)
        base = f"http://127.0.0.1:{stub.server_port}/v1"

        config = Path(folder.name) / "gateway.yaml"
        config.write_text("".join(  # 沒有資料庫，以及 gateway/run.sh 放入的新金鑰限制
            line for line in (ROOT / "gateway/config.yaml").read_text().splitlines(keepends=True)
            if not line.lstrip().startswith(("database_", "maximum_spend_logs", "max_parallel_requests: KEY_",
                                             "rpm_limit: KEY_"))))
        cls.port = free_port()
        env = {
            "PATH": os.environ["PATH"], "HOME": folder.name, "LITELLM_MODE": "PRODUCTION",
            "LITELLM_MASTER_KEY": KEY, "GATEWAY_MAX_REQUESTS": "8", "LITELLM_LOCAL_MODEL_COST_MAP": "True",
            "LITELLM_TELEMETRY_DISABLED": "true", "OCR_DOCUMENTS_URL": f"{base}/documents",
            "PYTHONPATH": f"{ROOT / 'gateway'}:{ROOT / 'lib'}",
            "LITELLM_WORKER_STARTUP_HOOKS": "hide_internals:install,record_caller:install,api_contract:install,documents_access:install,uploads_in_memory:install",
        }
        for service in ("OCR", "REDACT", "MLX_OCR"):
            env[f"{service}_API_BASE"], env[f"{service}_REQUEST_TIMEOUT"] = base, "60"
        cls.log = Path(folder.name) / "gateway.log"
        with cls.log.open("wb") as log:
            gateway = subprocess.Popen([LITELLM, "--config", config, "--host", "127.0.0.1", "--port", str(cls.port)],
                                       env=env, cwd=folder.name, stdout=log, stderr=subprocess.STDOUT)
        cls.addClassCleanup(gateway.wait, 30)
        cls.addClassCleanup(gateway.terminate)
        deadline = time.monotonic() + 120
        while True:
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{cls.port}/health/liveliness", timeout=2).close()
                return
            except OSError:
                if gateway.poll() is not None or time.monotonic() > deadline:
                    raise AssertionError("the gateway did not start:\n" + cls.log.read_text()[-4000:]) from None
                time.sleep(0.5)

    def abandon(self, path, body):
        """送出要求，服務一收到就掛斷。"""
        data = json.dumps(body).encode()
        caller = socket.create_connection(("127.0.0.1", self.port), timeout=10)
        try:
            caller.sendall((f"POST {path} HTTP/1.1\r\nHost: localhost\r\nAuthorization: Bearer {KEY}\r\n"
                            f"Content-Type: application/json\r\nContent-Length: {len(data)}\r\n\r\n").encode() + data)
            self.assertTrue(Stub.arrived.acquire(timeout=20), "the request did not reach the service:\n"
                            + self.log.read_text()[-4000:])
        finally:
            caller.close()
        self.assertTrue(Stub.closed.acquire(timeout=10), f"{path}: the gateway went on waiting for the service")

    def test_the_ocr_routes_of_litellm_answer_404(self):
        for path in ("/v1/ocr", "/ocr"):
            request = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=b"{}", method="POST",
                                             headers={"Authorization": f"Bearer {KEY}", "Content-Type": "application/json"})
            with self.assertRaises(urllib.error.HTTPError) as refused:
                urllib.request.urlopen(request, timeout=10)
            self.assertEqual(refused.exception.code, 404, path)

    def test_a_chat_call(self):
        for model in ("pp-ocr", "redact", "paddleocr-vl"):
            with self.subTest(model):
                self.abandon("/v1/chat/completions", {"model": model, "messages": [
                    {"role": "user", "content": [{"type": "image_url", "image_url": {"url": IMAGE}}]}]})

    def test_a_streamed_chat_call(self):
        self.abandon("/v1/chat/completions", {"model": "pp-ocr", "stream": True, "messages": [
            {"role": "user", "content": [{"type": "image_url", "image_url": {"url": IMAGE}}]}]})


if __name__ == "__main__":
    unittest.main()
