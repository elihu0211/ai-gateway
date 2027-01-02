"""讀取器 B：SikaDeer-Flash-OCR，只用視覺 encoder 與 CTC head，在 CPU 上。

沒有語言模型：不逐 token 生成，因此讀取器寫不出紙上沒有的詞。兩個後端給出相同的逐行結果：

- onnx：onnx/flash.int8.onnx 加 ONNX Runtime（CPUExecutionProvider），每次呼叫一行，多行並行。不需 PyTorch。
- torch：model.safetensors 加 CPU 上的 PyTorch，行以補白批次處理。用於微調權重（trainer_ctc.py）。只讀 encoder.* 與
ctc.* 張量。
"""
from __future__ import annotations

import json
import math
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import onnxruntime

from config import Coreml
from pipeline.detector import cpu_session, infer, split_wide
from pipeline.inference import RemoteFlash, flash_on_gpu
from pipeline.versions import version_of
from recognizers.base import LineRead, banned_indices, frames_to_text, simplified_indices

BACKENDS = ("onnx", "torch")
MAX_SIDE, MIN_SIDE = 1280, 48  # 模型訓練用的縮放規則
# Attention 記憶體隨片段像素數平方成長：512 x 512 時 0.3 GB，768 x 768 時 1.3 GB，1280 x 1280 時 10 GB（實測）。文字行
# 都低於前兩者；超過的多是圍住圖片一部分的框。
MAX_AREA = 768 * 768  # 更大的片段縮到此值
LARGE_AREA = 512 * 512  # 超過此值的片段逐一讀取


def read_json(folder: Path, name: str) -> Any:
    if not (folder / name).is_file():
        raise FileNotFoundError(f"{name} not found in {folder}")
    return json.loads((folder / name).read_text(encoding="utf-8"))


def fit(image: np.ndarray, area: float = math.inf) -> np.ndarray:
    """限制長邊與面積，放大極小裁切圖。"""
    height, width = image.shape[:2]
    factor = 1.0
    if max(height, width) > MAX_SIDE:
        factor = MAX_SIDE / max(height, width)
    elif min(height, width) < MIN_SIDE:
        factor = min(MIN_SIDE / min(height, width), MAX_SIDE / max(height, width))
    factor = min(factor, math.sqrt(area / (height * width)))
    if factor == 1.0:
        return image
    size = (max(8, round(width * factor)), max(8, round(height * factor)))
    return cv2.resize(image, size, interpolation=cv2.INTER_AREA if factor < 1 else cv2.INTER_CUBIC)


def to_tensor(pieces: Sequence[np.ndarray]) -> tuple[np.ndarray, np.ndarray]:
    """RGB 裁切圖 -> [-1, 1] 的 (B, 3, H, W)，以白色補到 32 的倍數，及其 (h, w)。"""
    sizes = np.array([p.shape[:2] for p in pieces], np.int64)
    height, width = (int(math.ceil(side / 32) * 32) for side in sizes.max(0))
    tensor = np.ones((len(pieces), 3, height, width), np.float32)
    for row, piece in enumerate(pieces):
        tensor[row, :, :piece.shape[0], :piece.shape[1]] = piece.transpose(2, 0, 1).astype(np.float32) / 127.5 - 1
    return tensor, sizes


class SikaDeerFlashReader:
    name = "sikadeer_flash"

    def __init__(self, folder: Path, threads: int, backend: str = "onnx", height: int = 0,
                 max_ratio: float = 25.0, batch: int = 16, traditional_only: bool = False,
                 coreml: Coreml | None = None, full_folder: Path | None = None):
        if backend not in BACKENDS:
            raise ValueError(f"b_backend must be one of {', '.join(BACKENDS)}")
        self.table = [""] + list(read_json(folder, "charset.json"))
        self.backend, self.height, self.max_ratio, self.batch = backend, height, max_ratio, batch
        self.banned = simplified_indices(self.table) if traditional_only else []
        self.requested: dict[str, list[int]] = {}  # 呼叫端禁用字元的類別，以其送來的字串為鍵
        self.version = version_of(folder / ("onnx/flash.int8.onnx" if backend == "onnx" else "model.safetensors"))
        self.gpu = None
        self._onnx_path = folder / "onnx" / "flash.int8.onnx"
        self._session: onnxruntime.InferenceSession | None = None
        if backend == "onnx":
            # 每次呼叫一個執行緒、多呼叫並行，比拆分一個小行更能擴展；GPU 可用時延遲建立 CPU ONNX session
            self.lanes = ThreadPoolExecutor(threads, thread_name_prefix="reader-b")
            if coreml is not None and coreml.enabled:
                self.gpu = flash_on_gpu(folder, full_folder, len(self.table), coreml)
            if not isinstance(self.gpu, RemoteFlash):
                self._session = cpu_session(self._onnx_path, 1)
        else:
            import torch

            torch.set_num_threads(threads)
            self.model = load_torch(folder, len(self.table))

    @property
    def session(self) -> onnxruntime.InferenceSession:
        if self._session is None:
            self._session = cpu_session(self._onnx_path, 1)
        return self._session

    def prepare(self, piece: np.ndarray, vertical: bool) -> np.ndarray:
        """可選擇把短邊調到 `height`，再套用模型自身尺寸上限與 MAX_AREA。"""
        if self.height:
            factor = self.height / (piece.shape[1] if vertical else piece.shape[0])
            size = (max(8, round(piece.shape[1] * factor)), max(8, round(piece.shape[0] * factor)))
            piece = cv2.resize(piece, size, interpolation=cv2.INTER_AREA if factor < 1 else cv2.INTER_CUBIC)
        return fit(piece, MAX_AREA)

    def pieces(self, lines: Sequence[np.ndarray], vertical: Sequence[bool]) -> list[tuple[int, np.ndarray, bool]]:
        out = []
        for owner, (line, upright) in enumerate(zip(lines, vertical)):
            if upright:  # 沿高度切：轉置、切、轉置回來
                cuts = [p.transpose(1, 0, 2) for p in split_wide(line.transpose(1, 0, 2), self.max_ratio)]
            else:
                cuts = split_wide(line, self.max_ratio)
            out.extend((owner, self.prepare(np.ascontiguousarray(cut), upright), upright) for cut in cuts)
        return out

    def classes(self, banned: str) -> list[int]:
        """永不勝出的類別：簡體字形（設定時）與此請求的字元。"""
        if not banned:
            return self.banned
        if banned not in self.requested:
            if len(self.requested) >= 16:
                self.requested.clear()
            self.requested[banned] = sorted({*self.banned, *banned_indices(self.table, banned)})
        return self.requested[banned]

    def read(self, lines: Sequence[np.ndarray], vertical: Sequence[bool], banned: str = "") -> list[LineRead]:
        """RGB 行影像（直欄保持直立，以 `vertical` 標示） -> 各一個讀法。banned：本次呼叫不得寫出的字元。"""
        pieces = self.pieces(lines, vertical)
        never = self.classes(banned)
        if self.backend == "onnx":
            read = self._read_gpu(pieces, never) if self.gpu is not None else None
            if read is None:
                read = self._read_onnx([(p, v, never) for _, p, v in pieces])
        else:
            read = self._run_torch(pieces, never)
        out = [LineRead() for _ in lines]
        for (owner, _, _), piece in zip(pieces, read):
            out[owner] = out[owner] + piece
        return out

    def _decode(self, log_probs: np.ndarray, never: list[int]) -> LineRead:
        if never:  # 這些類別永不勝出；勝者的機率維持模型給的值
            log_probs = log_probs.copy()
            log_probs[:, never] = -np.inf
        best = log_probs.argmax(1)
        return frames_to_text(best.tolist(), np.exp(log_probs[np.arange(len(best)), best]).tolist(), self.table)

    def _read_onnx(self, jobs: list[tuple[np.ndarray, bool, list[int]]]) -> list[LineRead]:
        """先多個一起，再大者單獨在本執行緒處理：執行緒會保留所需最大緩衝區。"""
        large = {k for k, (piece, _, _) in enumerate(jobs) if piece.shape[0] * piece.shape[1] > LARGE_AREA}
        small = [k for k in range(len(jobs)) if k not in large]
        read = dict(zip(small, self.lanes.map(self._run_onnx, [jobs[k] for k in small])))
        for k in sorted(large):
            read[k] = self._run_onnx(jobs[k])
        return [read[k] for k in range(len(jobs))]

    def _run_onnx(self, job: tuple[np.ndarray, bool, list[int]]) -> LineRead:
        piece, upright, never = job
        tensor, sizes = to_tensor([piece])
        horizontal, column = infer(self.session, {"image": tensor, "size": sizes[0]})[:2]
        frames = 2 * math.ceil(piece.shape[0 if upright else 1] / 16)  # 長軸每 16 px 兩個 frame
        return self._decode((column if upright else horizontal)[0, :frames], never)

    def _read_gpu(self, pieces: list[tuple[int, np.ndarray, bool]], never: list[int]) -> list[LineRead] | None:
        """在 Apple GPU（MPS BF16）上把尺寸相近的片段成批。大片段單獨跑；退回時回傳 None。"""
        if not pieces:
            return []
        assert self.gpu is not None
        large = [k for k, (_, piece, _) in enumerate(pieces) if piece.shape[0] * piece.shape[1] > LARGE_AREA]
        small = sorted(
            (k for k in range(len(pieces)) if pieces[k][1].shape[0] * pieces[k][1].shape[1] <= LARGE_AREA),
            key=lambda k: (pieces[k][1].shape[0] // 32, pieces[k][1].shape[1]),
        )
        batches: list[list[int]] = []
        start = 0
        while start < len(small):
            part: list[int] = []
            height, width = 0, 0
            for k in small[start:start + self.batch]:
                h, w = (math.ceil(side / 32) * 32 for side in pieces[k][1].shape[:2])
                if part and (len(part) + 1) * max(height, h) * max(width, w) > 16 * 64 * 1280:
                    break
                part.append(k)
                height, width = max(height, h), max(width, w)
            start += len(part)
            batches.append(part)
        batches.extend([k] for k in large)
        never_arr = np.asarray(never, np.int32)
        read: list[LineRead] = [LineRead()] * len(pieces)
        for part in batches:
            tensor, sizes = to_tensor([pieces[k][1] for k in part])
            vert = np.array([pieces[k][2] for k in part], np.bool_)
            answer = self.gpu.read(tensor, sizes, vert, never_arr)
            if answer is None:
                return None
            best, score, lengths = answer
            for row, k in enumerate(part):
                length = int(lengths[row])
                read[k] = frames_to_text(best[row, :length].tolist(), score[row, :length].tolist(), self.table)
        return read

    def _run_torch(self, pieces: list[tuple[int, np.ndarray, bool]], never: list[int]) -> list[LineRead]:
        import torch

        # 尺寸相近者放一起，使單一高或長片段不把其他全部補白
        order = sorted(range(len(pieces)), key=lambda k: (pieces[k][1].shape[0] // 32, pieces[k][1].shape[1]))
        read: list[LineRead] = [LineRead()] * len(pieces)
        start = 0
        while start < len(order):
            part, height, width = [], 0, 0
            for k in order[start:start + self.batch]:
                h, w = (math.ceil(side / 32) * 32 for side in pieces[k][1].shape[:2])
                if part and (len(part) + 1) * max(height, h) * max(width, w) > 16 * 64 * 1280:
                    break
                part.append(k)
                height, width = max(height, h), max(width, w)
            start += len(part)
            tensor, sizes = to_tensor([pieces[k][1] for k in part])
            with torch.inference_mode():
                log_probs, lengths = self.model(torch.from_numpy(tensor), torch.from_numpy(sizes),
                                                torch.tensor([pieces[k][2] for k in part]))
            for row, k in enumerate(part):
                read[k] = self._decode(log_probs[:int(lengths[row]), row].numpy(), never)
        return read


def load_torch(folder: Path, vocabulary: int, fallback: Path | None = None):
    """CPU 上 FP32 的 PyTorch 模型，只填入 encoder.* 與 ctc.*。有 folder/model.safetensors 時使用，否則
    fallback/model.safetensors（如完整版 SikaDeer-OCR）。"""
    from safetensors import safe_open
    from sikadeer_flash.encoder import EncoderConfig
    from sikadeer_flash.model import FlashOCR

    weights_path = folder / "model.safetensors"
    if not weights_path.is_file():
        if fallback is not None and (fallback / "model.safetensors").is_file():
            weights_path = fallback / "model.safetensors"
        else:
            raise FileNotFoundError(f"model.safetensors not found in {folder}" + (f" or {fallback}" if fallback else ""))
    model = FlashOCR(vocabulary, EncoderConfig(**read_json(folder, "config.json").get("encoder", {})))
    with safe_open(str(weights_path), framework="pt", device="cpu") as weights:
        state = {key: weights.get_tensor(key).float() for key in weights.keys() if key.startswith(("encoder.", "ctc."))}
    model.load_state_dict(state, strict=True)
    return model.eval()
