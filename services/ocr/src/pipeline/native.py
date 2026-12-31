"""編譯的影像操作（services/ocr/native，C++），經由其 C 邊界 ocr_native.h 呼叫。

操作是一個像素迴圈。某頁是否需要它、限制為何，由 Python 的呼叫端決定。沒有可退回的第二套實作：兩套從未給出相同像素，而頁
面讀得較差卻沒有人被告知。沒有此函式庫，或原始碼不符者，服務不啟動。
"""
from __future__ import annotations

import ctypes
import hashlib
from collections.abc import Sequence
from functools import cache
from pathlib import Path
from typing import Any

import numpy as np

SERVICE = Path(__file__).resolve().parents[2]
LIBRARY, SOURCES = SERVICE.parents[1] / "var" / "ocr-native.dylib", SERVICE / "native"
ABI = 1
LINES = 8192  # 初始可容納的片段數；滿是紋理的照片約有 3000 個
NO_ROOM = 2
REASONS = {1: "a call it does not take", NO_ROOM: "more was found than there is room for", 3: "out of memory"}


class NativeError(RuntimeError):
    """函式庫缺少或原始碼不符，或某操作拒絕呼叫。絕不透露任何頁面內容。"""


class _NoRoom(NativeError):
    pass


class _Image(ctypes.Structure):
    _fields_ = [("data", ctypes.c_void_p), ("stride", ctypes.c_uint64), ("width", ctypes.c_int32),
                ("height", ctypes.c_int32), ("channels", ctypes.c_int32), ("reserved", ctypes.c_uint32)]


class _Call(ctypes.Structure):
    _fields_ = [("inputs", ctypes.POINTER(_Image)), ("out", ctypes.POINTER(_Image)), ("params", ctypes.c_void_p),
                ("items", ctypes.c_void_p), ("capacity", ctypes.c_uint64), ("count", ctypes.c_uint64)]


class _Op(ctypes.Structure):
    _fields_ = [("name", ctypes.c_char_p), ("version", ctypes.c_uint32), ("inputs", ctypes.c_uint32),
                ("in_channels", ctypes.c_int32 * 2), ("out_channels", ctypes.c_int32), ("params_size", ctypes.c_uint32),
                ("item_size", ctypes.c_uint32), ("reserved", ctypes.c_uint32), ("run", ctypes.c_void_p)]


class _Library(ctypes.Structure):
    _fields_ = [("abi", ctypes.c_uint32), ("op_count", ctypes.c_uint32), ("build_id", ctypes.c_char_p),
                ("ops", ctypes.POINTER(ctypes.POINTER(_Op)))]


class _Illumination(ctypes.Structure):
    _fields_ = [("target", ctypes.c_float)]


class _Skew(ctypes.Structure):
    _fields_ = [("max_angle", ctypes.c_float)]


class _UprightLines(ctypes.Structure):
    _fields_ = [("angle_step", ctypes.c_float), ("max_slant", ctypes.c_float), ("votes", ctypes.c_int32),
                ("min_length", ctypes.c_int32), ("max_gap", ctypes.c_int32)]


def source_id() -> str:
    """scripts/build-native.sh 寫入它用這些原始碼建置的函式庫中的值。"""
    files = [*sorted(SOURCES.glob("*.cpp")), *sorted(SOURCES.glob("*.h")), *sorted(SOURCES.glob("*.hpp")),
             SOURCES / "compile_flags.txt"]
    return hashlib.sha256(b"".join(file.read_bytes() for file in files)).hexdigest()


def _described(image: np.ndarray) -> _Image:
    """函式庫接收的 8 位元影像。列可分開排列，如較大影像的一部分。"""
    if image.dtype != np.uint8 or image.ndim not in (2, 3) or not image.size:
        raise NativeError(f"not an image of 8 bits: {image.dtype}, {image.shape}")
    channels = image.shape[2] if image.ndim == 3 else 1
    if image.strides[1:] != ((channels, 1) if image.ndim == 3 else (1,)) or image.strides[0] < 0:
        raise NativeError("the pixels of a row do not lie side by side")
    return _Image(image.ctypes.data, image.strides[0], image.shape[1], image.shape[0], channels, 0)


class Native:
    def __init__(self, path: Path, build_id: str) -> None:
        try:
            library = ctypes.CDLL(str(path))
            library.ocr_native_library.argtypes = [ctypes.c_uint32]
            library.ocr_native_library.restype = ctypes.POINTER(_Library)
            library.ocr_native_run.argtypes = [ctypes.POINTER(_Op), ctypes.POINTER(_Call)]
            library.ocr_native_run.restype = ctypes.c_int32
            table = library.ocr_native_library(ABI)
        except (OSError, AttributeError) as error:
            raise NativeError(f"{path.name} cannot be loaded; run scripts/build-native.sh") from error
        if not table or table.contents.build_id.decode() != build_id:
            raise NativeError(f"{path.name} was built from other sources; run scripts/build-native.sh")
        self.build_id = build_id
        self._run = library.ocr_native_run
        self._ops = {op.contents.name.decode(): op for op in table.contents.ops[:table.contents.op_count]}

    @property
    def versions(self) -> dict[str, int]:
        return {name: op.contents.version for name, op in self._ops.items()}

    def _call(self, name: str, images: Sequence[np.ndarray], params: ctypes.Structure, out: np.ndarray | None = None,
              items: Any = None) -> int:
        """執行一個操作 -> 寫出的項目數。期間不持有 GIL。"""
        op = self._ops[name]
        if len(images) != op.contents.inputs or ctypes.sizeof(params) != op.contents.params_size or (
                items is not None and ctypes.sizeof(items) != op.contents.item_size * len(items)):
            raise NativeError(f"{name}: a call it does not take")
        inputs = (_Image * len(images))(*map(_described, images))
        written = ctypes.pointer(_described(out)) if out is not None else None
        call = _Call(inputs, written, ctypes.cast(ctypes.pointer(params), ctypes.c_void_p),
                     ctypes.cast(items, ctypes.c_void_p) if items is not None else None, len(items) if items is not None else 0, 0)
        status = self._run(op, ctypes.byref(call))
        if status:
            raise (_NoRoom if status == NO_ROOM else NativeError)(f"{name}: {REASONS.get(status, 'failed')}")
        return call.count

    def illumination(self, page: np.ndarray, background: np.ndarray, target: float) -> np.ndarray:
        """光線均勻化的 RGB 頁面：較小的灰階 `background`，調到色調 `target`。"""
        out = np.empty(page.shape, np.uint8)
        self._call("illumination", (page, background), _Illumination(target), out)
        return out

    def skew(self, ink: np.ndarray, max_angle: float) -> float:
        """使墨跡列（非零像素）水平的角度，最多 max_angle；沒有改善時為 0。"""
        found = (ctypes.c_float * 1)()
        self._call("skew", (ink,), _Skew(max_angle), items=found)
        return float(found[0])

    def upright_lines(self, marks: np.ndarray, *, angle_step: float, max_slant: float, votes: int, min_length: int,
                      max_gap: int) -> np.ndarray:
        """影像記號（非零像素）中向下的直線段 -> (n, 4)：x0, y0, x1, y1，由上至下。max_slant：每下行一像素可橫移多少。"""
        params, room = _UprightLines(angle_step, max_slant, votes, min_length, max_gap), LINES
        while True:
            found = ((ctypes.c_int32 * 4) * room)()
            try:
                return np.ctypeslib.as_array(found)[:self._call("upright_lines", (marks,), params, items=found)].copy()
            except _NoRoom:
                room *= 8


@cache
def native() -> Native:
    """本行程的操作；載入並檢查一次。"""
    return Native(LIBRARY, source_id())
