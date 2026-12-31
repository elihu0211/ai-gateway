"""PDF 在獨立的程序中解析。

PDFium 讀的是呼叫端製作的檔案，而 pypdfium2 自己就說不要在沙箱外把不受信任的檔案交給它。
所以拿到 PDF 的 worker 會為它啟動一個程序（pdfchild.py）。該程序在看到檔案之前先把自己關進沙箱：
不能讀其他檔案、不能寫入、不能連線、不能啟動任何東西，也不能查看其他程序。
它拿不到服務的任何環境變數，耗時太久或占用太多記憶體就會被結束，從它傳回的東西只當數字與像素讀取，
絕不當 Python 物件。
"""
from __future__ import annotations

import importlib.util
import json
import logging
import math
import os
import select
import subprocess
import sys
import time
from pathlib import Path
from types import TracebackType
from typing import Any, NoReturn, cast

from PIL import Image

from aigw.memory import MB, footprint
from aigw.queueing import WorkerFailed
from aigw.settings import Pdf, load

log = logging.getLogger("aigw.pdf")

_DEFAULT_CHILD = str(Path(__file__).with_name("pdfchild.py"))
CHILD = _DEFAULT_CHILD
NATIVE_CHILD = Path(__file__).with_name("pdfchild-native")
WATCH_EVERY = 0.05  # 兩次查看解析器記憶體之間的秒數；解壓縮炸彈在這段時間內會長大數 MB


class Unreadable(Exception):
    """PDFium 打不開該檔案，或讀不了該頁。再問一次也沒用。"""


class Stopped(WorkerFailed):
    """解析器耗時太久、占用太多記憶體，或已終止。發問的 worker 沒有問題。"""


def _pdfium_lib() -> str | None:
    """不匯入 pypdfium2，找出隨附的 libpdfium.dylib。"""
    spec = importlib.util.find_spec("pypdfium2_raw")
    if spec is None or spec.origin is None:
        return None
    candidate = Path(spec.origin).parent / "libpdfium.dylib"
    return str(candidate) if candidate.is_file() else None


class Document:
    """開啟中的 PDF。`source` 是它的位元組，或檔案路徑：此時解析器只能讀那一個檔案。

    不論解析器宣稱什麼，都不會向它取遠大於 `max_pixels` 的影像。
    """

    def __init__(self, source: bytes | str, limits: Pdf | None = None, max_pixels: int = 50_000_000) -> None:
        self.limits = limits or load(Pdf)
        self.largest = 2 * max_pixels + 1_000_000  # 頁面會進位成整數像素，窄頁進位的幅度很大
        self.received = bytearray()
        file = [source] if isinstance(source, str) else []
        env = {"HOME": os.environ.get("HOME", "/")}
        if CHILD == _DEFAULT_CHILD and NATIVE_CHILD.is_file() and os.access(NATIVE_CHILD, os.X_OK):
            cmd = [str(NATIVE_CHILD), str(os.getpid()), *file]
            if lib := _pdfium_lib():
                env["PDFIUM_LIB"] = lib
        else:
            cmd = [sys.executable, "-I", "-B", CHILD, str(os.getpid()), *file]
        self.process = subprocess.Popen(cmd,
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                        bufsize=0, env=env)
        try:
            deadline = self._deadline()
            if isinstance(source, bytes):
                self._send(b"%d\n" % len(source))
                self._send(source)
            self.count = self._whole(self._answer(deadline), "count")
        except BaseException:
            self.close()
            raise

    def size(self, number: int) -> tuple[float, float]:
        """頁面的寬與高，單位為點（每英寸 72 點）。第一頁是 0。"""
        deadline = self._ask({"page": number})
        answer = self._answer(deadline)
        width, height = answer.get("width"), answer.get("height")
        if not isinstance(width, int | float) or not isinstance(height, int | float):
            self._stop("sent nonsense")
        if not (0 <= width < 1e39 and 0 <= height < 1e39) or not math.isfinite(width + height):
            self._stop("sent nonsense")
        return float(width), float(height)

    def render(self, number: int, scale: float) -> Image.Image:
        deadline = self._ask({"page": number, "scale": scale})
        answer = self._answer(deadline)
        width, height = self._whole(answer, "width"), self._whole(answer, "height")
        if not 0 < width * height <= self.largest:
            self._stop("sent a picture of another size than was asked for")
        while len(self.received) < width * height * 3:
            self._more(deadline)
        pixels, self.received = self.received, bytearray()
        if len(pixels) != width * height * 3:
            self._stop("sent nonsense")
        return Image.frombytes("RGB", (width, height), pixels)

    def close(self) -> None:
        self.process.kill()  # 它沒有任何需要儲存的東西
        self.process.wait()
        for pipe in (self.process.stdin, self.process.stdout):
            if pipe:
                pipe.close()

    def __enter__(self) -> Document:
        return self

    def __exit__(self, kind: type[BaseException] | None, error: BaseException | None,
                 traceback: TracebackType | None) -> None:
        self.close()

    def _deadline(self) -> float:
        return time.monotonic() + self.limits.pdf_timeout

    def _ask(self, question: dict[str, Any]) -> float:
        deadline = self._deadline()
        self._send(json.dumps(question).encode() + b"\n")
        return deadline

    def _send(self, data: bytes) -> None:
        assert self.process.stdin
        rest = memoryview(data)
        try:
            while rest:
                rest = rest[os.write(self.process.stdin.fileno(), rest):]
        except BrokenPipeError:
            return  # 它已經不在：它最後說的話，或它不再說話，會說明原因

    def _more(self, deadline: float) -> None:
        """接收解析器送出的資料，等待時間以解析器仍在限制內為限。"""
        assert self.process.stdout
        memory = self.limits.pdf_max_memory_mb
        while True:
            left = max(0.0, deadline - time.monotonic())
            ready = select.select([self.process.stdout], [], [], min(WATCH_EVERY, left))[0]
            if memory and footprint(self.process.pid) > memory * MB:
                self._stop(f"took more than {memory} MB of memory")
            if ready:
                break
            if not left:
                self._stop(f"took more than {self.limits.pdf_timeout} seconds")
        sent = os.read(self.process.stdout.fileno(), MB)
        if not sent:
            self._stop("exited")
        self.received += sent

    def _answer(self, deadline: float) -> dict[str, Any]:
        while (end := self.received.find(b"\n")) < 0:
            if len(self.received) > 1000:
                self._stop("sent nonsense")
            self._more(deadline)
        line = bytes(self.received[:end])
        del self.received[:end + 1]
        try:
            answer = json.loads(line)
        except ValueError:
            self._stop("sent nonsense")
        if not isinstance(answer, dict):
            self._stop("sent nonsense")
        answer = cast("dict[str, Any]", answer)
        if "broken" in answer:
            log.error("the PDF parser could not close its sandbox: %.200s", answer["broken"])
            self._stop("could not close its sandbox")
        if "refused" in answer:
            raise Unreadable(f"PDFium refused it ({answer['refused']!s:.40})")
        return answer

    def _whole(self, answer: dict[str, Any], name: str) -> int:
        value = answer.get(name)
        if type(value) is not int or value < 0:
            self._stop("sent nonsense")
        return value

    def _stop(self, what: str) -> NoReturn:
        self.close()
        log.error("the PDF parser %s; it was ended", what)
        raise Stopped(f"the PDF parser {what}")
