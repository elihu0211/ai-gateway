"""services/mlx-ocr/worker.py 的單元測試（不需要真正的權重）。"""
import base64
import io
import json
import pathlib
import sys
import types
import unittest
from unittest import mock

from fastapi.testclient import TestClient
from PIL import Image

SERVICE_DIR = pathlib.Path(__file__).resolve().parents[1]
ROOT = SERVICE_DIR.parents[1]
for p in (str(ROOT / "lib"), str(SERVICE_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import worker  # noqa: E402


def _answers(pieces: list[str], reason: str | None):
    """替身的 stream_generate：逐段給出回答，最後一段帶結束原因。"""
    def stream(*args: object, **more: object):
        for at, text in enumerate(pieces, 1):
            yield types.SimpleNamespace(text=text, finish_reason=reason if at == len(pieces) else None)

    return stream


def _png_data_uri() -> str:
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (255, 255, 255)).save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def _asked(**more: object) -> dict:
    """一個可讀的 chat 請求；`more` 覆蓋其中的欄位。"""
    image = {"type": "image_url", "image_url": {"url": _png_data_uri()}}
    return {"model": "paddleocr-vl", "messages": [{"role": "user", "content": [image]}], **more}


class MlxOcrServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.client = TestClient(worker.app)

    def test_health(self) -> None:
        resp = self.client.get("/health")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["status"], "ok")
        self.assertEqual(body["model"], "paddleocr-vl")
        self.assertIn("paddleocr-vl", body["models"])
        self.assertIn("uzhi-ocr", body["models"])
        self.assertIn("bodies", body)

    def test_passes_in_memory_image_without_temp_file(self) -> None:
        seen: list[object] = []

        def fake_stream(_model: object, _proc: object, _prompt: object, images: list[object], **_more: object):
            seen.extend(images)
            yield types.SimpleNamespace(text="臺北市", finish_reason="stop")

        library = {"mlx_vlm": types.SimpleNamespace(stream_generate=fake_stream),
                   "mlx_vlm.prompt_utils": types.SimpleNamespace(apply_chat_template=lambda *args, **more: "prompt")}
        with mock.patch.dict(sys.modules, library), mock.patch.object(
            worker, "weights_present", return_value=True
        ), mock.patch.object(worker, "_ensure_loaded", return_value=(None, None, None)):
            resp = self.client.post("/v1/chat/completions", json=_asked())
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(seen), 1)
        self.assertIsInstance(seen[0], Image.Image)

    def test_body_budget_rejects_with_429_and_oversize_with_413(self) -> None:
        tight = worker.Bodies(worker.MAX_BODY, 10)
        tight.places.add(worker.Place(10))
        with mock.patch.object(worker, "bodies", tight):
            resp = self.client.post("/v1/chat/completions", json=_asked())
        self.assertEqual(resp.status_code, 429)
        self.assertIn("request bodies", resp.json()["error"]["message"])
        with mock.patch.object(worker, "MAX_BODY", 16):
            resp = self.client.post("/v1/chat/completions", json=_asked())
        self.assertEqual(resp.status_code, 413)

    def test_uzhi_ocr_mocked(self) -> None:
        with mock.patch.object(worker, "weights_present", return_value=True), mock.patch.object(
            worker, "_run_mlx", return_value=("統一編號：12345678", False)
        ):
            resp = self.client.post(
                "/v1/chat/completions",
                json={
                    "model": "uzhi-ocr",
                    "messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": _png_data_uri()}}]}],
                },
            )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["model"], "uzhi-ocr")
        self.assertEqual(resp.json()["choices"][0]["message"]["content"], "統一編號：12345678")

    def test_chat_completions_mocked(self) -> None:
        with mock.patch.object(worker, "weights_present", return_value=True), mock.patch.object(
            worker, "_run_mlx", return_value=("臺北市政府", False)
        ):
            resp = self.client.post(
                "/v1/chat/completions",
                json={
                    "model": "paddleocr-vl",
                    "messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": _png_data_uri()}}]}],
                },
            )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["choices"][0]["message"]["content"], "臺北市政府")

    def test_a_caller_who_left_while_waiting_is_not_read_for(self) -> None:
        async def gone(_request: object) -> bool:
            return True

        with mock.patch.object(worker, "weights_present", return_value=True), mock.patch.object(
            worker, "_run_mlx", return_value=("臺北市政府", False)
        ) as read, mock.patch("starlette.requests.Request.is_disconnected", gone):
            resp = self.client.post("/v1/chat/completions", json=_asked())
        self.assertEqual(resp.status_code, 499)
        read.assert_not_called()

    def test_a_stream_is_the_answer_as_events(self) -> None:
        asked = {"model": "paddleocr-vl", "stream": True,
                 "messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": _png_data_uri()}}]}]}
        with mock.patch.object(worker, "weights_present", return_value=True), mock.patch.object(
            worker, "_run_mlx", return_value=("臺北市政府", False)
        ):
            resp = self.client.post("/v1/chat/completions", json=asked)
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.headers["content-type"].startswith("text/event-stream"))
        events = [event for event in resp.text.split("\n\n") if event]
        self.assertEqual(events[-1], "data: [DONE]")
        self.assertEqual(json.loads(events[1].removeprefix("data: "))["choices"][0]["delta"], {"content": "臺北市政府"})

    def test_a_reading_cut_off_at_the_token_limit_says_so(self) -> None:
        asked = {"model": "paddleocr-vl",
                 "messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": _png_data_uri()}}]}]}
        for reason, said in (("length", "length"), ("stop", "stop"), (None, "stop")):
            library = {"mlx_vlm": types.SimpleNamespace(stream_generate=_answers(["第一行"], reason)),
                       "mlx_vlm.prompt_utils": types.SimpleNamespace(apply_chat_template=lambda *args, **more: "prompt")}
            with self.subTest(reason=reason), mock.patch.dict(sys.modules, library), mock.patch.object(
                worker, "weights_present", return_value=True
            ), mock.patch.object(worker, "_ensure_loaded", return_value=(None, None, None)):
                resp = self.client.post("/v1/chat/completions", json=asked)
                self.assertEqual(resp.json()["choices"][0]["finish_reason"], said)

    def test_a_page_the_model_cannot_finish_is_an_error_not_its_text(self) -> None:
        asked = {"model": "uzhi-ocr",
                 "messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": _png_data_uri()}}]}]}
        cases = (("repeating", ["臺北市政府\n"] * 200, 300, 422), ("too slow", ["字"] * 3, -1, 408))
        for name, pieces, seconds, status in cases:
            library = {"mlx_vlm": types.SimpleNamespace(stream_generate=_answers(pieces, None)),
                       "mlx_vlm.prompt_utils": types.SimpleNamespace(apply_chat_template=lambda *args, **more: "prompt")}
            with self.subTest(name), mock.patch.dict(sys.modules, library), mock.patch.object(
                worker, "weights_present", return_value=True
            ), mock.patch.object(worker, "_ensure_loaded", return_value=(None, None, None)), mock.patch.object(
                worker, "settings", types.SimpleNamespace(**{**vars(worker.settings), "mlx_ocr_job_timeout": seconds,
                                                              "mlx_ocr_queue_max_wait": 30})
            ):
                resp = self.client.post("/v1/chat/completions", json=asked)
                self.assertEqual(resp.status_code, status, resp.text)
                self.assertNotIn("臺北市政府", resp.text)

    def test_what_repeats_only_briefly_is_not_a_loop(self) -> None:
        for text in ("| |\n" * 20, "第一章........................ 3\n", "".join(f"第{i}筆 1,000\n" for i in range(300))):
            self.assertFalse(worker._looping(text), text[:20])
        self.assertTrue(worker._looping("好的。" + "再處理廠" * 120))

    def test_paddleocr_vl_is_given_a_larger_page_than_its_checkpoint_asks(self) -> None:
        # 函式庫的影像處理器，套用 checkpoint 設定的上限：只有權重以替身代替
        from mlx_vlm.models.paddleocr_vl.processing_paddleocr_vl import ImageProcessor

        def load(folder: str) -> tuple[None, types.SimpleNamespace]:
            return None, types.SimpleNamespace(image_processor=ImageProcessor(min_pixels=112896, max_pixels=1003520))

        def pixels(processor: types.SimpleNamespace) -> int:
            grid = processor.image_processor.preprocess(images=[Image.new("RGB", (3000, 4000))])["image_grid_thw"]
            return int(grid[0][1]) * int(grid[0][2]) * 14 * 14

        library = {"mlx_vlm": types.SimpleNamespace(load=load),
                   "mlx_vlm.utils": types.SimpleNamespace(load_config=lambda folder: None)}
        for name, limit in (("paddleocr-vl", worker.PADDLE_MAX_PIXELS), ("uzhi-ocr", 1003520)):
            with self.subTest(model=name), mock.patch.dict(sys.modules, library), mock.patch.dict(
                worker._loaded_state, clear=True
            ), mock.patch.object(worker, "weights_present", return_value=True):
                seen = pixels(worker._ensure_loaded(name)[1])
                self.assertLessEqual(seen, limit)
                self.assertGreater(seen, limit * 0.95)

    def test_heic_is_refused_without_naming_heic(self) -> None:
        raw = b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00" + b"\x00" * 32
        uri = "data:image/heic;base64," + base64.b64encode(raw).decode("ascii")
        with mock.patch.object(worker, "weights_present", return_value=True):
            resp = self.client.post(
                "/v1/chat/completions",
                json={"model": "paddleocr-vl",
                      "messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": uri}}]}]},
            )
        self.assertEqual(resp.status_code, 400)
        message = resp.json()["error"]["message"]
        self.assertIn("PNG, JPEG, TIFF, WebP or BMP", message)
        self.assertNotIn("HEIC", message)

    def test_error_cases(self) -> None:
        self.assertEqual(
            self.client.post("/v1/chat/completions", json={"model": "other", "messages": []}).status_code,
            404,
        )
        with mock.patch.object(worker, "weights_present", return_value=False):
            self.assertEqual(
                self.client.post(
                    "/v1/chat/completions",
                    json={"model": "paddleocr-vl", "messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": _png_data_uri()}}]}]},
                ).status_code,
                503,
            )
        with mock.patch.object(worker, "weights_present", return_value=True):
            self.assertEqual(
                self.client.post(
                    "/v1/chat/completions",
                    json={"model": "paddleocr-vl", "messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "https://example.com/a.png"}}]}]},
                ).status_code,
                400,
            )

    def test_every_error_has_a_code_and_says_whether_to_try_again(self) -> None:
        client = TestClient(worker.app, raise_server_exceptions=False)
        full = worker.Overloaded("queue full (1 jobs), retry later", 7)
        for asked, broken, status, code, wait in (
            (_asked(model="other"), None, 404, "not_found", None),
            (_asked(messages=[]), None, 400, "invalid_request", None),
            (_asked(max_tokens="many"), None, 422, "invalid_request", None),
            (_asked(), full, 429, "queue_full", "7"),
            (_asked(), RuntimeError("臺北市政府"), 500, "internal", None),
        ):
            with self.subTest(status=status, code=code), mock.patch.object(
                worker, "weights_present", return_value=True
            ), mock.patch.object(worker, "_run_mlx", side_effect=broken):
                resp = client.post("/v1/chat/completions", json=asked)
                error = resp.json()["error"]
                self.assertEqual((resp.status_code, error["code"], resp.headers.get("retry-after")), (status, code, wait))
                self.assertEqual((error["retryable"], error["retry_after"]), (wait is not None, wait and int(wait)))
                self.assertNotIn("臺北市政府", resp.text)
        with mock.patch.object(worker, "weights_present", return_value=False):
            resp = client.post("/v1/chat/completions", json=_asked(model="uzhi-ocr"))
        self.assertEqual((resp.status_code, resp.json()["error"]["code"], resp.headers["retry-after"]),
                         (503, "unavailable", "5"))
        resp = client.post("/v1/chat/completions", content=b"{oops")
        self.assertEqual((resp.status_code, resp.json()["error"]["message"][:12]), (422, "Invalid JSON"))


if __name__ == "__main__":
    unittest.main()
