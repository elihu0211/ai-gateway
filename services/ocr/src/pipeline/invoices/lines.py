"""辨識出的行：型別與版面上的基本操作。"""
from __future__ import annotations

import math
import re
import statistics
from collections.abc import Mapping, Sequence
from typing import Any, NamedTuple

from pipeline import checks

Line = Mapping[str, Any]  # text, bbox；另可有 polygon, plain, status, contradicted, confidence, sheet, note, stamp
Box = list[int]

LOW_CONFIDENCE = 0.5  # 與 aigw.document 相同


class Value(NamedTuple):
    value: Any
    at: tuple[int, ...]  # 讀到它的行


def printed(line: Line) -> str:
    return line.get("plain", line["text"]).strip()


def doubtful(line: Line) -> bool:
    confidence = line.get("confidence")
    return (line.get("status") == "review" or "contradicted" in line or line.get("stamp") == "over"
            or bool(line.get("cut_off")) or confidence is not None and confidence < LOW_CONFIDENCE)


def right_of(lines: Sequence[Line], places: Sequence[int], at: int) -> list[int]:
    found = [other for other in places if other != at and lines[other]["bbox"][0] >= lines[at]["bbox"][2] - 2
             and checks._same_row(lines[at], lines[other])]
    return sorted(found, key=lambda other: lines[other]["bbox"][0])


def labelled(lines: Sequence[Line], places: Sequence[int], label: re.Pattern[str],
             value: re.Pattern[str]) -> Value | None:
    """標籤後面的值：同一行其後，或右側最近的一行。"""
    for at in places:
        text = checks._written(lines[at])
        named = label.search(text)
        if not named:
            continue
        found = value.search(text, named.end())
        if found:
            return Value(found[1] if found.groups() else found[0], (at,))
        for other in right_of(lines, places, at)[:1]:
            found = value.search(checks._written(lines[other]))
            if found:
                return Value(found[1] if found.groups() else found[0], (at, other))
    return None


def amount_of(lines: Sequence[Line], places: Sequence[int], labels: Sequence[re.Pattern[str]]) -> Value | None:
    """依標籤的優先順序找金額；同一標籤有幾個不同的值時不猜。"""
    for label in labels:
        found = checks._amounts(lines, places, label)
        if found:
            last = found[-1]
            return Value(last.value, last.lines) if len({part.value for part in found}) == 1 else None
    return None


def upright(box: Sequence[int], turn: int, width: int, height: int) -> Box:
    """原頁上的框 -> 逆時針轉 `turn` 度、文字正立的頁面上的框。"""
    x0, y0, x1, y1 = box
    if turn == 90:
        return [y0, width - x1, y1, width - x0]
    if turn == 180:
        return [width - x1, height - y1, width - x0, height - y0]
    if turn == 270:
        return [height - y1, x0, height - y0, x1]
    return [x0, y0, x1, y1]


def slope(lines: Sequence[Line], turn: int) -> float:
    """頁面轉正後，一行字每往右一點往下多少：長行的長邊斜率取中位數。"""
    slopes = []
    for line in lines:
        polygon = line.get("polygon")
        if not polygon:
            continue
        points = [upright([x, y, x, y], turn, 0, 0)[:2] for x, y in polygon]
        edges = [(b[0] - a[0], b[1] - a[1]) for a, b in zip(points, points[1:] + points[:1])]
        across, down = max(edges, key=lambda edge: abs(edge[0]))
        height = min(math.hypot(*edge) for edge in edges)
        if abs(across) > 3 * height and abs(down) < abs(across) / 4:
            slopes.append(down / across)
    return statistics.median(slopes) if slopes else 0.0


def level(box: Box, slope: float) -> Box:
    drop = round(slope * (box[0] + box[2]) / 2)
    return [box[0], box[1] - drop, box[2], box[3] - drop]
