"""Unit tests for the two-stage `auto-ocr` smart router in services/ocr/worker.py."""
from __future__ import annotations

import base64
import io
import json
import pathlib
import sys
import tempfile
import types
import unittest
from concurrent.futures import ThreadPoolExecutor
from typing import Any, cast
from unittest import mock

import cv2
import numpy as np
from fastapi import Request
from PIL import Image

OCR_DIR = pathlib.Path(__file__).resolve().parents[1]
ROOT = OCR_DIR.parents[1]
for p in (str(ROOT / "lib"), str(OCR_DIR), str(OCR_DIR / "src")):
    if p not in sys.path:
        sys.path.insert(0, p)

import jobs  # noqa: E402
import worker  # noqa: E402
from aigw import document  # noqa: E402
from documents import render  # noqa: E402
from recognizers.base import ReadOptions  # noqa: E402


def _blurred(page: Image.Image) -> Image.Image:
    return Image.fromarray(cv2.GaussianBlur(np.asarray(page), (11, 11), 3.5))


def _fake_request(headers: dict[str, str] | None = None) -> Request:
    return cast(Request, types.SimpleNamespace(headers=headers or {}))


def _clean_page() -> Image.Image:
    arr = np.full((300, 400, 3), 255, dtype=np.uint8)
    for y in range(40, 260, 40):
        cv2.rectangle(arr, (40, y), (360, y + 10), (20, 20, 20), -1)
    return Image.fromarray(arr)


def _fast_pool(read: tuple, turn: int = 0) -> mock.AsyncMock:
    """The fast pool as auto-ocr asks it: how the page is turned, and what pp-ocr read on it."""
    turned = {"rotation": turn, "model_versions": {"orientation": "sha256:cls"}}
    return mock.AsyncMock(side_effect=lambda function, *_: turned if function is jobs.page_turn else read)


def _marked_page() -> Image.Image:
    """A clean page wider than high, with one corner painted: which way it was turned can be told."""
    page = np.asarray(_clean_page()).copy()
    page[0:20, 0:20] = (200, 0, 0)
    return Image.fromarray(page)


# two columns of level writing seen on a page that lies on its side: the boxes stand tall, the lines do not
_TALL_BOXES = [{"text": "第一行", "bbox": [left, 20, left + 20, 200], "confidence": 0.96} for left in (100, 150)]
_COLUMNS = [{**line, "vertical": True} for line in _TALL_BOXES]


class AutoRouterTests(unittest.IsolatedAsyncioTestCase):
    async def test_pre_pass_blurry_fax_escalates_without_fast_pass(self) -> None:
        blurred = _blurred(_clean_page())
        fast_mock = _fast_pool((blurred.size, {}))
        with (
            mock.patch.object(jobs, "load", return_value=blurred),
            mock.patch.object(jobs, "present", return_value=True),
            mock.patch.object(worker, "_call_mlx_vlm", return_value="VLM_BLUR"),
            mock.patch.object(worker, "run_fast", fast_mock),
        ):
            size, result = await worker.run_auto_ocr("src", ReadOptions(), _fake_request())
        self.assertEqual(size, blurred.size)
        self.assertEqual(result["text"], "VLM_BLUR")
        self.assertEqual(result["routed_to"], "paddleocr-vl")
        self.assertEqual(result["route_reason"], "blurry_fax")
        self.assertEqual([call.args[0] for call in fast_mock.await_args_list], [jobs.page_turn])  # pp-ocr did not run

    async def test_grey_paper_is_read_on_the_fast_path(self) -> None:
        grey = Image.fromarray(np.minimum(np.asarray(_clean_page()), 200).astype(np.uint8))
        fast_result: dict[str, Any] = {
            "text": "FAST_GREY",
            "lines": [{"bbox": [40, 40, 360, 60], "confidence": 0.97}],
        }
        vlm_mock = mock.Mock()
        with (
            mock.patch.object(jobs, "load", return_value=grey),
            mock.patch.object(jobs, "present", return_value=True),
            mock.patch.object(worker, "run_fast", mock.AsyncMock(return_value=(grey.size, fast_result))),
            mock.patch.object(worker, "_call_mlx_vlm", vlm_mock),
        ):
            _, result = await worker.run_auto_ocr("src", ReadOptions(), _fake_request())
        self.assertEqual(result["route_reason"], "fast_ok")
        vlm_mock.assert_not_called()

    async def test_post_pass_vertical_layout_escalates(self) -> None:
        clean = _clean_page()
        fast_result: dict[str, Any] = {
            "text": "FAST_VERTICAL",
            "lines": _COLUMNS,
        }
        with (
            mock.patch.object(jobs, "load", return_value=clean),
            mock.patch.object(jobs, "present", return_value=True),
            mock.patch.object(worker, "run_fast", mock.AsyncMock(return_value=(clean.size, fast_result))),
            mock.patch.object(worker, "_call_mlx_vlm", return_value="VLM_VERTICAL"),
        ):
            _, result = await worker.run_auto_ocr("src", ReadOptions(), _fake_request())
        self.assertEqual(result["text"], "VLM_VERTICAL")
        self.assertEqual(result["routed_to"], "paddleocr-vl")
        self.assertEqual(result["route_reason"], "vertical_layout")

    async def test_what_the_vision_model_read_is_the_text_of_the_document(self) -> None:
        # sent to the model before pp-ocr read the page (no lines), and after (the lines of pp-ocr stay)
        for page, kept in ((_blurred(_clean_page()), []), (_clean_page(), _COLUMNS)):
            fast_result: dict[str, Any] = {"text": "PP\nPP", "lines": _COLUMNS}
            with (
                self.subTest(lines=len(kept)),
                mock.patch.object(jobs, "load", return_value=page),
                mock.patch.object(jobs, "present", return_value=True),
                mock.patch.object(worker, "run_fast", _fast_pool((page.size, fast_result))),
                mock.patch.object(worker, "_call_mlx_vlm", return_value="VLM_PAGE"),
            ):
                asked = worker.ChatRequest.model_validate({"model": "auto-ocr", "messages": []})
                read = await worker.read_one(asked, "src", _fake_request())
                out = document.ocr([read], "image/png", b"x", "text")["pages"][0]
                self.assertEqual(out["text"], "VLM_PAGE")
                self.assertEqual(len(out["lines"]), len(kept))

    async def test_a_page_on_its_side_is_not_taken_for_columns(self) -> None:
        clean = _clean_page()
        fast_result: dict[str, Any] = {"text": "FAST_SIDEWAYS", "lines": _TALL_BOXES, "rotation": 90}
        vlm_mock = mock.Mock()
        with (
            mock.patch.object(jobs, "load", return_value=clean),
            mock.patch.object(jobs, "present", return_value=True),
            mock.patch.object(worker, "run_fast", _fast_pool((clean.size, fast_result))),
            mock.patch.object(worker, "_call_mlx_vlm", vlm_mock),
        ):
            _, result = await worker.run_auto_ocr("src", ReadOptions(), _fake_request())
        self.assertEqual(result["route_reason"], "fast_ok")
        vlm_mock.assert_not_called()

    async def test_the_model_is_sent_the_page_upright(self) -> None:
        sent: list[Image.Image] = []

        def answer(page: Image.Image, *_: Any) -> str:
            sent.append(page)
            return "VLM_UPRIGHT"

        # after pp-ocr, which says how the page was turned; and before it, where the fast pool is asked
        clean = _marked_page()
        for page, turn, fast_result in (
            (clean, 90, {"text": "PP", "lines": _COLUMNS, "rotation": 90}),
            (_blurred(clean), 270, {}),
        ):
            with (
                self.subTest(turn=turn),
                mock.patch.object(jobs, "load", return_value=page),
                mock.patch.object(jobs, "present", return_value=True),
                mock.patch.object(worker, "run_fast", _fast_pool((page.size, fast_result), turn)),
                mock.patch.object(worker, "_call_mlx_vlm", answer),
            ):
                size, result = await worker.run_auto_ocr("src", ReadOptions(), _fake_request())
                np.testing.assert_array_equal(np.asarray(sent[-1]), np.rot90(np.asarray(page), turn // 90))
                self.assertEqual(result["rotation"], turn)
                self.assertEqual(size, page.size)  # the size stays that of the page as it came

    async def test_the_result_names_the_model_that_wrote_the_page(self) -> None:
        read_by_ppocr = {"text": "PP", "lines": _COLUMNS, "model_versions": {"pp_ocrv6_rec": "sha256:rec"}}
        # before pp-ocr only the page direction was judged; after it, the lines of pp-ocr stay in the result
        for page, weights in ((_blurred(_clean_page()), "orientation"), (_clean_page(), "pp_ocrv6_rec")):
            with (
                self.subTest(weights=weights),
                mock.patch.object(jobs, "load", return_value=page),
                mock.patch.object(jobs, "present", return_value=True),
                mock.patch.object(worker, "run_fast", _fast_pool((page.size, dict(read_by_ppocr)))),
                mock.patch.object(worker, "_call_mlx_vlm", return_value="VLM"),
            ):
                _, result = await worker.run_auto_ocr("src", ReadOptions(), _fake_request())
                self.assertEqual(set(result["model_versions"]), {weights, "paddleocr_vl"})
                self.assertIsNone(result["model_versions"]["paddleocr_vl"])  # its service does not say which weights

    async def test_a_faded_page_reaches_the_model_with_its_levels_spread(self) -> None:
        faded = Image.fromarray((np.asarray(_clean_page()) // 4 + 150).astype(np.uint8))
        sent: list[np.ndarray] = []
        with (
            mock.patch.object(jobs, "load", return_value=faded),
            mock.patch.object(jobs, "present", return_value=True),
            mock.patch.object(worker, "run_fast", _fast_pool((faded.size, {"text": "PP", "lines": _COLUMNS}))),
            mock.patch.object(worker, "_call_mlx_vlm", lambda page, *_: sent.append(np.asarray(page)) or "VLM"),
        ):
            await worker.run_auto_ocr("src", ReadOptions(), _fake_request())
        self.assertEqual((int(sent[0].min()), int(sent[0].max())), (0, 255))

    async def test_a_page_of_a_document_job_is_turned_for_the_model_too(self) -> None:
        page = _blurred(_marked_page())
        reader = worker.PoolReader(mock.Mock())
        sent: list[np.ndarray] = []
        fast = _fast_pool((page.size, {}), 90)
        job = {"id": "doc_1", "model": "auto-ocr", "task": "text", "lane": "fast", "media_type": "image/png", "dpi": 200}
        with (
            mock.patch.object(jobs, "load", return_value=page),
            mock.patch.object(jobs, "present", return_value=True),
            mock.patch.object(reader, "run", lambda pool, function, payload, **_: fast(function)),
            mock.patch.object(worker, "_call_mlx_vlm", lambda upright, *_: sent.append(np.asarray(upright)) or "VLM"),
        ):
            result = await reader.read_page(job, 1)
        np.testing.assert_array_equal(sent[0], np.rot90(np.asarray(page)))
        self.assertEqual((result["text"], result["rotation"]), ("VLM", 90))

    def test_the_model_is_sent_the_pixels_of_the_page(self) -> None:
        page, payloads = _marked_page(), []

        def opened(request: Any, timeout: float) -> io.BytesIO:
            payloads.append(json.loads(request.data))
            return io.BytesIO(json.dumps({"choices": [{"message": {"content": "好"}, "finish_reason": "stop"}]}).encode())

        opener = mock.Mock()
        opener.open.side_effect = opened
        with mock.patch.object(worker.urllib.request, "build_opener", return_value=opener):
            worker._call_mlx_vlm(page, None)
            with mock.patch.object(worker, "VLM_MAX_IMAGE", 10_000):  # too large as PNG, and as JPEG at its own size
                noise = np.random.default_rng(0).integers(0, 256, (300, 400, 3), dtype=np.uint8)
                worker._call_mlx_vlm(Image.fromarray(noise), None)
        uris = [payload["messages"][0]["content"][0]["image_url"]["url"] for payload in payloads]
        self.assertEqual([uri.partition(";")[0] for uri in uris], ["data:image/png", "data:image/jpeg"])
        read = [Image.open(io.BytesIO(base64.b64decode(uri.partition(",")[2]))) for uri in uris]
        np.testing.assert_array_equal(np.asarray(read[0]), np.asarray(page))
        self.assertLessEqual(len(base64.b64decode(uris[1].partition(",")[2])), 10_000)
        self.assertLess(read[1].width, 400)  # scaled down until the model service takes it

    def test_an_empty_or_cut_off_answer_of_the_model_is_no_answer(self) -> None:
        def ask(content: str, finish_reason: str) -> str | None:
            body = {"choices": [{"message": {"content": content}, "finish_reason": finish_reason}]}
            opener = mock.Mock()
            opener.open.return_value = io.BytesIO(json.dumps(body).encode())
            with mock.patch.object(worker.urllib.request, "build_opener", return_value=opener):
                return worker._call_mlx_vlm(_clean_page(), None)

        self.assertEqual(ask("第一行", "stop"), "第一行")
        self.assertIsNone(ask("第一行", "length"))
        self.assertIsNone(ask(" \n", "stop"))

    async def test_post_pass_fallback_when_vlm_unavailable(self) -> None:
        clean = _clean_page()
        fast_result: dict[str, Any] = {
            "text": "FAST_FALLBACK",
            "lines": _COLUMNS,
        }
        with (
            mock.patch.object(jobs, "load", return_value=clean),
            mock.patch.object(jobs, "present", return_value=True),
            mock.patch.object(worker, "run_fast", mock.AsyncMock(return_value=(clean.size, fast_result))),
            mock.patch.object(worker, "_call_mlx_vlm", return_value=None),
        ):
            _, result = await worker.run_auto_ocr("src", ReadOptions(), _fake_request())
        self.assertEqual(result["text"], "FAST_FALLBACK")
        self.assertEqual(result["routed_to"], "pp-ocr")
        self.assertEqual(result["route_reason"], "fallback:vertical_layout")

    def test_auto_ocr_is_unavailable_only_when_ppocr_weights_are_missing(self) -> None:
        with mock.patch.object(jobs, "present", side_effect=lambda name: name == "ppocr"):
            self.assertIsNone(worker.unavailable("auto-ocr", "text"))
        with mock.patch.object(jobs, "present", return_value=False):
            self.assertEqual(worker.unavailable("auto-ocr", "text"),
                             "model files missing for auto-ocr; see scripts/setup.sh")

    async def test_clean_horizontal_stays_on_fast_path(self) -> None:
        clean = _clean_page()
        fast_result: dict[str, Any] = {
            "text": "FAST_OK",
            "lines": [{"bbox": [40, 40, 360, 60], "confidence": 0.97}],
        }
        vlm_mock = mock.Mock()
        with (
            mock.patch.object(jobs, "load", return_value=clean),
            mock.patch.object(jobs, "present", return_value=True),
            mock.patch.object(worker, "run_fast", mock.AsyncMock(return_value=(clean.size, fast_result))),
            mock.patch.object(worker, "_call_mlx_vlm", vlm_mock),
        ):
            _, result = await worker.run_auto_ocr("src", ReadOptions(), _fake_request())
        self.assertEqual(result["text"], "FAST_OK")
        self.assertEqual(result["routed_to"], "pp-ocr")
        self.assertEqual(result["route_reason"], "fast_ok")
        vlm_mock.assert_not_called()

    async def test_a_page_read_with_middling_confidence_stays_on_the_fast_path(self) -> None:
        clean = _clean_page()
        fast_result: dict[str, Any] = {
            "text": "FAST_UNSURE",
            "lines": [{"bbox": [40, top, 360, top + 20], "confidence": confidence, "text": "第一行"}
                      for top, confidence in ((40, 0.62), (80, 0.71), (120, 0.97))],
        }
        vlm_mock = mock.Mock()
        with (
            mock.patch.object(jobs, "load", return_value=clean),
            mock.patch.object(jobs, "present", return_value=True),
            mock.patch.object(worker, "run_fast", mock.AsyncMock(return_value=(clean.size, fast_result))),
            mock.patch.object(worker, "_call_mlx_vlm", vlm_mock),
        ):
            _, result = await worker.run_auto_ocr("src", ReadOptions(), _fake_request())
        self.assertEqual((result["text"], result["routed_to"], result["route_reason"]),
                         ("FAST_UNSURE", "pp-ocr", "fast_ok"))
        vlm_mock.assert_not_called()

    async def test_pre_pass_vlm_failure_does_not_retry_vlm_in_post_pass(self) -> None:
        blurred = _blurred(_clean_page())
        fast_result: dict[str, Any] = {
            "text": "FAST_FALLBACK_BLUR",
            "lines": [{"bbox": [40, 40, 360, 60], "confidence": 0.90}],
        }
        vlm_mock = mock.Mock(return_value=None)
        with (
            mock.patch.object(jobs, "load", return_value=blurred),
            mock.patch.object(jobs, "present", return_value=True),
            mock.patch.object(worker, "run_fast", _fast_pool((blurred.size, fast_result))),
            mock.patch.object(worker, "_call_mlx_vlm", vlm_mock),
        ):
            _, result = await worker.run_auto_ocr("src", ReadOptions(), _fake_request())
        self.assertEqual(vlm_mock.call_count, 1)
        self.assertEqual(result["text"], "FAST_FALLBACK_BLUR")
        self.assertEqual(result["routed_to"], "pp-ocr")
        self.assertEqual(result["route_reason"], "fallback:blurry_fax")

    def test_a_page_with_very_little_on_it_is_still_read(self) -> None:
        arr = np.full((2000, 1400, 3), 255, dtype=np.uint8)
        cv2.putText(arr, "A123456789", (200, 300), cv2.FONT_HERSHEY_SIMPLEX, 1.6, (0, 0, 0), 3)
        engine = mock.Mock()
        engine.read_single.return_value = {"text": "A123456789", "lines": []}
        with (
            mock.patch.object(jobs, "load", return_value=Image.fromarray(arr)),
            mock.patch.object(jobs, "engine", return_value=engine),
            mock.patch.object(jobs, "graded", side_effect=lambda _, result, *__: result),
        ):
            _, result = jobs.pp_ocr("src")
        self.assertEqual(result["text"], "A123456789")

    def test_the_answering_process_can_render_pdf_pages_from_several_threads(self) -> None:
        sheets = [Image.new("RGB", (600, 800), (255, 255, 255)) for _ in range(4)]
        with tempfile.TemporaryDirectory() as folder:
            path = str(pathlib.Path(folder) / "four.pdf")
            sheets[0].save(path, save_all=True, append_images=sheets[1:])
            pages = [render.PageRef(path, "application/pdf", number, 72) for number in (1, 2, 3, 4) * 4]
            try:
                with ThreadPoolExecutor(8) as threads:
                    read = list(threads.map(jobs.load, pages))
            finally:
                render.close_pdf_cache()
        self.assertEqual(len(read), 16)


if __name__ == "__main__":
    unittest.main()
