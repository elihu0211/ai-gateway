"""對 PP-OCRv6 沒把握的印章下行再看一次：相同裁切圖，稍窄一點、稍柔一點。

寬間距寫的字被讀成兩個（明 成 日明）等等：倒向哪邊取決於小事，包括行寬。因此可疑行再讀三次，取出現最多次的讀法。只出現一
次的永不取代第一次。多常有幫助：docs/zh-TW/ocr-evaluation.md。

不用於其他行：較窄的行也可能掉字，而只有印章下的行一定交人檢查。
"""
from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import replace

import cv2
import numpy as np

from recognizers.base import LineRead

DOUBTFUL = 0.7  # 低於此信心值的行再讀一次
WIDTHS = (0.9, 0.8)
SOFT = 1 / 70  # 模糊的 sigma，占行高比例


def _variants(crop: np.ndarray) -> list[np.ndarray]:
    height, width = crop.shape[:2]
    narrower = [cv2.resize(crop, (max(1, round(width * share)), height), interpolation=cv2.INTER_AREA)
                for share in WIDTHS]
    return [*narrower, cv2.GaussianBlur(crop, (0, 0), height * SOFT)]


def settle(first: LineRead, others: Sequence[LineRead]) -> LineRead:
    """多數一致的讀法，出現次數相同時取較有把握者。其可疑程度同第一次，使該行仍標記給人。"""
    votes: dict[str, list[LineRead]] = {}
    for reading in (first, *others):
        if reading.text.strip():
            votes.setdefault(reading.text.replace(" ", ""), []).append(reading)
    most = max(votes.values(), key=lambda same: (len(same), sum(reading.confidence for reading in same)), default=[])
    if len(most) < 2 or first in most:
        return first
    best = max(most, key=lambda reading: reading.confidence)
    weakest = best.confidences.index(best.confidence)
    return replace(best, confidences=tuple(min(first.confidence, value) if at == weakest else value
                                           for at, value in enumerate(best.confidences)))


def reread(crops: Sequence[np.ndarray], readings: Sequence[LineRead], among: Sequence[int],
           read: Callable[[list[np.ndarray]], list[LineRead]]) -> list[LineRead]:
    """水平行影像與讀到的內容 -> 相同讀法，其中 `among` 的可疑者以投票裁定。"""
    out = list(readings)
    doubtful = [at for at in among if len(readings[at].text) > 1 and readings[at].confidence < DOUBTFUL]
    if not doubtful:
        return out
    again = read([variant for at in doubtful for variant in _variants(crops[at])])
    each = len(again) // len(doubtful)
    for number, at in enumerate(doubtful):
        out[at] = settle(readings[at], again[number * each:(number + 1) * each])
    return out
