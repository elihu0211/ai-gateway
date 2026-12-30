"""How the lines of a reading stand on the page."""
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


BOXES = 6  # a number written one character a box has at least this many characters
# what stands in the boxes, and what is read there for it: the sides of a box, and a 4 that is open at the top
BOXED = re.compile(r"[A-Za-z0-9+↑|\s]+|[^\u3040-\u9fff\s]")
MARKS = re.compile(r"[A-Za-z0-9]+|[^A-Za-z0-9\s]")


def in_one_line(lines: Sequence[Line]) -> tuple[Line, ...]:
    """The lines of a page, with a number that a form wants one digit a box as one line again: it is read as a line
    for each box or for a few of them, with spaces, and no rule knows a digit by itself. They are letters and digits of
    about one size, side by side, no further apart than a box that was not read, and most stand alone, which tells them from a
    row of small numbers."""
    def tall(line: Line) -> int:
        return line.bbox[3] - line.bbox[1]

    def follows(line: Line, last: Line) -> bool:
        # on a tilted page the boxes of two pieces overlap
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
    whole: dict[int, Line] = {}  # by the first of its lines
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


def next_line(line: Line, lines: Sequence[Line]) -> Line | None:
    """The line that the text of this one goes on in: right under it, beginning where it does or before it by the two
    characters a first line is indented, and not longer than it, because a line is only broken where it is full."""
    x0, y0, x1, y1 = line.bbox
    tall = y1 - y0
    under = [other for other in lines if other is not line and not runs_up_or_down(other)
             and 0.6 * tall <= other.bbox[1] - y0 <= 3 * tall and other.bbox[1] - y1 <= 1.5 * tall
             and -2.5 * tall <= other.bbox[0] - x0 <= tall and other.bbox[2] <= x1 + tall and other.bbox[2] > x0]
    return min(under, key=lambda other: other.bbox[1], default=None)


def size_of(polygon: Polygon) -> float:
    """The longer side of a character's box: its height, whichever way it is turned."""
    return max(math.dist(polygon[0], polygon[1]), math.dist(polygon[1], polygon[2]))


def runs_up_or_down(line: Line) -> bool:
    """Does the text of this line run along the y axis of the image? From its first character to its last. A line
    with no character boxes (apple-vision) is judged by its shape: a line of several characters that is taller
    than it is wide."""
    if not line.chars:
        x0, y0, x1, y1 = line.bbox
        return len(line.text) > 1 and y1 - y0 > x1 - x0

    def centre(polygon: Polygon) -> tuple[float, float]:
        return sum(p[0] for p in polygon) / len(polygon), sum(p[1] for p in polygon) / len(polygon)

    (x0, y0), (x1, y1) = centre(line.chars[0].polygon), centre(line.chars[-1].polygon)
    return abs(y1 - y0) > abs(x1 - x0)


def same_row(a: Line, b: Line) -> bool:
    """Whether two horizontal lines stand side by side: they share at least half of the height of the shorter."""
    overlap = min(a.bbox[3], b.bbox[3]) - max(a.bbox[1], b.bbox[1])
    return overlap >= 0.5 * min(a.bbox[3] - a.bbox[1], b.bbox[3] - b.bbox[1])
