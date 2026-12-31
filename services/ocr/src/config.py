"""載入 config/ocr_config.yaml，流程預設值的唯一來源。OCR_CONFIG 指名的檔案只寫出不同之處。相對路徑從 repository 根目錄起算。

python config.py ppocr    印出某個模型的資料夾，供 services/ocr/fetch.sh 詢問

未知的鍵視為錯誤，避免打錯字時默默退回預設值。
"""
from __future__ import annotations

import os
import sys
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any, TypeVar, cast

import yaml

ROOT = Path(__file__).resolve().parents[3]
DEFAULT_PATH = Path(__file__).resolve().parents[1] / "config" / "ocr_config.yaml"


@dataclass(frozen=True)
class Models:
    """模型資料夾與常用字清單。"""

    ppocr: Path
    sikadeer: Path
    sikadeer_full: Path
    common_chars: Path
    orientation: Path  # 沒有它時，頁面照原樣讀取
    structure: Path  # layout/ 與 table/
    dewarp: Path  # 沒有它時，拍攝的頁面照原樣讀取


@dataclass(frozen=True)
class Cpu:
    """worker 行程與執行緒。workers 為 0 代表：依效能核心數決定。"""

    fast_workers: int
    dual_workers: int
    full_workers: int
    det_threads: int
    reader_a_threads: int
    reader_b_threads: int


@dataclass(frozen=True)
class Coreml:
    """文字偵測器與 PP-OCRv6 在 Apple silicon 的 GPU 上，透過 ONNX Runtime 的 CoreML provider。

    預設開啟（`OCR_COREML=false` 強制使用 CPU）。Core ML 會為每個形狀保留 GPU 緩衝區，因此預設值很少：六個寬度（每次呼叫
    四行）與三種頁面尺寸。八行與十二種頁面尺寸時，一個行程佔用 21 GB。服務在單一推論行程中建立它們
    （pipeline/inference.py）；沒有推論行程的指令稿自行建立。

    下列每個形狀建立一個 session，輸入補白到能容納它的最小形狀。CPU 讀取任何形狀都放不下的內容；此功能關閉或缺少
    provider 時，全部由 CPU 處理。"""

    enabled: bool  # OCR_COREML 可覆寫
    cache_dir: str  # 編譯後的模型，自 repository 根目錄起算；刪掉只是要重建
    # 辨識畫布寬度；高度為 recognizer.a_height
    rec_widths: list[int]
    rec_batch: int  # 單次 GPU 呼叫的行數；CPU 處理多少仍由 recognizer.a_batch 設定
    # 偵測輸入的 [height, width]；單一頁面尺寸的形狀就佔約 2.7 GB
    det_shapes: list[list[int]]  # 無：偵測器留在 CPU


@dataclass(frozen=True)
class Preprocess:
    max_side: int
    min_side: int
    full_range: bool
    enlarge_below: int  # 像素；0 = 永不
    enlarge_to: int
    orientation: bool
    deskew: bool
    deskew_max_angle: float
    illumination: bool = False
    border_trim: bool = False

    def __post_init__(self) -> None:
        if not 0 < self.deskew_max_angle <= 45:
            raise ValueError("deskew_max_angle has to lie between 0 and 45; deskew: false turns it off")


@dataclass(frozen=True)
class Detector:
    """None 沿用模型出廠值（inference.yml）。"""

    max_side: int
    threshold: float | None
    box_threshold: float | None
    unclip_ratio: float | None


@dataclass(frozen=True)
class Recognizer:
    a_height: int
    a_max_ratio: float  # 更寬的行分段讀取
    a_batch: int
    b_height: int  # 0 保留裁切圖原本的高度
    b_max_ratio: float
    b_batch: int
    b_backend: str  # onnx (int8) | torch (fp32)
    traditional_only: bool  # 沒有任何讀取器寫出簡體字形；OCR_LANGUAGES 可覆寫


@dataclass(frozen=True)
class Arbiter:
    accept_confidence: float
    margin: float
    dictionary_weight: float
    uncertain_below: float


@dataclass(frozen=True)
class Full:
    """完整版 SikaDeer-OCR：爭議行的第三個讀取器，以及 markdown / json / kv task。"""

    escalate: bool  # False：text task 不使用語言模型
    device: str  # cpu | mps | auto
    threads: int  # device 為 cpu 時的 CPU 執行緒數


@dataclass(frozen=True)
class Config:
    models: Models
    cpu: Cpu
    coreml: Coreml
    preprocess: Preprocess
    detector: Detector
    recognizer: Recognizer
    arbiter: Arbiter
    full: Full


T = TypeVar("T")


def _section(kind: type[T], values: dict[str, Any], name: str) -> T:
    unknown = set(values) - {f.name for f in fields(cast("Any", kind))}
    if unknown:
        raise ValueError(f"unknown keys in section {name}: {', '.join(sorted(unknown))}")
    return kind(**values)


def wants_traditional_only(languages: str) -> bool:
    """要求的是繁體中文，且沒有任何也寫簡體字形的語言。"""
    codes = [code.strip().lower() for code in languages.split(",")]
    return any("hant" in c for c in codes) and not any("hans" in c or c.startswith("ja") for c in codes)


def _read(path: Path) -> dict[str, dict[str, Any]]:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as error:
        raise ValueError(f"cannot read {path}: {error}") from error
    if not isinstance(data, dict):
        raise ValueError(f"cannot read {path}: it is not a mapping of sections")
    data = cast("dict[str, Any]", data)
    sections = {f.name for f in fields(Config)}
    if set(data) - sections:
        raise ValueError(f"unknown sections in {path}: {', '.join(sorted(set(data) - sections))}")
    return {name: values or {} for name, values in data.items()}


def load_config(path: str | os.PathLike[str] | None = None) -> Config:
    """出廠 YAML 檔，再來是 OCR_CONFIG（或 `path`）的檔案，最後是本機設定。"""
    # 放在這裡，讓上方類別即使 lib/ 不在路徑中也能使用
    from aigw.settings import Ocr, load

    machine = load(Ocr)
    data = _read(DEFAULT_PATH)
    if chosen := path or machine.ocr_config:
        for name, values in _read(Path(chosen)).items():
            data[name] = {**data[name], **values}
    folders = {"ppocr": machine.ppocr_model_dir, "sikadeer": machine.sikadeer_model_dir,
               "sikadeer_full": machine.sikadeer_full_model_dir, "orientation": machine.orientation_model_dir,
               "structure": machine.structure_model_dir, "dewarp": machine.dewarp_model_dir}
    data["models"].update({key: folder for key, folder in folders.items() if folder})
    workers = {"fast_workers": machine.ocr_fast_workers, "dual_workers": machine.ocr_dual_workers,
               "full_workers": machine.ocr_full_workers}
    data["cpu"].update({key: count for key, count in workers.items() if count is not None})
    if machine.ocr_coreml is not None:
        data["coreml"]["enabled"] = machine.ocr_coreml
    if os.environ.get("OCR_LANGUAGES"):  # 僅在有人設定時：其預設值不覆蓋檔案
        data["recognizer"]["traditional_only"] = wants_traditional_only(machine.ocr_languages)
    models = _section(Models, {key: ROOT / value for key, value in data["models"].items()}, "models")
    return Config(
        models=models,
        cpu=_section(Cpu, data["cpu"], "cpu"),
        coreml=_section(Coreml, data["coreml"], "coreml"),
        preprocess=_section(Preprocess, data["preprocess"], "preprocess"),
        detector=_section(Detector, data["detector"], "detector"),
        recognizer=_section(Recognizer, data["recognizer"], "recognizer"),
        arbiter=_section(Arbiter, data["arbiter"], "arbiter"),
        full=_section(Full, data["full"], "full"),
    )


if __name__ == "__main__":
    print(getattr(load_config().models, sys.argv[1]))
