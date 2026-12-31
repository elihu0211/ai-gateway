"""完整版 SikaDeer-OCR：視覺 encoder、projector 與 Barbet 1B decoder。

它逐 token 生成文字，因此能寫出句子應該說什麼而非紙上寫了什麼。串接流程因此只給它 CTC 讀取器有爭議的行，除非其中之一同意
否則標記其讀法。整頁讀取用於版面與欄位擷取。
"""
from __future__ import annotations

import contextlib
import json
import re
import unicodedata
from collections.abc import Sequence
from pathlib import Path
from typing import Any, cast

import numpy as np
import torch
from sikadeer_ocr import load, read
from sikadeer_ocr.infer import llm_read, read_page_lines
from sikadeer_ocr.tasks import SCHEMA_VERSION, parse_structured

from pipeline.versions import version_of
from recognizers import barbet_speed

DEVICES = ("auto", "cpu", "mps")


class SikaDeerFullReader:
    name = "sikadeer_full"

    def __init__(self, folder: Path, device: str = "cpu", threads: int = 8):
        if device not in DEVICES:
            raise ValueError(f"full.device must be one of {', '.join(DEVICES)}")
        if device == "auto":
            device = "mps" if torch.backends.mps.is_available() else "cpu"
        self.device = device
        if device == "cpu":
            torch.set_num_threads(threads)
        # 在 Apple GPU 上 BF16 比 FP32 省記憶體與時間；在 CPU 上相反
        self.dtype = torch.bfloat16 if device == "mps" else torch.float32
        self.version = version_of(folder / "model.safetensors")  # 此版本所有權重都在這一個檔案
        self.model, self.charset = load(str(folder), device=device, dtype=self.dtype)
        if device == "mps":
            barbet_speed.speed_up(self.model)

    @contextlib.contextmanager
    def _job(self):
        """圍繞模型的每次呼叫。影像以 FP32 到達，因此 BF16 權重需要 autocast；且 PyTorch 保留用過的各尺寸 GPU 緩衝區，不歸
        還則行程隨每個新頁面增長。"""
        if self.device != "mps":
            yield
            return
        try:
            with torch.autocast("mps", dtype=self.dtype):
                yield
        finally:
            torch.mps.empty_cache()

    def read_lines(self, crops: list[np.ndarray]) -> list[str]:
        """爭議行裁切圖的第三個讀取器；相同尺寸裁切圖共批。decoder 撞到上限或迴圈時為 ""。"""
        with self._job():
            results = cast("list[tuple[str, dict[str, Any]]]", llm_read(self.model, [np.ascontiguousarray(crop) for crop in crops], "text"))
        return [text.strip() if info["stop"] == "eos" else "" for text, info in results]

    def read_kv_fast(self, image: np.ndarray) -> dict:
        """不做緩慢逐行 LLM 重讀的表單欄位。由呼叫端用 verify_kv() 驗證值。"""
        with self._job():
            text, info = cast("list[tuple[str, dict[str, Any]]]", llm_read(self.model, [image], "kv"))[0]
        obj, status = parse_structured("kv", text)
        if status == "invalid":
            try:
                listed = [field for field in json.loads(text)["fields"] if "value" in field]
            except (ValueError, KeyError, TypeError):
                listed = []
            if listed:
                repaired, _ = parse_structured("kv", json.dumps({"schema_version": SCHEMA_VERSION, "fields": listed}))
                if repaired and repaired["fields"]:
                    obj, status = repaired, "repaired"
        return {"text": json.dumps(obj, ensure_ascii=False) if obj is not None else text,
                "stop": info["stop"], "status": status}

    def read(self, image: np.ndarray, task: str = "text") -> dict:
        """RGB 頁面 -> {text, stop, status?}。"""
        with self._job():
            if task == "text":
                # 不用 read(task="text")：在白紙上它會逐行複查並把寬間距手寫拆成單字
                text, info = cast("list[tuple[str, dict[str, Any]]]", llm_read(self.model, [image], "text"))[0]
                return {"text": text, "stop": info["stop"]}
            result = read(self.model, self.charset, image, task=task)
            if task == "kv" and result.get("status") == "invalid":
                result = self._keep_whole_fields(result, image)
        output = {"text": result.get("marked") or result["text"], "stop": result["stop"]}
        if "status" in result:
            output["status"] = result["status"]
        return output

    def _keep_whole_fields(self, result: dict, image: np.ndarray) -> dict:
        """模型也列出沒有值的行，套件便在檢查任何欄位前因它們拒絕全部欄位。去掉那些行，並標記逐行讀頁沒有的值。"""
        try:
            listed = [field for field in json.loads(result["text"])["fields"] if "value" in field]
        except (ValueError, KeyError, TypeError):
            return result
        found, _ = parse_structured("kv", json.dumps({"schema_version": SCHEMA_VERSION, "fields": listed}))
        if not found or not found["fields"]:
            return result
        written = _bare(str(read_page_lines(self.model, image, self.charset)["text"]))
        for field in found["fields"]:
            field["source"] = "unknown"  # 如套件的做法：其手寫或印刷判斷不可靠
            if _bare(field["value"]) not in written:
                field["value"] = f"⟦{field['value']}|?⟧"
        return {**result, "text": json.dumps(found, ensure_ascii=False), "status": "repaired"}


def _bare(text: str) -> str:
    return re.sub(r"\s", "", unicodedata.normalize("NFKC", text))


def _edit_distance(a: str, b: str) -> int:
    if len(a) < len(b):
        a, b = b, a
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        curr = [i]
        for j, cb in enumerate(b, 1):
            curr.append(min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = curr
    return prev[-1]


def verify_kv(result: dict, reference_lines: Sequence[str]) -> dict:
    """依參考 OCR 行（如來自 PP-OCRv6）驗證 kv 欄位。盡可能修復含無值項目而無效的輸出；未確認值標 ⟦value|?⟧。"""
    text = result.get("text", "")
    status = result.get("status", "valid")
    obj = None
    if status == "invalid":
        try:
            listed = [field for field in json.loads(text)["fields"] if "value" in field]
        except (ValueError, KeyError, TypeError):
            return result
        if not listed:
            return result
        repaired, _ = parse_structured("kv", json.dumps({"schema_version": SCHEMA_VERSION, "fields": listed}))
        if not repaired or not repaired["fields"]:
            return result
        obj, status = repaired, "repaired"
    else:
        try:
            obj = json.loads(text)
        except (ValueError, TypeError):
            return result
        if not isinstance(obj, dict) or not isinstance(obj.get("fields"), list):
            return result
    norm_lines = [_bare(str(line)) for line in reference_lines]
    page_text = "".join(norm_lines)
    for field in obj["fields"]:
        field["source"] = "unknown"
        value = field.get("value", "")
        v = _bare(str(value))
        if v and v not in page_text and not any(
            v in ln or (ln and _edit_distance(v, ln) <= len(v) // 6) for ln in norm_lines
        ):
            field["value"] = f"⟦{value}|?⟧"
    return {**result, "text": json.dumps(obj, ensure_ascii=False), "status": status}
