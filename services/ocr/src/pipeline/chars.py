"""詞框與字元框：一行中的每個詞、每個字元在頁面上的位置。

PP-OCRv6 給出每個字元沿其行的位置（CTC frames）。這裡把該位置變成原始影像上的四點多邊形，方法是沿行自身多邊形的長軸方向
切開。框跟隨行的最終文字，不論來自哪個讀取器：裁定器放在 PP-OCRv6 所讀字元位置上的字元，接手該字元的位置；PP-OCRv6 漏掉
的字元則與鄰字共用位置。

詞是行文字中以空白分開的片段，一定回報：詞框是其首字到末字的那一段，因此詞內每個字元框的中心都落在詞框裡。詞內不再
切，所以數字、IP、代碼與沒有空白的中文不會被拆開。位置未知的行整行算一個詞。
"""
from __future__ import annotations

import re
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


def characters(text: Sequence[str], confidences: Sequence[float], quads: np.ndarray,
               to_page: Callable[[np.ndarray], np.ndarray], size: tuple[int, int]) -> list[dict]:
    """每個四邊形一筆 `{text, confidence, polygon}`，座標在原始影像上：`chars` 的字元，或 `words` 的詞。
    size：該影像的 (width, height)；點永不落在其外。"""
    points = np.clip(to_page(quads.reshape(-1, 2)), 0, np.array(size)).reshape(-1, 4, 2)
    return [{"text": character, "confidence": round(float(confidence), 3),
             "polygon": [[round(float(x)), round(float(y))] for x, y in quad]}
            for character, confidence, quad in zip(text, confidences, points)]


def word_spans(text: str) -> list[tuple[int, int]]:
    """行文字中各詞的 (start, end)：以空白分開的片段。"""
    return [found.span() for found in re.finditer(r"\S+", text)]


def words(text: str, spans: Sequence[tuple[int, int]], placed: Sequence[dict]) -> list[dict]:
    """`words`：每個詞的文字、它在行文字中的位置，加上已放好的信心值與多邊形。"""
    return [{**box, "text": text[start:end], "start": start, "end": end} for (start, end), box in zip(spans, placed)]


def whole(text: str, confidence: float, polygon: list) -> list[dict]:
    """位置未知的行：整行算一個詞，不從行框估算切點。"""
    start, end = len(text) - len(text.lstrip()), len(text.rstrip())
    return words(text, [(start, end)], [{"confidence": confidence, "polygon": polygon}]) if start < end else []


def unplaced(text: str, confidence: float, bbox: list) -> list[dict]:
    """位置未知的行的 `chars`：每個字元都給整行的框。均分出來的框看似可信，依它塗黑個資可能漏掉一部分。"""
    x0, y0, x1, y1 = bbox
    return [{"text": character, "confidence": confidence, "polygon": [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]}
            for character in text]


def attach(result: dict) -> dict:
    """在每個讀取器都對文字表過態之後，把 first_pass() 記下的位置轉為 `words`，呼叫端要求時另加 `chars`。"""
    for line in result["lines"]:
        place = line.pop("_place", None)
        if place is None or not place[2]:  # 讀取器沒給位置
            if "polygon" in line:
                line["words"] = whole(line["text"], line["confidence"], line["polygon"])
            if place is not None and place[3]:
                line["chars"] = unplaced(line["text"], line["confidence"], line["bbox"])
            continue
        reading, confidences, places, wanted, frame, vertical, size, *back = place  # back：frame 不是影像座標時使用
        text = line["text"]
        to_page = back[0] if back else (lambda points: points)
        fitted = fit_spans(text, reading, places)
        scores = [confidences[j] if j is not None else line["confidence"] for _, j in fitted]
        spans = word_spans(text)
        quads = char_quads(frame, vertical, [(fitted[start][0][0], fitted[end - 1][0][1]) for start, end in spans])
        line["words"] = words(text, spans, characters(
            [text[start:end] for start, end in spans], [min(scores[start:end]) for start, end in spans],
            quads, to_page, size))
        if wanted and text:
            quads = char_quads(frame, vertical, [span for span, _ in fitted])
            line["chars"] = characters(text, scores, quads, to_page, size)
    return result
