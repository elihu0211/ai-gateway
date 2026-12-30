"""The compiled image operations (services/ocr/native, C++), called through their C boundary, ocr_native.h.

An operation is a pixel loop. Whether a page needs it, and with what limits, is decided by the callers in Python.
There is no second implementation to fall back on: two of them never gave the same pixels, and a page read worse
without anybody being told. A service without the library, or with one of other sources, does not start.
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
LINES = 8192  # room for this many pieces at first; a photograph full of texture has about 3000
NO_ROOM = 2
REASONS = {1: "a call it does not take", NO_ROOM: "more was found than there is room for", 3: "out of memory"}


class NativeError(RuntimeError):
    """The library is missing or of other sources, or an operation refused a call. Never says anything of a page."""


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
    """What scripts/build-native.sh writes into the library it builds from these sources."""
    files = [*sorted(SOURCES.glob("*.cpp")), *sorted(SOURCES.glob("*.h")), *sorted(SOURCES.glob("*.hpp")),
             SOURCES / "compile_flags.txt"]
    return hashlib.sha256(b"".join(file.read_bytes() for file in files)).hexdigest()


def _described(image: np.ndarray) -> _Image:
    """An 8-bit image as the library takes it. Rows may lie apart, as in a part of a larger image."""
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
        """Runs an operation -> how many items it wrote. The GIL is not held meanwhile."""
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
        """An RGB page with the light on it evened out: `background`, smaller and grey, brought to the tone `target`."""
        out = np.empty(page.shape, np.uint8)
        self._call("illumination", (page, background), _Illumination(target), out)
        return out

    def skew(self, ink: np.ndarray, max_angle: float) -> float:
        """Degrees that turn the rows of ink (non-zero pixels) level, up to max_angle; 0 where that gains nothing."""
        found = (ctypes.c_float * 1)()
        self._call("skew", (ink,), _Skew(max_angle), items=found)
        return float(found[0])

    def upright_lines(self, marks: np.ndarray, *, angle_step: float, max_slant: float, votes: int, min_length: int,
                      max_gap: int) -> np.ndarray:
        """The straight pieces that run down an image of marks (non-zero pixels) -> (n, 4): x0, y0, x1, y1, from top to
        bottom. max_slant: how far across they may run, per pixel down."""
        params, room = _UprightLines(angle_step, max_slant, votes, min_length, max_gap), LINES
        while True:
            found = ((ctypes.c_int32 * 4) * room)()
            try:
                return np.ctypeslib.as_array(found)[:self._call("upright_lines", (marks,), params, items=found)].copy()
            except _NoRoom:
                room *= 8


@cache
def native() -> Native:
    """The operations of this process; loaded and checked once."""
    return Native(LIBRARY, source_id())
