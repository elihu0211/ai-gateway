"""The light on a page: levels spread over the whole range, and uneven light flattened."""
from __future__ import annotations

import cv2
import numpy as np

from config import Preprocess
from pipeline.native import native
from pipeline.preprocess.context import PageContext
from pipeline.preprocess.stages.geometry import _scale
from pipeline.quality import ENDS, noise, stands_out

FEW = 0.35
STEP = 2


def full_range(image: np.ndarray) -> np.ndarray:
    """Spread a low-range faded/dark RGB page across [0, 255]; return clean/blank pages untouched."""
    if min(image.shape[:2]) < 2 * STEP:
        return image
    gray = cv2.cvtColor(
        cv2.resize(image, None, fx=1 / STEP, fy=1 / STEP, interpolation=cv2.INTER_NEAREST),
        cv2.COLOR_RGB2GRAY,
    )
    counted = np.cumsum(cv2.calcHist([gray], [0], None, [256], [0, 256]))
    darkest, lightest = (int(np.searchsorted(counted, share * counted[-1])) for share in ENDS)
    spread = lightest - darkest
    if spread >= FEW * 255 or not stands_out(spread, noise(gray)):
        return image
    table = np.clip((np.arange(256, dtype=np.float32) - darkest) * (255 / spread), 0, 255).round().astype(np.uint8)
    return cv2.LUT(image, table)


def normalize_illumination(image: np.ndarray) -> np.ndarray:
    """Flatten uneven lighting, mobile camera shadows, or spine shading."""
    height, width = image.shape[:2]
    if min(height, width) < 64:
        return image
    scale = min(1.0, 320.0 / max(height, width))
    small = _scale(image, scale) if scale < 1.0 else image
    gray = cv2.cvtColor(small, cv2.COLOR_RGB2GRAY)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (15, 15))
    bg_small = cv2.GaussianBlur(cv2.morphologyEx(gray, cv2.MORPH_CLOSE, kernel), (21, 21), 0)
    bg_range = float(np.percentile(bg_small, 98) - np.percentile(bg_small, 2))
    bg_std = float(bg_small.std())
    bg_median = float(np.median(bg_small))
    if bg_median < 80.0 or bg_range < 35.0 or bg_std < 12.0:
        return image
    target = float(np.clip(np.percentile(bg_small, 95), 220.0, 250.0))
    return native().illumination(image, bg_small, target)


class IlluminationStage:
    name = "illumination"

    def run(self, ctx: PageContext, options: Preprocess) -> PageContext:
        if not options.illumination:
            return ctx
        lit = normalize_illumination(ctx.image)
        if lit is ctx.image:
            return ctx
        return ctx.updated(lit, stage=self.name)
