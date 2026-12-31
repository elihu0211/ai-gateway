"""Unit tests for services/mlx-ocr/worker.py (no real weights required)."""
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


def _png_data_uri() -> str:
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (255, 255, 255)).save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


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
            resp = self.client.post("/v1/ocr", json={"document": {"type": "image_url", "image_url": _png_data_uri()}})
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

    def test_ocr_endpoint_mocked(self) -> None:
        with mock.patch.object(worker, "weights_present", return_value=True), mock.patch.object(
            worker, "_run_mlx", return_value=("| 品項 | 金額 |", False)
        ):
            resp = self.client.post(
                "/v1/ocr",
                json={"model": "paddleocr-vl", "document": {"image_url": _png_data_uri()}, "task": "table"},
            )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["pages"][0]["markdown"], "| 品項 | 金額 |")

    def read(self, cut: bool = False, **options: object) -> dict:
        with mock.patch.object(worker, "weights_present", return_value=True), mock.patch.object(
            worker, "_run_mlx", return_value=("臺北市政府", cut)
        ):
            resp = self.client.post("/v1/ocr", json={"model": "uzhi-ocr", "document": {"image_url": _png_data_uri()},
                                                     **options})
        self.assertEqual(resp.status_code, 200, resp.text)
        return resp.json()

    def test_an_ocr_answer_has_every_field_the_sdk_of_mistral_requires(self) -> None:
        answer = self.read()
        size = len(base64.b64decode(_png_data_uri().partition(",")[2]))
        self.assertEqual({name: answer[name] for name in ("pages", "model", "usage_info", "warnings")}, {
            "pages": [{"index": 0, "markdown": "臺北市政府", "images": [],
                       "dimensions": {"dpi": 200, "width": 64, "height": 64}}],
            "model": "uzhi-ocr", "usage_info": {"pages_processed": 1, "doc_size_bytes": size}, "warnings": []})

    def test_what_had_no_effect_and_a_text_cut_off_are_named(self) -> None:
        for given, cut, codes in (
            ({"task": "kv", "dpi": 300, "stamp_fields": ["姓名"]}, False,
             ["ignored_dpi", "ignored_stamp_fields", "ignored_task"]),
            ({"task": "table", "max_tokens": 10, "id": "a", "char_boxes": False}, False, []),
            ({}, True, ["truncated"]),
        ):
            with self.subTest(given=given):
                self.assertEqual(self.read(cut, **given)["warnings"], [{"page": 1, "code": code} for code in codes])

    def test_a_reading_cut_off_at_the_token_limit_says_so(self) -> None:
        asked = {"model": "paddleocr-vl",
                 "messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": _png_data_uri()}}]}]}
        for reason, said in (("length", "length"), ("stop", "stop"), (None, "stop")):
            generated = types.SimpleNamespace(text="第一行", finish_reason=reason)
            library = {"mlx_vlm": types.SimpleNamespace(generate=lambda *args, **more: generated),
                       "mlx_vlm.prompt_utils": types.SimpleNamespace(apply_chat_template=lambda *args, **more: "prompt")}
            with self.subTest(reason=reason), mock.patch.dict(sys.modules, library), mock.patch.object(
                worker, "weights_present", return_value=True
            ), mock.patch.object(worker, "_ensure_loaded", return_value=(None, None, None)):
                resp = self.client.post("/v1/chat/completions", json=asked)
                self.assertEqual(resp.json()["choices"][0]["finish_reason"], said)

    def test_paddleocr_vl_is_given_a_larger_page_than_its_checkpoint_asks(self) -> None:
        # the image processor of the library, with the limit the checkpoint sets: only the weights are stood in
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
        image = {"document": {"image_url": _png_data_uri()}}
        client = TestClient(worker.app, raise_server_exceptions=False)
        full = worker.Overloaded("queue full (1 jobs), retry later", 7)
        for asked, broken, status, code, wait in (
            ({"model": "other"}, None, 404, "not_found", None),
            ({}, None, 400, "invalid_request", None),
            ({**image, "max_tokens": "many"}, None, 422, "invalid_request", None),
            ({**image, "bbox_annotation_format": {"type": "json_schema"}}, None, 400, "invalid_request", None),
            (image, full, 429, "queue_full", "7"),
            (image, RuntimeError("臺北市政府"), 500, "internal", None),
        ):
            with self.subTest(status=status, code=code), mock.patch.object(
                worker, "weights_present", return_value=True
            ), mock.patch.object(worker, "_run_mlx", side_effect=broken):
                resp = client.post("/v1/ocr", json=asked)
                error = resp.json()["error"]
                self.assertEqual((resp.status_code, error["code"], resp.headers.get("retry-after")), (status, code, wait))
                self.assertEqual((error["retryable"], error["retry_after"]), (wait is not None, wait and int(wait)))
                self.assertNotIn("臺北市政府", resp.text)
        with mock.patch.object(worker, "weights_present", return_value=False):
            resp = client.post("/v1/chat/completions", json={"model": "uzhi-ocr", "messages": []})
        self.assertEqual((resp.status_code, resp.json()["error"]["code"], resp.headers["retry-after"]),
                         (503, "unavailable", "5"))
        resp = client.post("/v1/ocr", content=b"{oops")
        self.assertEqual((resp.status_code, resp.json()["error"]["message"][:12]), (422, "Invalid JSON"))


if __name__ == "__main__":
    unittest.main()
