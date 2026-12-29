"""Smart fast/slow OCR routing (`auto-ocr`) between PP-OCR and MLX PaddleOCR-VL."""
from __future__ import annotations

import statistics
from typing import Any

import cv2
import numpy as np

from pipeline.preprocess.stages.enhance import BLUR_LAP_THRESHOLD, BLUR_MIN_SPREAD

_LOW_QUALITY_DEFECTS = frozenset({"blurry", "faint", "noisy"})


def is_blurry_fax(image: np.ndarray) -> bool:
    """Return True if an image looks like a downsampled or blurred fax scan."""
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
    min_confidence: float = 0.88,
    min_line_confidence: float = 0.50,
    weak_share: float = 0.10,
) -> tuple[bool, str]:
    """Decide whether a page should escalate from fast PP-OCR to MLX PaddleOCR-VL.

    A watermark is not looked for: its grey levels are also those of grey paper, of shadows and of creases, so a page
    with one is escalated like any other, by what its quality and its reading say.

    Vertical writing is what the reader judged on the page stood upright: on a page that came on its side, the boxes of
    level writing stand tall on the page as it came.

    A page of many lines nearly always has one the reader is unsure of, a logo or a page number, so what counts is
    how much of the text is on such lines: `weak_share` of its characters or more."""
    if quality_report is not None:
        defects = set(quality_report.get("defects", ()))
        score = float(quality_report.get("score", 1.0))
        if (defects & _LOW_QUALITY_DEFECTS) or score < 0.75:
            return True, "low_quality"
    if is_blurry_fax(image):
        return True, "blurry_fax"
    if lines:
        vertical = 0
        confidences: list[float] = []
        written = weak = 0  # characters on the page, and on its lines below min_line_confidence
        for line in lines:
            vertical += bool(line.get("vertical"))
            conf = line.get("confidence")
            if isinstance(conf, (int, float)):
                confidences.append(float(conf))
                length = len("".join(str(line.get("text", "")).split()))
                written += length
                weak += length if conf < min_line_confidence else 0
        if vertical > len(lines) / 2:
            return True, "vertical_layout"
        if written and weak / written >= weak_share:
            return True, "low_line_confidence"
        if confidences and statistics.median(confidences) < min_confidence:
            return True, "low_confidence"
    return False, "fast_ok"
