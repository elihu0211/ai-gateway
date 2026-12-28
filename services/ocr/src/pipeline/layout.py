"""Reading order of detected lines."""
from __future__ import annotations

import statistics
from bisect import bisect_right
from collections.abc import Sequence
from itertools import groupby

# What it takes to read a page column by column. Read that way, a table or a form comes apart, so only what is
# clearly running text set side by side is taken for columns; anything else is read row by row
MIN_LINES = 3  # in each column
MIN_CHARS = 10  # of the median line of each; the labels and cells of a form or a table are shorter
MIN_FILL = 0.75  # of the width of its column, taken by the median line
MIN_BALANCE = 0.6  # the narrowest column against the widest; a margin note or a label beside its value is narrower
MAX_SPACE = 2.2  # under the median line, in line heights; PP-OCR gives 2 at double spacing, a roomy table 2.4 up
Box = tuple[float, float, float, float]
UNDER = 0.5  # of the width of the shorter line above or below the other: they are no longer in one row
WIDE = 0.6  # a line that takes this much of the text runs across the columns


def is_column(line: dict) -> bool:
    """A column of vertical text: tall, and more than one character (a single narrow glyph is tall too)."""
    x0, y0, x1, y1 = line["bbox"]
    return y1 - y0 > 1.5 * (x1 - x0) and len(line["text"]) > 1


def _middle(line: dict) -> float:
    return (line["bbox"][1] + line["bbox"][3]) / 2


def _beside(line: dict, other: dict) -> bool:
    """Not one under the other: of lines that stand close or run aslant, the boxes reach into each other's."""
    (a, _, b, _), (c, _, d, _) = line["bbox"], other["bbox"]
    return min(b, d) - max(a, c) <= UNDER * min(b - a, d - c)


def _rows(lines: list[dict]) -> list[dict]:
    """Rows top to bottom, left to right within a row."""
    rows: list[list[dict]] = []
    for line in sorted(lines, key=_middle):
        if rows and rows[-1][0]["bbox"][1] <= _middle(line) <= rows[-1][0]["bbox"][3] and all(
                _beside(line, other) for other in rows[-1]):
            rows[-1].append(line)
        else:
            rows.append([line])
    return [line for row in rows for line in sorted(row, key=lambda line: line["bbox"][0])]


def _gutters(lines: list[dict]) -> list[float]:
    """The middles of the upright strips that hardly a line crosses, with text on both sides of them."""
    if not lines:
        return []
    left, right = min(line["bbox"][0] for line in lines), max(line["bbox"][2] for line in lines)
    narrow = [line["bbox"] for line in lines if line["bbox"][2] - line["bbox"][0] <= WIDE * (right - left)]
    crossing = len(narrow) // 8  # a centred heading or a page number may stand in the way
    starts, ends = sorted(box[0] for box in narrow), sorted(box[2] for box in narrow)
    edges = sorted({*starts, *ends})
    gutters: list[float] = []
    start, text_before = None, False
    for a, b in zip(edges, edges[1:]):
        if bisect_right(starts, a) - bisect_right(ends, a) > crossing:  # the lines that reach from a to b
            if start is not None:
                gutters.append((start + a) / 2)
                start = None
            text_before = True
        elif text_before and start is None:
            start = a
    return gutters


def _close_set(column: list[dict]) -> bool:
    """Do its lines follow one another as the lines of a paragraph do?"""
    boxes = [line["bbox"] for line in sorted(column, key=_middle)]
    space = statistics.median(lower[1] - upper[3] for upper, lower in zip(boxes, boxes[1:]))
    return space <= MAX_SPACE * statistics.median(box[3] - box[1] for box in boxes)


def _set_side_by_side(columns: list[list[dict]]) -> bool:
    if any(len(column) < MIN_LINES for column in columns):
        return False
    widths = [max(line["bbox"][2] for line in column) - min(line["bbox"][0] for line in column) for column in columns]
    return min(widths) >= MIN_BALANCE * max(widths) and all(
        _close_set(column)
        and statistics.median(len(line["text"].strip()) for line in column) >= MIN_CHARS
        and statistics.median(line["bbox"][2] - line["bbox"][0] for line in column) >= MIN_FILL * width
        for column, width in zip(columns, widths))


def _mostly_vertical(lines: list[dict]) -> bool:
    return sum(len(line["text"]) for line in lines if is_column(line)) * 2 > sum(len(line["text"]) for line in lines)


def reading_order(lines: list[dict]) -> list[dict]:
    """Mostly columns of vertical text: right to left. Otherwise rows top to bottom, left to right within a row;
    but where the page is set in columns, one column after the other, between the lines that run across them.

    Characters are counted, not lines: beside vertical text the detector often finds the punctuation marks as lines
    of their own, more of them than there are columns."""
    if _mostly_vertical(lines):
        return sorted(lines, key=lambda line: -line["bbox"][0])
    gutters = _gutters(lines)
    if not gutters:
        return _rows(lines)

    def crosses(line: dict) -> bool:
        return any(line["bbox"][0] < gutter < line["bbox"][2] for gutter in gutters)

    ordered: list[dict] = []
    for across, part in groupby(sorted(lines, key=_middle), key=crosses):
        stretch = list(part)
        columns: list[list[dict]] = [[] for _ in range(len(gutters) + 1)]
        if not across:
            for line in stretch:
                columns[sum(gutter < (line["bbox"][0] + line["bbox"][2]) / 2 for gutter in gutters)].append(line)
        if not across and _set_side_by_side(columns):
            ordered += [line for column in columns for line in _rows(column)]
        else:
            ordered += _rows(stretch)
    return ordered


def _with_tables(lines: list[dict], tables: Sequence[Sequence[Box]]) -> list[dict]:
    """reading_order(), but a ruled table is read cell by cell, row by row, so that a cell of several lines stays in one
    piece. A table with other text level with it, or cells that the lines of the page do not fit, is read as the rest
    of the page is: row by row."""
    if not tables or _mostly_vertical(lines):
        return reading_order(lines)
    held: list[list[list[dict]]] = [[[] for _ in table] for table in tables]
    rest = []
    for line in lines:
        x, y = (line["bbox"][0] + line["bbox"][2]) / 2, _middle(line)
        for table, cells in zip(tables, held):
            at = next((at for at, c in enumerate(table) if c[0] <= x <= c[2] and c[1] <= y <= c[3]), None)
            if at is not None:
                cells[at].append(line)
                break
        else:
            rest.append(line)
    blocks = []
    for table, cells in zip(tables, held):
        top, bottom = min(c[1] for c in table), max(c[3] for c in table)
        if any(top < _middle(line) < bottom for line in rest):
            rest += [line for cell in cells for line in cell]
            continue
        # cells whose upper edges are within half a line of one another begin in the same row
        height = statistics.median(line["bbox"][3] - line["bbox"][1] for line in lines)
        rows: list[list[int]] = []
        for at in sorted(range(len(table)), key=lambda at: table[at][1]):
            if rows and table[at][1] - table[rows[-1][-1]][1] <= height / 2:
                rows[-1].append(at)
            else:
                rows.append([at])
        inner = [line for row in rows for at in sorted(row, key=lambda at: table[at][0])
                 for line in reading_order(cells[at])]
        blocks.append((top, min(c[0] for c in table), inner))
    ordered = reading_order(rest)
    places = [(next((at for at, line in enumerate(ordered) if _middle(line) > top), len(ordered)), top, left, inner)
              for top, left, inner in blocks]
    for at, _, _, inner in sorted(places, key=lambda place: place[:3], reverse=True):
        ordered[at:at] = inner
    return ordered


def _run_up(lines: list[dict]) -> list[dict]:
    """Lines that run up the page. Their first line is the one furthest left; on it, the lowest piece comes first."""
    return sorted(lines, key=lambda line: (line["bbox"][0], -line["bbox"][3]))


def _level(lines: list[dict]) -> list[dict]:
    """The reading order of the lines of one sheet, which may lie at an angle of its own: the page was straightened by
    one angle, and a degree is enough to break up the rows of a wide sheet."""
    slopes = sorted((float(right[1] - left[1]) / width, width)
                    for line in lines if "polygon" in line and not is_column(line) and len(line["text"]) > 1
                    for left, right in [line["polygon"][:2]] if (width := float(right[0] - left[0])) > 0)
    slope, half = 0.0, sum(width for _, width in slopes) / 2
    for slope, width in slopes:  # the median, by length: a short line has hardly an angle
        half -= width
        if half <= 0:
            break
    levelled = []
    for at, line in enumerate(lines):
        box = line["bbox"]
        lows = [float(y) - slope * float(x) for x, y in line.get("polygon", ((box[0], box[1]), (box[2], box[3])))]
        levelled.append({"text": line["text"], "bbox": [box[0], min(lows), box[2], max(lows)], "at": at})
    return [lines[line["at"]] for line in reading_order(levelled)]


def page_order(lines: list[dict], tables: Sequence[Sequence[Box]] = ()) -> list[dict]:
    """The reading order of a whole page: sheet by sheet, the lowest one first; on each the lines that lie on their side
    after the others; and at the end the sticky notes. A page with none of these is one reading_order(), with its ruled
    tables, the cells of each as boxes [x0, y0, x1, y1], read cell by cell."""
    if not any(line.get("upward") or line.get("note") or line.get("sheet") for line in lines):
        return _with_tables(lines, tables)
    parts: dict[tuple[int, int], list[dict]] = {}
    for line in lines:
        parts.setdefault((line.get("note", 0), 0 if line.get("note") else line.get("sheet", 1)), []).append(line)
    ordered: list[dict] = []
    for _, part in sorted(parts.items(), key=lambda item: item[0]):
        ordered += _level([line for line in part if not line.get("upward")])
        ordered += _run_up([line for line in part if line.get("upward")])
    return ordered
