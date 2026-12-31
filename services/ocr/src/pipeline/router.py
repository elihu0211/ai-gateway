"""PP-OCR 與 MLX PaddleOCR-VL 之間的智慧快慢路由（`auto-ocr`）。"""
from __future__ import annotations

from typing import Any

import cv2
import numpy as np

BLUR_LAP_THRESHOLD = 250.0
BLUR_MIN_SPREAD = 40.0
_LOW_QUALITY_DEFECTS = frozenset({"blurry", "faint", "noisy"})


def is_blurry_fax(image: np.ndarray) -> bool:
    """影像看起來像降取樣或模糊的傳真掃描時回傳 True。"""
    if min(image.shape[:2]) < 64:
        return False
    gray = cv2.cvtColor(image[::2, ::2], cv2.COLOR_RGB2GRAY)
    spread = float(np.percentile(gray, 99) - np.percentile(gray, 1))
    lap_var = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    return spread > BLUR_MIN_SPREAD and lap_var < BLUR_LAP_THRESHOLD


def should_escalate_to_vlm(
    image: np.ndarray,
    *,
    quality_report: dict[str, Any] | None = None,
    lines: list[dict[str, Any]] | None = None,
    min_line_confidence: float = 0.50,
    weak_share: float = 0.10,
) -> tuple[bool, str]:
    """決定頁面是否該從快速的 PP-OCR 升級到 MLX PaddleOCR-VL。

    不尋找浮水印：其灰階也是灰紙、陰影與摺痕的灰階，因此有浮水印的頁面與其他頁面一樣，依品質與讀取結果升級。

    直書是讀取器在轉正頁面上判斷的：橫著進來的頁面，橫書的框在原樣頁面上是直立的。

    行多的頁面幾乎總有一行讀取器沒把握（logo 或頁碼），因此重要的是有多少文字落在這種行上：其字元的 `weak_share` 以上。

    行的低中位數本身不構成理由：依該規則送出的頁面，模型回傳的文字並不比 PP-OCR 讀到的好。"""
    if quality_report is not None:
        defects = set(quality_report.get("defects", ()))
        score = float(quality_report.get("score", 1.0))
        if (defects & _LOW_QUALITY_DEFECTS) or score < 0.75:
            return True, "low_quality"
    if is_blurry_fax(image):
        return True, "blurry_fax"
    if lines:
        vertical = 0
        written = weak = 0  # 頁面字元數，以及低於 min_line_confidence 行上的字元數
        for line in lines:
            vertical += bool(line.get("vertical"))
            conf = line.get("confidence")
            if isinstance(conf, (int, float)):
                length = len("".join(str(line.get("text", "")).split()))
                written += length
                weak += length if conf < min_line_confidence else 0
        if vertical > len(lines) / 2:
            return True, "vertical_layout"
        if written and weak / written >= weak_share:
            return True, "low_line_confidence"
    return False, "fast_ok"
