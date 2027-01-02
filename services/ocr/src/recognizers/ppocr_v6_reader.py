"""讀取器 A：PP-OCRv6 辨識（CTC），以 ONNX Runtime 在 CPU 上，或啟用 `coreml` 時在 GPU 上。輸入高 48，寬度動態。"""
from __future__ import annotations

import math
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import cv2
import numpy as np

import onnxruntime

from config import Config, Coreml
from pipeline.detector import cpu_session, infer, read_yaml, split_wide
from pipeline.fixed_shapes import best_frames
from pipeline.inference import Remote, on_gpu
from pipeline.versions import version_of
from recognizers.base import LineRead, banned_indices, frames_to_text, simplified_indices

NARROWEST = 320  # PP-OCRv6 把較短行補白到的寬度
# 供 cv2.LUT：像素 256 個階調各自的 (level / 255 - 0.5) / 0.5，到最後一位元
LEVELS = (np.arange(256, dtype=np.float32) / 255 - 0.5) / 0.5


class PPOCRv6Reader:
    name = "pp_ocrv6"

    def __init__(self, folder: Path, threads: int, height: int = 48, max_ratio: float = 40.0, batch: int = 1,
                 traditional_only: bool = False, coreml: Coreml | None = None):
        characters = read_yaml(folder / "inference.yml")["PostProcess"]["character_dict"]
        self.table = [""] + [str(c) for c in characters] + [" "]
        self.height, self.max_ratio, self.batch, self.threads = height, max_ratio, batch, max(1, threads)
        self.version = version_of(folder / "inference.onnx")
        # 一次呼叫一個執行緒、多個呼叫並行，同讀取器 B：一行太小不值得分給多執行緒，且此模型在批次中處理一行比單獨處理
        # 慢數倍。因此一次呼叫是一行（`a_batch`）一個執行緒，同時執行的呼叫數等於執行緒數（docs/zh-TW/architecture.md，
        # 〈推論〉）。啟用 GPU 推論行程時，CPU ONNX session 延遲至實際退回 CPU 才載入，節省每個 worker 記憶體。
        self._model_path = folder / "inference.onnx"
        self._session: onnxruntime.InferenceSession | None = None
        self.lanes = ThreadPoolExecutor(self.threads, thread_name_prefix="reader-a")
        # GPU 一次呼叫讀 `rec_batch` 行、取其中一個寬度，因此只看到少數形狀。Core ML 為每個形狀保留隨批次增長的緩衝區，
        # 更大批次也幾乎不會讀得更快。
        self.gpu_batch = coreml.rec_batch if coreml else batch
        self.gpu = on_gpu(
            self._model_path,
            lambda: self.session,
            [(self.gpu_batch, 3, height, w) for w in coreml.rec_widths],
            coreml,
            declared=("batch", 3, height, "width"),
        ) if coreml else None
        if not isinstance(self.gpu, Remote):
            self._session = cpu_session(self._model_path, 1)
        # 模型是多語的，在品質差的繁體頁面上會寫出簡體字形
        self.banned = simplified_indices(self.table) if traditional_only else []
        self.requested: dict[str, list[int]] = {}  # 呼叫端禁用字元的類別，以其送來的字串為鍵

    @property
    def session(self) -> onnxruntime.InferenceSession:
        if self._session is None:
            self._session = cpu_session(self._model_path, 1)
        return self._session

    def classes(self, banned: str) -> list[int]:
        """永不勝出的類別：簡體字形（設定時）與此請求的字元。"""
        if not banned:
            return self.banned
        if banned not in self.requested:
            if len(self.requested) >= 16:  # 呼叫端會送同一份清單；一直變動的清單不值得快取
                self.requested.clear()
            self.requested[banned] = sorted({*self.banned, *banned_indices(self.table, banned)})
        return self.requested[banned]

    def frames(self, tensor: np.ndarray, banned: list[int]) -> tuple[np.ndarray, np.ndarray]:
        """(lines, 3, height, canvas) 批次中每個 frame 的勝出類別與機率，各 (lines, frames)，frames 數依畫布而定。`banned`
        中的類別永不勝出。"""
        read = self.gpu.read(tensor, banned) if self.gpu else None
        if read is not None:
            return read
        return best_frames(infer(self.session, {self.session.get_inputs()[0].name: tensor})[0], banned)

    def for_gpu(self, canvas: int) -> bool:
        """GPU 是否讀此畫布的行；其他由 CPU 讀。"""
        return bool(self.gpu and self.gpu.fit((1, 3, self.height, canvas)))

    def canvas(self, width: int) -> int:
        """此寬度行的輸入寬度：自身寬度、至少 NARROWEST，有 GPU 時為能容納它的形狀寬度。其他行不影響：補白會改變模型讀到的
        內容。"""
        own = max(NARROWEST, width)
        bucket = self.gpu.fit((self.gpu_batch, 3, self.height, own)) if self.gpu else None
        return bucket[3] if bucket else own

    def calls(self, same: list[int]) -> list[list[int]]:
        """同一畫布寬度的行 -> 每次呼叫的行：CPU 為 `batch`，GPU 為 `rec_batch`。"""
        size = self.gpu_batch if self.gpu else max(1, self.batch)
        return [same[start:start + size] for start in range(0, len(same), size)]

    def read(self, lines: Sequence[np.ndarray], banned: str = "") -> list[LineRead]:
        """水平 RGB 行影像 -> 各一個讀法，不受同批其他行影響：只有畫布寬度相同的行共批。
        banned：本次呼叫不得寫出的字元，加在設定者之上。"""
        pieces = [(owner, piece) for owner, line in enumerate(lines) for piece in split_wide(line, self.max_ratio)]
        widths = [max(16, math.ceil(self.height * p.shape[1] / p.shape[0])) for _, p in pieces]
        by_canvas: dict[int, list[int]] = {}
        for k, width in enumerate(widths):
            by_canvas.setdefault(self.canvas(width), []).append(k)
        never = self.classes(banned)

        def read_together(call: tuple[int, list[int]]) -> list[LineRead]:
            canvas, part = call
            tensor = np.zeros((len(part), 3, self.height, canvas), np.float32)
            for row, k in enumerate(part):
                resized = cv2.LUT(cv2.resize(pieces[k][1], (widths[k], self.height)), LEVELS)
                tensor[row, :, :, :widths[k]] = resized[:, :, ::-1].transpose(2, 0, 1)  # 模型期望 BGR
            best, score = self.frames(tensor, never)
            found = []
            for row, k in enumerate(part):
                end = math.ceil(best.shape[1] * widths[k] / canvas)
                found.append(frames_to_text(best[row, :end].tolist(), score[row, :end].tolist(), self.table))
            return found

        calls = [(canvas, part) for canvas, same in sorted(by_canvas.items()) for part in self.calls(same)]
        on_gpu = [call for call in calls if self.for_gpu(call[0])]
        # 最寬者優先：耗時最長，執行緒結束時間較一致
        on_cpu = sorted((call for call in calls if call not in on_gpu), key=lambda call: -call[0])
        waiting = self.lanes.map(read_together, on_cpu)  # 從此起進行中
        read: list[LineRead] = [LineRead()] * len(pieces)
        # GPU 一次接一個呼叫：Core ML 為每個進行中呼叫保留緩衝區
        for (_, part), found in (*zip(on_gpu, map(read_together, on_gpu)), *zip(on_cpu, waiting)):
            for k, reading in zip(part, found):
                read[k] = reading
        out = [LineRead() for _ in lines]
        spans: list[list[tuple[float, float]]] = [[] for _ in lines]
        offsets = [0] * len(lines)  # 已排版的行像素
        for (owner, line), piece in zip(pieces, read):
            width = line.shape[1]
            spans[owner].extend((offsets[owner] + low * width, offsets[owner] + high * width)
                                for low, high in piece.spans)
            offsets[owner] += width
            out[owner] = out[owner] + piece
        whole = []
        for reading, found, total in zip(out, spans, offsets):
            shares = tuple((low / total, high / total) for low, high in found) if total else ()
            whole.append(LineRead(reading.text, reading.confidences, shares if len(shares) == len(reading.text) else ()))
        return whole


def from_config(config: Config) -> PPOCRv6Reader:
    """依設定的讀取器 A。"""
    recognizer = config.recognizer
    return PPOCRv6Reader(config.models.ppocr / "rec", config.cpu.reader_a_threads, recognizer.a_height,
                         recognizer.a_max_ratio, recognizer.a_batch, recognizer.traditional_only, config.coreml)
