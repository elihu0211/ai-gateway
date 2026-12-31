"""字元框：一行中的每個字元在頁面上的位置。

PP-OCRv6 給出每個字元沿其行的位置（CTC frames）。這裡把該位置變成原始影像上的四點多邊形，方法是沿行自身多邊形的長軸方向
切開。框跟隨行的最終文字，不論來自哪個讀取器：裁定器放在 PP-OCRv6 所讀字元位置上的字元，接手該字元的位置；PP-OCRv6 漏掉
的字元則與鄰字共用位置。每個有文字的行，其每個字元都有框。
"""
from __future__ import annotations

from collections.abc import Callable, Sequence

import numpy as np

from pipeline.arbiter import align


def char_quads(polygon: np.ndarray, vertical: bool, spans: Sequence[tuple[float, float]]) -> np.ndarray:
    """行的多邊形（左上、右上、右下、左下） -> (n, 4, 2) 四邊形，每個 span 一個。

    水平行由左至右切；直欄由上至下切，即其字元的閱讀方向。每個四邊形的角順序同多邊形。"""
    first, second, third, fourth = (np.asarray(point, np.float64) for point in polygon)
    if vertical:
        start, end = (first, fourth), (second, third)  # 左邊與右邊，向下延伸
    else:
        start, end = (first, second), (fourth, third)  # 上邊與下邊，向右延伸
    quads = np.empty((len(spans), 4, 2))
    for i, (low, high) in enumerate(spans):
        p0, p1 = (a + low * (b - a) for a, b in (start, end))  # span 起點的切口，位於兩邊上
        q0, q1 = (a + high * (b - a) for a, b in (start, end))  # 以及終點處
        quads[i] = [p0, p1, q1, q0] if vertical else [p0, q0, q1, p1]
    return quads


def fit_spans(final: str, reading: str, spans: Sequence[tuple[float, float]]) -> list[tuple[tuple[float, float], int | None]]:
    """依量測 span 時的讀法，給出 `final` 中每個字元在行上的位置。

    回傳每個字元的 (span, index in `reading`)；讀法缺少的字元其 index 為 None。取代另一字元的字元接手其位置。讀法漏掉的
    字元，與旁邊的字元共用其所佔範圍；沒有可共用者時，由讀法切分整行。"""
    places: list[tuple[float, float] | None] = [None] * len(final)
    source: list[int | None] = [None] * len(final)
    for i, j in align(final, reading):
        if i is not None and j is not None:
            places[i], source[i] = spans[j], j
    i = 0
    while i < len(final):
        if places[i] is not None:
            i += 1
            continue
        end = i
        while end < len(final) and places[end] is None:
            end += 1
        before = places[i - 1] if i else None
        after = places[end] if end < len(final) else None
        if before is None and after is None:
            low, high, first = 0.0, 1.0, i
        else:
            low = (before or after)[0]  # type: ignore[index]
            high = (after or before)[1]  # type: ignore[index]
            first = i - 1 if before else i
        last = end + 1 if after else end
        step = (high - low) / (last - first)
        for n, k in enumerate(range(first, last)):
            places[k] = (low + n * step, low + (n + 1) * step)
        i = end
    return [(place, j) for place, j in zip(places, source)]  # type: ignore[misc]


def characters(text: str, confidences: Sequence[float], quads: np.ndarray,
               to_page: Callable[[np.ndarray], np.ndarray], size: tuple[int, int]) -> list[dict]:
    """行的 `chars`：文字、信心值與原始影像座標中的多邊形。
    size：該影像的 (width, height)；點永不落在其外。"""
    points = np.clip(to_page(quads.reshape(-1, 2)), 0, np.array(size)).reshape(-1, 4, 2)
    return [{"text": character, "confidence": round(float(confidence), 3),
             "polygon": [[round(float(x)), round(float(y))] for x, y in quad]}
            for character, confidence, quad in zip(text, confidences, points)]


def attach(result: dict) -> dict:
    """在每個讀取器都對文字表過態之後，把 first_pass() 記下的內容轉為 `chars`。"""
    for line in result["lines"]:
        place = line.pop("_place", None)
        if place is None or not line["text"]:
            continue
        reading, confidences, spans, frame, vertical, size, *back = place  # back：frame 不是影像座標時使用
        fitted = fit_spans(line["text"], reading, spans)
        quads = char_quads(frame, vertical, [span for span, _ in fitted])
        scores = [confidences[j] if j is not None else line["confidence"] for _, j in fitted]
        line["chars"] = characters(line["text"], scores, quads, back[0] if back else (lambda points: points), size)
    return result
