"""讀取結果的各行在頁面上如何排列。"""
from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Sequence
from dataclasses import replace
from statistics import median
from typing import TYPE_CHECKING

from redaction.shapes import Polygon

if TYPE_CHECKING:
    from aigw_client import Line


BOXES = 6  # 一格一字寫出的編號至少有這麼多字元
# 寫在格子裡的內容與讀出的結果：格子的邊，以及上方開口的 4
BOXED = re.compile(r"[A-Za-z0-9+↑|\s]+|[^\u3040-\u9fff\s]")
MARKS = re.compile(r"[A-Za-z0-9]+|[^A-Za-z0-9\s]")


def in_one_line(lines: Sequence[Line]) -> tuple[Line, ...]:
    """頁面的各行；表單要求一格一碼的編號重新合成一行：它被讀成每格一行或幾格一行、夾著空格，而沒有規則認得
    單一數字。它們是大小相近的字母與數字，並排、相距不超過一個沒讀到的格子，而且多數單獨成段，藉此和一列小數字
    區分。"""
    def tall(line: Line) -> int:
        return line.bbox[3] - line.bbox[1]

    def follows(line: Line, last: Line) -> bool:
        # 在傾斜的頁面上，兩段的框會重疊
        return (same_row(last, line) and max(tall(line), tall(last)) <= 2 * min(tall(line), tall(last))
                and -0.6 * tall(last) <= line.bbox[0] - last.bbox[2] <= 2.5 * max(tall(line), tall(last)))

    rows: list[list[Line]] = []
    for line in sorted(lines, key=lambda line: line.bbox[0]):
        if not BOXED.fullmatch(unicodedata.normalize("NFKC", line.text)) or runs_up_or_down(line):
            continue
        row = next((row for row in rows if follows(line, row[-1])), None)
        if row is None:
            rows.append([line])
        else:
            row.append(line)
    whole: dict[int, Line] = {}  # 依其第一行
    gone: set[int] = set()
    for row in rows:
        marks = [mark for line in row for mark in MARKS.findall(unicodedata.normalize("NFKC", line.text))]
        if sum(map(len, marks)) < BOXES or median(map(len, marks)) > 1:
            continue
        x0, y0 = (min(line.bbox[i] for line in row) for i in (0, 1))
        x1, y1 = (max(line.bbox[i] for line in row) for i in (2, 3))
        chars = [char for line in row if line.chars for own, char in zip(line.text, line.chars) if not own.isspace()]
        whole[id(row[0])] = replace(
            row[0], text="".join("".join(line.text.split()) for line in row), bbox=(x0, y0, x1, y1),
            polygon=((x0, y0), (x1, y0), (x1, y1), (x0, y1)), confidence=min(line.confidence for line in row),
            status="review" if any(line.status == "review" for line in row) else row[0].status, marked=None,
            chars=tuple(chars) if all(line.chars for line in row) else None)
        gone |= {id(line) for line in row[1:]}
    return tuple(whole.get(id(line), line) for line in lines if id(line) not in gone)


def without_unplaced(lines: Sequence[Line]) -> tuple[Line, ...]:
    """閘道不知道字元位置的行，每個字元給的都是整行的框。那不是量到的字元框：拿掉，讓這一行照沒有字元框處理。"""
    return tuple(replace(line, chars=None) if line.chars and len(line.chars) > 1
                 and len({char.polygon for char in line.chars}) == 1 else line for line in lines)


def next_line(line: Line, lines: Sequence[Line]) -> Line | None:
    """本行文字接續到的那一行：緊在下方、起點相同或往前兩字（首行縮排），且不比它長，因為只有滿行才換行。"""
    x0, y0, x1, y1 = line.bbox
    tall = y1 - y0
    under = [other for other in lines if other is not line and not runs_up_or_down(other)
             and 0.6 * tall <= other.bbox[1] - y0 <= 3 * tall and other.bbox[1] - y1 <= 1.5 * tall
             and -2.5 * tall <= other.bbox[0] - x0 <= tall and other.bbox[2] <= x1 + tall and other.bbox[2] > x0]
    return min(under, key=lambda other: other.bbox[1], default=None)


def size_of(polygon: Polygon) -> float:
    """字元框的長邊：不論朝向，即它的高度。"""
    return max(math.dist(polygon[0], polygon[1]), math.dist(polygon[1], polygon[2]))


def runs_up_or_down(line: Line) -> bool:
    """此行文字是否沿影像的 y 軸排列？看第一個字元到最後一個。沒有字元框的行（apple-vision）依形狀判斷：
    多字元且高大於寬的行。"""
    if not line.chars:
        x0, y0, x1, y1 = line.bbox
        return len(line.text) > 1 and y1 - y0 > x1 - x0

    def centre(polygon: Polygon) -> tuple[float, float]:
        return sum(p[0] for p in polygon) / len(polygon), sum(p[1] for p in polygon) / len(polygon)

    (x0, y0), (x1, y1) = centre(line.chars[0].polygon), centre(line.chars[-1].polygon)
    return abs(y1 - y0) > abs(x1 - x0)


def same_row(a: Line, b: Line) -> bool:
    """兩條橫行是否並排：它們至少共享較矮者高度的一半。"""
    overlap = min(a.bbox[3], b.bbox[3]) - max(a.bbox[1], b.bbox[1])
    return overlap >= 0.5 * min(a.bbox[3] - a.bbox[1], b.bbox[3] - b.bbox[1])
