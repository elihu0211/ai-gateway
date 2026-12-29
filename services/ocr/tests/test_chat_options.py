"""banned_chars and char_boxes on /v1/chat/completions: who may ask, and what reaches the worker.

    uv run --project services/ocr python -m unittest discover -s services/ocr/tests
"""
import dataclasses
import json
import pathlib
import sys
import unittest
from typing import Any
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "lib"), str(ROOT / "services" / "ocr" / "src"), str(ROOT / "services" / "ocr")]

from fastapi import HTTPException  # noqa: E402
from fastapi.responses import StreamingResponse  # noqa: E402

import jobs  # noqa: E402
import worker  # noqa: E402
from pipeline.arbiter import REVIEW  # noqa: E402
from recognizers.base import ReadOptions  # noqa: E402

IMAGE = "data:image/png;base64,AAAA"


class Asked:
    """Just enough of a Request: a body, and a caller who stays."""

    headers: dict[str, str] = {}

    def __init__(self, **fields):
        body = {"model": "pp-ocr", "messages": [{"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": IMAGE}}]}], **fields}
        self.body = json.dumps(body).encode()

    async def stream(self):
        yield self.body

    async def is_disconnected(self):
        return False


def request(**fields: Any) -> Any:
    """An Asked, which has what the handler reads of a Request, as one."""
    return Asked(**fields)


class ChatOptions(unittest.IsolatedAsyncioTestCase):
    async def refused(self, **fields):
        with self.assertRaises(HTTPException) as caught:
            await worker.chat_completions(request(**fields))
        return caught.exception.status_code

    async def test_only_the_ctc_readers_take_them(self):
        self.assertEqual(await self.refused(model="apple-vision", banned_chars="a"), 400)
        self.assertEqual(await self.refused(model="sikadeer-ocr", char_boxes=True), 400)
        self.assertEqual(await self.refused(model="hybrid-ocr", task="kv", banned_chars="a"), 400)
        self.assertEqual(await self.refused(model="apple-vision", dewarp=False), 400)

    async def test_the_list_has_a_limit(self):
        self.assertEqual(await self.refused(banned_chars="a" * (worker.MAX_BANNED + 1)), 422)

    async def test_they_reach_the_worker_as_options(self):
        seen = []

        async def run_fast(function, payload, request):
            seen.append((function, payload))
            return (10, 10), {"text": "", "lines": []}

        with mock.patch.object(worker, "run_fast", run_fast), mock.patch.object(worker, "require"):
            await worker.chat_completions(request(banned_chars="\u51c8", char_boxes=True))
            await worker.chat_completions(request())
            await worker.chat_completions(request(dewarp=False))
        self.assertEqual(seen[0], (jobs.pp_ocr, jobs.Read(IMAGE, ReadOptions("\u51c8", True))))
        self.assertEqual(seen[1][1].options, ReadOptions())
        self.assertEqual(seen[2][1].options, ReadOptions(dewarp=False))

    async def test_hybrid_gets_them_too(self):
        seen = []

        async def run_hybrid(url, options, request):
            seen.append(options)
            return (10, 10), {"text": "", "lines": []}

        with mock.patch.object(worker, "run_hybrid", run_hybrid):
            await worker.chat_completions(request(model="hybrid-ocr", banned_chars="x"))
        self.assertEqual(seen, [ReadOptions("x", False)])


class Streaming(unittest.IsolatedAsyncioTestCase):
    async def test_the_answer_comes_as_events(self):
        async def run_fast(function, payload, request):
            return (10, 10), {"text": "覆核完成", "lines": []}

        with mock.patch.object(worker, "run_fast", run_fast), mock.patch.object(worker, "require"):
            reply = await worker.chat_completions(request(stream=True))
        assert isinstance(reply, StreamingResponse)
        events = [str(part) async for part in reply.body_iterator]
        self.assertEqual((reply.media_type, events[-1]), ("text/event-stream", "data: [DONE]\n\n"))
        chunks = [json.loads(event.removeprefix("data: ")) for event in events[:-1]]
        self.assertEqual([chunk["choices"][0]["delta"] for chunk in chunks],
                         [{"role": "assistant", "content": ""}, {"content": "覆核完成"}, {}])
        self.assertEqual([chunk["choices"][0]["finish_reason"] for chunk in chunks], [None, None, "stop"])
        self.assertEqual(len({chunk["id"] for chunk in chunks}), 1)

    async def test_an_error_keeps_its_status(self):
        with self.assertRaises(HTTPException) as caught:
            await worker.chat_completions(request(stream=True, model="apple-vision", task="kv"))
        self.assertEqual(caught.exception.status_code, 400)


class SchemaOutput(unittest.IsolatedAsyncioTestCase):
    """`response_format` of type json_schema: the fields that were read, as one object."""

    WANTED = {"type": "json_schema", "json_schema": {"name": "form", "schema": {
        "type": "object", "properties": {"姓名": {"type": "string"}, "車號": {"type": "string"}}}}}

    async def ask(self, **fields):
        seen = []

        async def run_fast(function, payload, request):
            seen.append(function)
            return (10, 10), {"text": "姓名 王小明", "lines": [], "fields": [
                {"key": "姓名", "value": "王小明", "confidence": 0.9, "bbox": [0, 0, 5, 5], "review": False}]}

        with mock.patch.object(worker, "run_fast", run_fast), mock.patch.object(worker, "require"):
            reply = await worker.chat_completions(request(response_format=self.WANTED, **fields))
        assert isinstance(reply, dict)
        return reply, seen

    async def test_the_content_is_the_object_and_the_warnings_are_listed(self):
        reply, seen = await self.ask()
        self.assertEqual(seen, [jobs.pp_ocr_described])  # no task given: the layout models find the fields
        self.assertEqual(json.loads(reply["choices"][0]["message"]["content"]), {"姓名": "王小明", "車號": None})
        self.assertEqual(reply["warnings"], [{"page": 1, "code": "annotation_missing", "field": "車號"}])

    async def test_what_cannot_find_fields_says_so(self):
        for fields in ({"model": "apple-vision"}, {"model": "auto-ocr"}, {"task": "text"}):
            with self.subTest(fields), self.assertRaises(HTTPException) as caught:
                await self.ask(**fields)
            self.assertEqual(caught.exception.status_code, 400)

    async def test_a_schema_that_cannot_be_filled_is_refused(self):
        with self.assertRaises(HTTPException) as caught:
            await worker.chat_completions(request(response_format={"type": "json_schema"}))
        self.assertIn("response_format", caught.exception.detail)


class ThirdReading(unittest.TestCase):
    def test_the_decoder_follows_the_language_setting(self):
        for traditional_only, reading in ((True, {"text": "", "rejected": "simplified"}),
                                          (False, {"text": "\u5df2\u6e05\u8fd0"})):
            line = {"text": "\u5df2\u6e05\u904b", "marked": "", "status": REVIEW,
                    "readings": {"pp_ocrv6": {"text": "\u5df2\u6e05\u904b"}, "sikadeer_flash": {"text": "\u5df1\u6e05\u904b"}}}
            config = dataclasses.replace(worker.config, recognizer=dataclasses.replace(
                worker.config.recognizer, traditional_only=traditional_only))
            with mock.patch.object(worker, "config", config):
                result = worker.settled({"lines": [line]}, [("\u5df2\u6e05\u8fd0", None)], "used")
            self.assertEqual(result["lines"][0]["readings"]["sikadeer_decoder"], reading)
            self.assertEqual((result["lines"][0]["text"], result["review"]), ("\u5df2\u6e05\u904b", 1))


class Payloads(unittest.TestCase):
    def test_a_bare_source_reads_with_the_defaults(self):
        from documents.render import PageRef
        page = PageRef("/tmp/x.pdf", "application/pdf", 1, 200)  # a NamedTuple: it must not be taken for a Read
        self.assertEqual(jobs.unpack(page), (page, ReadOptions()))
        self.assertEqual(jobs.unpack(jobs.Read(page, ReadOptions("a"))), (page, ReadOptions("a")))


if __name__ == "__main__":
    unittest.main()
