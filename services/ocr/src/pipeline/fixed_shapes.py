"""Apple silicon GPU 上固定形狀的 ONNX Runtime session。

ONNX Runtime 的 CoreML provider 只有在知道所有形狀時才把模型交給 GPU。有自由維度時，Resize、Softmax、Slice 等節點會留在
CPU，且 Core ML 對每個新形狀重新最佳化，每次耗時 100 到 450 ms。因此把自由維度固定，為短清單中的每個形狀建立一個 session；
呼叫端把輸入補白到能容納它的最小形狀（`fit`），再從輸出裁掉補白。

Neural Engine 在此什麼都不接：ONNX Runtime 保留模型的 FP32，而 Core ML 不在那裡執行 FP32 程式。用 `CPUAndGPU` 明確指出，
而非交給 `ALL`。

放不進任何形狀、建置失敗與執行失敗的，都交給呼叫端建立的 CPU session。
"""
from __future__ import annotations

import fcntl
import hashlib
import math
import shutil
import time
from collections.abc import Iterable, Sequence
from pathlib import Path

import numpy as np
import onnxruntime

from config import ROOT, Coreml

PROVIDER = "CoreMLExecutionProvider"
Shape = tuple[int, ...]


def volume(shape: Sequence[int]) -> int:
    return math.prod(shape)


def smallest(shapes: Iterable[Shape], declared: Sequence[object], shape: Sequence[int],
             waste: float | None = None) -> Shape | None:
    """`shapes` 中能容納 `shape` 的最小者；沒有，或其大小超過 `waste` 倍時為 None。`declared` 的固定維度必須相等，自由維度
    只需至少一樣大。大小相同的兩者取邊長比例像輸入的：直向頁面歸到直向形狀，每個行程皆然。"""
    holds = [s for s in shapes if all(b >= a if isinstance(d, str) else b == a for a, b, d in zip(shape, s, declared))]
    if not holds:
        return None
    best = min(holds, key=lambda s: (volume(s), max(b / a for a, b in zip(shape, s))))
    return best if waste is None or volume(best) <= waste * volume(shape) else None


def best_frames(probabilities: np.ndarray, banned: Sequence[int]) -> tuple[np.ndarray, np.ndarray]:
    """每個 frame 的勝出類別及其機率。probabilities (..., frames, classes) 會被寫入：被禁類別歸零，使其永不勝出。"""
    probabilities[..., banned] = 0
    best = probabilities.argmax(-1)
    return best, np.take_along_axis(probabilities, best[..., None], -1)[..., 0]


class FixedShapes:
    """單一輸入模型的每個形狀各一個 CoreML session，其他一切用 CPU session。"""

    def __init__(self, model: Path, cpu: onnxruntime.InferenceSession, shapes: Sequence[Shape], cache: Path):
        self.cpu = cpu
        self.name = cpu.get_inputs()[0].name
        # ONNX Runtime 形狀中自由維度是名稱（或 None），固定維度是數字
        self.declared = tuple(cpu.get_inputs()[0].shape)
        self.sessions: dict[Shape, onnxruntime.InferenceSession] = {}
        stat = model.stat()
        # ONNX Runtime 不會察覺模型改變，因此資料夾名稱帶有識別此模型的資訊
        key = hashlib.sha1(f"{model.resolve()}|{stat.st_size}|{stat.st_mtime_ns}|{onnxruntime.__version__}".encode()).hexdigest()[:16]
        cache.mkdir(parents=True, exist_ok=True)
        started = time.monotonic()
        with open(cache / ".build.lock", "w") as lock:
            for shape in sorted(set(shapes), key=volume):
                if len(shape) != len(self.declared):
                    print(f"CoreML: {shape} does not fit the input of {model.name}, left out", flush=True)
                    continue
                folder = cache / f"{key}-{'x'.join(map(str, shape))}"
                fcntl.flock(lock, fcntl.LOCK_EX)  # 一個行程編譯；其他行程取得結果
                try:
                    session = self._build(model, shape, folder)
                except Exception as error:  # 此形狀改由 CPU 讀取
                    print(f"CoreML: {model.parent.name} {shape} stays on the CPU: {error}", flush=True)
                else:
                    self.sessions[shape] = session
                finally:
                    fcntl.flock(lock, fcntl.LOCK_UN)
        print(f"CoreML: {model.parent.name} on the GPU for {len(self.sessions)} of {len(set(shapes))} shapes "
              f"({time.monotonic() - started:.0f} s)", flush=True)

    def _build(self, model: Path, shape: Shape, folder: Path) -> onnxruntime.InferenceSession:
        done = folder / ".complete"
        if folder.exists() and not done.exists():
            shutil.rmtree(folder)  # 中斷的建置會留下 ONNX Runtime 視為完成的資料夾
        options = onnxruntime.SessionOptions()
        for size, declared in zip(shape, self.declared):
            if isinstance(declared, str):
                options.add_free_dimension_override_by_name(declared, size)
            elif declared is None:
                raise ValueError("the input has a free dimension without a name")
            elif declared != size:
                raise ValueError(f"the input has {declared} where the shape has {size}")
        provider = (PROVIDER, {"ModelFormat": "MLProgram", "MLComputeUnits": "CPUAndGPU",
                               "ModelCacheDirectory": str(folder)})
        session = onnxruntime.InferenceSession(str(model), options, providers=[provider, "CPUExecutionProvider"])
        session.run(None, {self.name: np.zeros(shape, np.float32)})  # Core ML 在第一次執行時完成其工作
        done.touch()
        return session

    def fit(self, shape: Sequence[int], waste: float | None = None) -> Shape | None:
        """能容納 `shape` 的最小已建形狀，見 `smallest`。"""
        # 複製一份：另一執行緒中失敗的執行會移除其 session
        return smallest(list(self.sessions), self.declared, shape, waste)

    def read(self, lines: np.ndarray, banned: Sequence[int]) -> tuple[np.ndarray, np.ndarray] | None:
        """讀取器 A 的 (lines, 3, height, canvas) 批次：畫布每個 frame 的勝出類別與機率；沒有夠寬的形狀時為 None。"""
        return self.read_together([(lines, banned)])[0] if self.fit((1, *lines.shape[1:])) else None

    def read_together(self, requests: Sequence[tuple[np.ndarray, Sequence[int]]]) -> list[tuple[np.ndarray, np.ndarray]]:
        """對畫布取相同形狀的多個請求執行 `read`，以其行數能填滿的最少次數完成。形狀容納的行數可能少於某請求的行數，此時分
        多次執行。"""
        bucket = self.fit((1, *requests[0][0].shape[1:]))
        if bucket is None:
            raise ValueError(f"no shape holds a canvas {requests[0][0].shape[3]} wide")
        batch, width = bucket[0], bucket[3]
        rows = [(owner, row) for owner, (lines, _) in enumerate(requests) for row in range(len(lines))]
        results: list[tuple[list[np.ndarray], list[np.ndarray]]] = [([], []) for _ in requests]
        for start in range(0, len(rows), batch):
            part = rows[start:start + batch]
            padded = np.zeros(bucket, np.float32)
            for slot, (owner, row) in enumerate(part):
                line = requests[owner][0][row]
                padded[slot, :, :, :line.shape[2]] = line
            out = self.run(padded)
            for slot, (owner, row) in enumerate(part):
                lines, banned = requests[owner]
                # 裁掉補白的 frames：保留與此請求畫布相符的數量
                best, score = best_frames(out[slot, :math.ceil(out.shape[1] * lines.shape[3] / width)], banned)
                results[owner][0].append(best)
                results[owner][1].append(score)
        return [(np.stack(best), np.stack(score)) for best, score in results]

    def run(self, tensor: np.ndarray) -> np.ndarray:
        """第一個輸出。屬於某形狀的張量送到其 GPU session，其他送到 CPU。"""
        shape = tuple(tensor.shape)
        session = self.sessions.get(shape)
        if session is not None:
            try:
                return np.asarray(session.run(None, {self.name: tensor})[0])
            except Exception as error:  # 此形狀不再嘗試
                del self.sessions[shape]
                print(f"CoreML: {shape} failed and moves to the CPU: {error}", flush=True)
        return np.asarray(self.cpu.run(None, {self.name: tensor})[0])


def on_gpu(model: Path, cpu: onnxruntime.InferenceSession, shapes: Sequence[Shape], options: Coreml) -> FixedShapes | None:
    """各形狀在 GPU 上的 session，或全部由 CPU 處理時為 None：功能關閉、此版 ONNX Runtime 沒有該 provider，或沒有任何形狀建
    置成功。"""
    if not options.enabled or not shapes:
        return None
    if PROVIDER not in onnxruntime.get_available_providers():
        print("CoreML: this ONNX Runtime has no CoreML provider, the CPU does the work", flush=True)
        return None
    gpu = FixedShapes(model, cpu, shapes, ROOT / options.cache_dir)
    return gpu if gpu.sessions else None
