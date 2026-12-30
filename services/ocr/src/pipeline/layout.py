"""Reading order of detected lines."""
from __future__ import annotations

import statistics
from bisect import bisect_right
from collections.abc import Sequence
from itertools import groupby

import numpy as np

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

# What it takes to see two documents side by side on one image, two pages on a scanner or two receipts: a strip from top to
# bottom that nothing crosses, and rows that do not go on beyond it. Those of a form or a table do, however wide its gap
STRIP = 1.2  # the least width of the strip, in line heights
MARGINS = 3  # beside a column of running text: one narrower than this parts the columns of a page
LEAST = 4  # lines of each, level with the other
NARROWEST = 0.35  # the narrower against the wider: beside a page a margin note is narrower
SHARED = 0.5  # of the height of the lower one, which the other stands beside
IN_ROW = 0.15  # of a line height, between the middles of two lines in one row
MATCHED = 0.4  # of the lines that by chance would find none, find one in their row: a form or a table
CENTRED = 0.5  # the same where a cell of one line may stand beside the middle of two
RUNNING = 0.75  # of the characters of each stand in full lines: the pages of a spread, whose rows may well match
COLUMN = 0.5  # the same of a column beside a strip narrower than MARGINS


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


def _slope(lines: list[dict]) -> float:
    """How far the lines run down per pixel to the right: the median, by length, for a short line has hardly an angle."""
    slopes = sorted((float(right[1] - left[1]) / width, width)
                    for line in lines if "polygon" in line and not is_column(line) and len(line["text"]) > 1
                    for left, right in [line["polygon"][:2]] if (width := float(right[0] - left[0])) > 0)
    slope, half = 0.0, sum(width for _, width in slopes) / 2
    for slope, width in slopes:
        half -= width
        if half <= 0:
            break
    return slope


def _heights(lines: list[dict]) -> list[float]:
    """How high on the page the middle of each line lies, once the page is level. A photographed page leans one way at its
    head and another at its foot, so the lean is fitted to the lines, by length."""
    middles = np.array([[(line["bbox"][0] + line["bbox"][2]) / 2, _middle(line)] for line in lines])
    leans = np.array([(y, float(right[1] - left[1]) / width, width) for line, (_, y) in zip(lines, middles)
                      if "polygon" in line and not is_column(line) and len(line["text"]) > 1
                      for left, right in [line["polygon"][:2]] if (width := float(right[0] - left[0])) > 0])
    if len(leans) < 2 * LEAST:
        return [float(y) for _, y in middles]
    down, lean, weight = leans.T
    centre, spread = down.mean(), max(float(np.ptp(down)), 1.0)
    level = np.array([0.0, float(np.median(lean))])
    for _ in range(3):  # each time without the lines that lie apart from the rest
        off = np.abs(lean - np.polyval(level, (down - centre) / spread))
        kept = off <= max(3 * float(np.median(off)), 0.002)
        level = np.polyfit((down - centre)[kept] / spread, lean[kept], 1, w=np.sqrt(weight[kept]))
    across, height = middles.T
    return (height - np.polyval(level, (height - centre) / spread) * (across - across.mean())).tolist()


def _between(rows: list[float], close: float) -> list[float]:
    """Where a cell of one line stands beside cells of two, set to their middle."""
    return [(row + under) / 2 for row, under in zip(rows, rows[1:]) if under - row <= close]


def _matched(rows: list[float], others: list[float], near: float) -> float:
    """How many of the rows go on among the others: 1 for all of them, 0 for as many as would by chance."""
    low, high = others[0] - near, others[-1] + near
    level = [row for row in rows if low <= row <= high]
    if len(level) < LEAST:
        return 1.0  # too few to tell
    covered = reach = 0.0
    for other in others:
        covered += other + near - max(reach, other - near) if covered else 2 * near
        reach = other + near
    chance = min(covered / (high - low), 0.95)
    found = sum(any(abs(row - other) <= near for other in others) for row in level) / len(level)
    return (found - chance) / (1 - chance)


def _runs_on(lines: list[dict], width: float, share: float) -> bool:
    """Is it running text, whatever short lines, captions and numbers stand between? `share` of it in full lines."""
    full = sum(len(line["text"]) for line in lines
               if len(line["text"].strip()) >= MIN_CHARS and line["bbox"][2] - line["bbox"][0] >= MIN_FILL * width)
    return len(lines) >= 2 * LEAST and full >= share * sum(len(line["text"]) for line in lines) and _close_set(lines)


def _apart(halves: list[list[dict]], heights: list[list[float]], strip: float, line: float) -> float | None:
    """Are the lines on the two sides of a strip two documents? How many rows go on beyond it, the fewer the surer; None
    when they are one. `heights` are those of the lines of each half, `line` that of a line."""
    widths = [max(line["bbox"][2] for line in half) - min(line["bbox"][0] for line in half) for half in halves]
    left, right = map(sorted, heights)
    shared = min(left[-1], right[-1]) - max(left[0], right[0])
    if (min(map(len, halves)) < LEAST or min(widths) < NARROWEST * max(widths)
            or shared < SHARED * min(left[-1] - left[0], right[-1] - right[0])):
        return None
    if strip < MARGINS * line and any(_runs_on(half, width, COLUMN) for half, width in zip(halves, widths)):
        return None
    pairs, near = ((left, right), (right, left)), IN_ROW * line
    matched = max(_matched(rows, others, near) for rows, others in pairs)
    upright = sum(map(_mostly_vertical, halves))
    if upright:  # vertical writing has no rows; two pages of it are read from right to left without being parted
        return matched if upright == 1 else None
    fewer, more = sorted((left, right), key=len)
    centred = _matched(fewer, sorted(more + _between(more, 2 * line)), near)
    if matched < MATCHED and centred < CENTRED:
        return matched
    spread = min(widths) >= MIN_BALANCE * max(widths) and all(
        _runs_on(half, width, RUNNING) for half, width in zip(halves, widths))
    return matched if spread else None


def _parting(lines: list[dict], tables: Sequence[Sequence[Box]]) -> float | None:
    """Where one document ends and another begins beside it; None on a page that holds one."""
    if len(lines) < 2 * LEAST:
        return None
    spans = sorted([(line["bbox"][0], line["bbox"][2]) for line in lines]
                   + [(min(cell[0] for cell in table), max(cell[2] for cell in table)) for table in tables])
    height = statistics.median(min(line["bbox"][2] - line["bbox"][0], line["bbox"][3] - line["bbox"][1]) for line in lines)
    placed, end = list(zip(lines, _heights(lines))), spans[0][1]
    found: list[tuple[float, float]] = []
    for start, finish in spans:
        if start - end >= STRIP * height:
            sides = [[item for item in placed if (item[0]["bbox"][0] >= start) == after] for after in (False, True)]
            if all(sides):  # a ruled table may stand alone on one
                matched = _apart([[line for line, _ in side] for side in sides], [[at for _, at in side] for side in sides],
                                 start - end, height)
                if matched is not None:
                    found.append((matched, (start + end) / 2))
        end = max(end, finish)
    return min(found)[1] if found else None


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
    slope = _slope(lines)
    levelled = []
    for at, line in enumerate(lines):
        box = line["bbox"]
        lows = [float(y) - slope * float(x) for x, y in line.get("polygon", ((box[0], box[1]), (box[2], box[3])))]
        levelled.append({"text": line["text"], "bbox": [box[0], min(lows), box[2], max(lows)], "at": at})
    return [lines[line["at"]] for line in reading_order(levelled)]


def _beside_another(lines: list[dict], tables: Sequence[Sequence[Box]]) -> float | None:
    """_parting() of a page on which sheets may lie: one that has writing on both sides of the strip has to come apart
    there without what lies on it, or a receipt laid on a bill would part the bill."""
    flat = [line for line in lines if not (line.get("upward") or line.get("note"))]
    at = _parting(flat, tables)
    sheets: dict[int, list[dict]] = {}
    for line in flat:
        sheets.setdefault(line.get("sheet", 1), []).append(line)
    if at is None or len(sheets) == 1:
        return at
    both = [sheet for sheet in sheets.values() if len({line["bbox"][0] > at for line in sheet}) == 2]
    return at if all(_parting(sheet, tables) is not None for sheet in both) else None


def page_order(lines: list[dict], tables: Sequence[Sequence[Box]] = ()) -> list[dict]:
    """The reading order of a whole image: of documents that lie side by side one after the other, the left one first;
    of each, sheet by sheet, the lowest one first; on each the lines that lie on their side after the others; and at the
    end the sticky notes. A page with none of these is one reading_order(), with its ruled tables, the cells of each as
    boxes [x0, y0, x1, y1], read cell by cell."""
    at = _beside_another(lines, tables)
    if at is not None:
        return [line for after in (False, True) for line in page_order(
            [line for line in lines if ((line["bbox"][0] + line["bbox"][2]) / 2 > at) == after],
            [table for table in tables if (table[0][0] > at) == after])]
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
