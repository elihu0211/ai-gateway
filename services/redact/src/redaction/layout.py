"""How the lines of a reading stand on the page."""
from __future__ import annotations

import math
from typing import TYPE_CHECKING

from redaction.shapes import Polygon

if TYPE_CHECKING:
    from aigw_client import Line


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
