"""個人編號標籤旁的內容，不論讀到什麼都抹掉。

讀錯的編號過不了檢查碼，手寫字常常完全讀不到，所以只看文字不夠：標籤表示編號在那裡。它的位置來自表格的線。
沒有表格時，是標籤旁讀到的那一行，或該列中這種編號所占的長度。空白格也抹掉：這裡分不出空白與淡手寫。"""
from __future__ import annotations

from collections.abc import Collection, Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np

from redaction.detect import is_checked, is_label, open_kinds
from redaction.layout import runs_up_or_down, same_row
from redaction.rulings import SPAN, Rulings
from redaction.shapes import Box, Mask

if TYPE_CHECKING:
    from aigw_client import Line, Reading

ROOM = 4  # 一段列寬度達標籤高度的這麼多倍時，容得下一個編號
WIDE = 6
REACH = 12  # 沒有表格時，編號最多占其標籤高度的這麼多倍
BOX = 2  # 單一數字的格子寬度最多是標籤高度的這麼多倍
BOXES = 6  # 而一個編號至少有這麼多格
TALL = 4  # 在距離標籤高度這麼多倍的範圍內尋找格子上下的線

Span = tuple[int, int]


@dataclass(frozen=True)
class _Label:
    parts: tuple[Line, ...]  # 一行，標籤換行時為兩行
    kinds: tuple[str, ...]
    box: Box  # 只算標籤本身，不含同一行其後的內容
    tall: int  # 其中一行的高度


def has_open_label(reading: Reading, entities: Collection[str]) -> bool:
    return any(True for _ in _labels(reading, entities))


def open_cells(reading: Reading, entities: Collection[str], lines: Rulings) -> list[tuple[str, Box]]:
    """每個這類標籤旁邊或下方內容的（種類, 框），已知完整讀出的編號除外。"""
    return [(kind, box) for label in _labels(reading, entities) for kind in label.kinds
            for box in _beside(label, kind, reading, lines) if box[0] < box[2] and box[1] < box[3]]


def _labels(reading: Reading, entities: Collection[str]) -> Iterator[_Label]:
    flat = [line for line in reading.lines if not runs_up_or_down(line)]
    for line in flat:
        kinds = open_kinds(line.text, entities)
        x0, y0, x1, y1 = line.bbox
        if kinds:
            if line.chars:  # 一行常會吞進讀不出的手寫字，所以它自己的框並非標籤的結束位置
                end = max(kinds.values())
                end += len(line.text[end:]) - len(line.text[end:].lstrip(" \u3000:：#"))
                x1 = min(x1, max(p[0] for p in line.chars[min(end, len(line.chars)) - 1].polygon))
            yield _Label((line,), tuple(kinds), (x0, y0, x1, y1), y1 - y0)
            continue
        for below in flat:
            a0, b0, a1, b1 = below.bbox
            tall = min(y1 - y0, b1 - b0)
            if below is line or min(x1, a1) <= max(x0, a0) or not -0.4 * tall <= b0 - y1 <= 0.6 * tall:
                continue
            if open_kinds(below.text, entities):  # 它本身就是標籤
                continue
            if kinds := open_kinds(line.text.strip() + below.text.strip(), entities):
                yield _Label((line, below), tuple(kinds), (min(x0, a0), y0, max(x1, a1), b1), tall)


def _beside(label: _Label, kind: str, reading: Reading, lines: Rulings) -> list[Box]:
    _, y0, x1, y1 = label.box
    tall = label.tall
    others = [line for line in reading.lines if not any(line is part for part in label.parts)
              and not runs_up_or_down(line)]
    row = sorted((line for line in others if _on_row(label, line) and line.bbox[0] >= x1 - tall),
                 key=lambda line: line.bbox[0])
    heading = next((line for line in row if is_label(line.text) or open_kinds(line.text)), None)
    limit = heading.bbox[0] if heading else reading.width
    values = [line for line in row if line.bbox[0] < limit and line is not heading]
    if any(is_checked(kind, line.text) for line in values[:1]):
        return []

    walls = _without_boxes(_runs(lines.vertical[y0:y1, x1:].mean(axis=0) >= SPAN, x1), tall)
    if not walls:
        return _without_table(label, kind, values, others, heading, limit, reading)
    own = (x1, walls[0][0])
    after = (walls[0][1], walls[1][0]) if len(walls) > 1 else None
    headings = False
    if after and heading and heading.bbox[0] < after[1] - tall // 2:  # 下一格是另一個欄位
        after = None
        headings = not values and not label.parts[-1].text.rstrip().endswith((":", "："))
    within = bool(values) and values[0].bbox[0] < own[1] - tall // 2  # 標籤格中讀到了東西
    spans: list[Span] = []
    if after and not within:
        spans.append(after)
    # 編號比較可能在別處時，標籤格需要更多空間才會被當成它的位置
    room = (WIDE if after or headings else ROOM) * tall
    if within or (not values and own[1] - own[0] >= room):
        spans.append(own)
    boxes = [_cell(span, y0, y1, tall, lines, values) for span in spans]
    if headings or not boxes:
        boxes += _under(label, kind, walls[0][0], others, lines)
    return boxes


def _without_boxes(walls: list[Span], tall: int) -> list[Span]:
    """標籤旁的牆，不含一排小格（每個數字一格）的牆：它們算一格。其後沒有牆時，保留最後一道。"""
    gaps = [after[0] - wall[1] for wall, after in zip(walls, walls[1:])]
    for first in range(len(gaps)):
        last = first
        while last < len(gaps) and gaps[last] <= BOX * tall and abs(gaps[last] - gaps[first]) <= tall // 4:
            last += 1
        if last - first >= BOXES:  # walls[first] 到 walls[last]；前面沒有東西時，第一道是該格的
            return walls[:max(first, 1)] + walls[min(last + 1, len(walls) - 1):]
    return walls


def _on_row(label: _Label, line: Line) -> bool:
    """在標籤某一行的旁邊，或兩行標籤的中間旁邊。"""
    middle = (label.box[1] + label.box[3]) / 2
    return any(same_row(part, line) for part in label.parts) or line.bbox[1] <= middle <= line.bbox[3]


def _without_table(label: _Label, kind: str, values: list[Line], others: list[Line], heading: Line | None,
                   limit: int, reading: Reading) -> list[Box]:
    x0, y0, x1, y1 = label.box
    tall, margin = label.tall, max(label.tall // 4, 1)
    if not values and heading:  # 一列標題，值在下方
        below = [line for line in others if 0 <= line.bbox[1] - y1 <= 2.5 * tall
                 and min(x1, line.bbox[2]) - max(x0, line.bbox[0]) >= 0.3 * (x1 - x0)]
        if below:
            value = min(below, key=lambda line: line.bbox[1])
            if is_label(value.text) or is_checked(kind, value.text):
                return []
            return [_grown(value.bbox, margin, reading)]
    end = min(x1 + REACH * tall, limit - margin, reading.width)
    if heading and not values and end - x1 < ROOM * tall:
        return []
    boxes = [value.bbox for value in values if value.bbox[0] < end]
    return [(x1, max(0, min([y0, *(b[1] for b in boxes)]) - margin),
             min(max([end, *(b[2] + margin for b in boxes)]), max(limit, x1)),
             min(reading.height, max([y1, *(b[3] for b in boxes)]) + margin))]


def _under(label: _Label, kind: str, right: int, others: list[Line], lines: Rulings) -> list[Box]:
    """標題下方欄中的格子，到下一個標籤或表格結束為止：第一格不論內容都算，之後的格子在其中或旁邊讀到東西
    才算，讓表單的空列保留。"""
    x0, y0, _, y1 = label.box
    walls = _runs(lines.vertical[y0:y1, :x0].mean(axis=0) >= SPAN, 0)
    if not walls:
        return []
    left = walls[-1][1]
    floors = _runs(lines.horizontal[y1:, left:min(right, left + ROOM * label.tall)].mean(axis=1) >= SPAN, y1)
    out: list[Box] = []
    for n, ((_, top), (bottom, _)) in enumerate(zip(floors, floors[1:])):
        # 頁面不完全端正時，牆會逐列偏移，所以每道牆都往下追蹤
        sides = _wall_near(lines, left, top, bottom, label.tall), _wall_near(lines, right, top, bottom, label.tall)
        if sides[0] is None or sides[1] is None or (n == 0 and bottom - top > 3 * TALL * label.tall):
            break  # 欄在這裡結束
        left, right = sides[0][1], sides[1][0]
        row = [line for line in others if top <= (line.bbox[1] + line.bbox[3]) / 2 < bottom]
        held = [line for line in row if left <= (line.bbox[0] + line.bbox[2]) / 2 < right]
        if any(is_label(line.text) or open_kinds(line.text) for line in held):
            break
        if (n == 0 or row) and not any(is_checked(kind, line.text) for line in held):
            out.append((left, top, right, bottom))
    return out


def _wall_near(lines: Rulings, x: int, top: int, bottom: int, tall: int) -> Span | None:
    """`top` 到 `bottom` 這一列中最接近 `x` 的牆，距離不超過半個行高。"""
    first = max(x - tall // 2, 0)
    walls = _runs(lines.vertical[top:bottom, first:x + tall // 2 + 1].mean(axis=0) >= SPAN, first)
    return min(walls, key=lambda wall: abs((wall[0] + wall[1]) / 2 - x), default=None)


def _cell(span: Span, y0: int, y1: int, tall: int, lines: Rulings, values: list[Line]) -> Box:
    """`span` 範圍內儲存格的內部。頁面不完全端正時，在兩端找它的線並取較內側者，但絕不切進該處讀到的
    文字行。"""
    left, right = span
    ends = [(left, min(left + ROOM * tall, right)), (max(right - ROOM * tall, left), right)]
    first = max(y0 - TALL * tall, 0)
    tops = [b for a0, a1 in ends for _, b in _runs(_ruled_rows(lines, first, y0, a0, a1), first)[-1:]]
    floors = [a for a0, a1 in ends for a, _ in _runs(_ruled_rows(lines, y1, y1 + TALL * tall, a0, a1), y1)[:1]]
    top = max(tops) if tops else max(y0 - tall // 2, 0)
    bottom = min(floors) if floors else min(y1 + tall // 2, lines.vertical.shape[0])
    inside = [line.bbox for line in values if left <= (line.bbox[0] + line.bbox[2]) / 2 < right
              and line.bbox[3] - line.bbox[1] <= TALL * tall]  # 更高的不是值：是橫跨整列的印章
    return (min([left, *(b[0] for b in inside)]), min([top, *(b[1] for b in inside)]),
            max([right, *(b[2] for b in inside)]), max([bottom, *(b[3] for b in inside)]))


def _ruled_rows(lines: Rulings, y0: int, y1: int, x0: int, x1: int) -> Mask:
    band = lines.horizontal[y0:y1, x0:x1]
    return band.mean(axis=1) >= SPAN if band.size else np.zeros(0, dtype=bool)


def _runs(flags: Mask, offset: int) -> list[Span]:
    """每一段連續為真的（起, 迄）。"""
    edges = np.flatnonzero(np.diff(np.concatenate(([False], flags, [False])).astype(np.int8)))
    return [(int(a) + offset, int(b) + offset) for a, b in zip(edges[::2], edges[1::2])]


def _grown(box: Box, margin: int, reading: Reading) -> Box:
    x0, y0, x1, y1 = box
    return max(0, x0 - margin), max(0, y0 - margin), min(reading.width, x1 + margin), min(reading.height, y1 + margin)
