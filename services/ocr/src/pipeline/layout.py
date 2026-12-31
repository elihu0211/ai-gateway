"""偵測到的行的閱讀順序。"""
from __future__ import annotations

import statistics
from bisect import bisect_right
from collections.abc import Sequence
from itertools import groupby

import numpy as np

# 逐欄讀一頁需要的條件。逐欄讀時表格或表單會散掉，因此只有明顯是並排的連續文字才當作欄；其他一律逐列讀
MIN_LINES = 3  # 每欄的
MIN_CHARS = 10  # 各欄中位行的；表單或表格的標籤與儲存格更短
MIN_FILL = 0.75  # 欄寬比例，以中位行計
MIN_BALANCE = 0.6  # 最窄欄與最寬欄之比；邊註或值旁的標籤更窄
MAX_SPACE = 2.2  # 中位行之下的行高數；PP-OCR 在雙倍行距給 2，寬鬆表格為 2.4 以上
Box = tuple[float, float, float, float]
UNDER = 0.5  # 上下兩行中較短者寬度的比例：超過即不再屬於同一列
WIDE = 0.6  # 佔文字這麼多的行橫跨各欄

# 要在一張圖上看出兩份並排文件（掃描器上兩頁或兩張收據）需要什麼：一條從上到下沒有任何東西穿越的直帶，且列不延伸到另一
# 側。表單或表格的列則會延伸，不論間隙多寬
STRIP = 1.2  # 直帶最小寬度，以行高計
MARGINS = 3  # 連續文字欄旁：比此值窄的直帶只是分開頁面的欄
LEAST = 4  # 各自的行數，且與另一側齊平
NARROWEST = 0.35  # 窄者與寬者之比：頁旁的邊註更窄
SHARED = 0.5  # 較矮者高度的比例，另一者站在其旁
IN_ROW = 0.15  # 行高比例，同一列兩行中線之間
MATCHED = 0.4  # 依機率找不到對應的行中，仍在列中找到對應的比例：表單或表格
CENTRED = 0.5  # 同上，適用於單行儲存格可站在兩行中間旁的情況
RUNNING = 0.75  # 各自字元中位於滿行的比例：跨頁版面的兩頁，列很可能對得上
COLUMN = 0.5  # 同上，適用於窄於 MARGINS 的直帶旁的欄


def is_column(line: dict) -> bool:
    """直書欄：高，且超過一個字元（單一窄字形也會高）。"""
    x0, y0, x1, y1 = line["bbox"]
    return y1 - y0 > 1.5 * (x1 - x0) and len(line["text"]) > 1


def _middle(line: dict) -> float:
    return (line["bbox"][1] + line["bbox"][3]) / 2


def _beside(line: dict, other: dict) -> bool:
    """不是上下排列：靠得近或傾斜的行，其框會伸入彼此。"""
    (a, _, b, _), (c, _, d, _) = line["bbox"], other["bbox"]
    return min(b, d) - max(a, c) <= UNDER * min(b - a, d - c)


def _rows(lines: list[dict]) -> list[dict]:
    """列由上至下，列內由左至右。"""
    rows: list[list[dict]] = []
    for line in sorted(lines, key=_middle):
        if rows and rows[-1][0]["bbox"][1] <= _middle(line) <= rows[-1][0]["bbox"][3] and all(
                _beside(line, other) for other in rows[-1]):
            rows[-1].append(line)
        else:
            rows.append([line])
    return [line for row in rows for line in sorted(row, key=lambda line: line["bbox"][0])]


def _gutters(lines: list[dict]) -> list[float]:
    """幾乎沒有行穿越、兩側都有文字的垂直直帶中點。"""
    if not lines:
        return []
    left, right = min(line["bbox"][0] for line in lines), max(line["bbox"][2] for line in lines)
    narrow = [line["bbox"] for line in lines if line["bbox"][2] - line["bbox"][0] <= WIDE * (right - left)]
    crossing = len(narrow) // 8  # 置中標題或頁碼可能擋在路上
    starts, ends = sorted(box[0] for box in narrow), sorted(box[2] for box in narrow)
    edges = sorted({*starts, *ends})
    gutters: list[float] = []
    start, text_before = None, False
    for a, b in zip(edges, edges[1:]):
        if bisect_right(starts, a) - bisect_right(ends, a) > crossing:  # 從 a 到 b 的行
            if start is not None:
                gutters.append((start + a) / 2)
                start = None
            text_before = True
        elif text_before and start is None:
            start = a
    return gutters


def _close_set(column: list[dict]) -> bool:
    """其行是否像段落的行一樣彼此接續？"""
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


def _is_body(line: dict) -> bool:
    return len(line["text"].strip()) >= MIN_CHARS


def _mostly_vertical(lines: list[dict]) -> bool:
    return sum(len(line["text"]) for line in lines if is_column(line)) * 2 > sum(len(line["text"]) for line in lines)


def reading_order(lines: list[dict]) -> list[dict]:
    """多為直書欄：由右至左。否則列由上至下、列內由左至右；但版面分欄時，在橫跨各欄的行之間逐欄讀。

    欄界與是否並排只看成段文字的長行（至少 MIN_CHARS 字）：表格儲存格與圖表刻度之間的空隙不是欄界，否則頁面角落的一張表就讓
    整頁的內文逐列交錯。短行依位置歸欄。計數的是字元而非行：直書旁偵測器常把標點各自找成行，數量比欄還多。"""
    if _mostly_vertical(lines):
        return sorted(lines, key=lambda line: -line["bbox"][0])
    body = [line for line in lines if _is_body(line)]
    gutters = _gutters(body)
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
        if not across and _set_side_by_side([[line for line in column if _is_body(line)] for column in columns]):
            ordered += [line for column in columns for line in _rows(column)]
        else:
            ordered += _rows(stretch)
    return ordered


def _slope(lines: list[dict]) -> float:
    """行向右每像素下降多少：依長度取中位數，因為短行幾乎沒有角度。"""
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
    """頁面扶平後每行中點在頁面上的高度。拍攝的頁面頭部與尾部的傾斜可能相反，因此依行長擬合傾斜。"""
    middles = np.array([[(line["bbox"][0] + line["bbox"][2]) / 2, _middle(line)] for line in lines])
    leans = np.array([(y, float(right[1] - left[1]) / width, width) for line, (_, y) in zip(lines, middles)
                      if "polygon" in line and not is_column(line) and len(line["text"]) > 1
                      for left, right in [line["polygon"][:2]] if (width := float(right[0] - left[0])) > 0])
    if len(leans) < 2 * LEAST:
        return [float(y) for _, y in middles]
    down, lean, weight = leans.T
    centre, spread = down.mean(), max(float(np.ptp(down)), 1.0)
    level = np.array([0.0, float(np.median(lean))])
    for _ in range(3):  # 每次排除離群的行
        off = np.abs(lean - np.polyval(level, (down - centre) / spread))
        kept = off <= max(3 * float(np.median(off)), 0.002)
        level = np.polyfit((down - centre)[kept] / spread, lean[kept], 1, w=np.sqrt(weight[kept]))
    across, height = middles.T
    return (height - np.polyval(level, (height - centre) / spread) * (across - across.mean())).tolist()


def _between(rows: list[float], close: float) -> list[float]:
    """單行儲存格旁是兩行儲存格時，對齊其中點。"""
    return [(row + under) / 2 for row, under in zip(rows, rows[1:]) if under - row <= close]


def _matched(rows: list[float], others: list[float], near: float) -> float:
    """有多少列延續到其他列之中：全部為 1，僅如機率所預期則為 0。"""
    low, high = others[0] - near, others[-1] + near
    level = [row for row in rows if low <= row <= high]
    if len(level) < LEAST:
        return 1.0  # 太少無法判斷
    covered = reach = 0.0
    for other in others:
        covered += other + near - max(reach, other - near) if covered else 2 * near
        reach = other + near
    chance = min(covered / (high - low), 0.95)
    found = sum(any(abs(row - other) <= near for other in others) for row in level) / len(level)
    return (found - chance) / (1 - chance)


def _runs_on(lines: list[dict], width: float, share: float) -> bool:
    """不管中間夾了多少短行、圖說與數字，它是連續文字嗎？`share` 為滿行中的比例。"""
    full = sum(len(line["text"]) for line in lines
               if len(line["text"].strip()) >= MIN_CHARS and line["bbox"][2] - line["bbox"][0] >= MIN_FILL * width)
    return len(lines) >= 2 * LEAST and full >= share * sum(len(line["text"]) for line in lines) and _close_set(lines)


def _apart(halves: list[list[dict]], heights: list[list[float]], strip: float, line: float) -> float | None:
    """直帶兩側的行是兩份文件嗎？回傳有多少列延伸到另一側，越少越確定；是同一份時為 None。`heights` 是各半的行高，`line` 是
    一行的行高。"""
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
    if upright:  # 直書沒有列；其兩頁由右至左讀，不需分開
        return matched if upright == 1 else None
    fewer, more = sorted((left, right), key=len)
    centred = _matched(fewer, sorted(more + _between(more, 2 * line)), near)
    if matched < MATCHED and centred < CENTRED:
        return matched
    spread = min(widths) >= MIN_BALANCE * max(widths) and all(
        _runs_on(half, width, RUNNING) for half, width in zip(halves, widths))
    return matched if spread else None


def _parting(lines: list[dict], tables: Sequence[Sequence[Box]]) -> float | None:
    """一份文件結束、旁邊另一份開始之處；只有一份的頁面為 None。"""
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
            if all(sides):  # 單一格線表格可獨占一頁
                matched = _apart([[line for line, _ in side] for side in sides], [[at for _, at in side] for side in sides],
                                 start - end, height)
                if matched is not None:
                    found.append((matched, (start + end) / 2))
        end = max(end, finish)
    return min(found)[1] if found else None


def _with_tables(lines: list[dict], tables: Sequence[Sequence[Box]]) -> list[dict]:
    """同 reading_order()，但格線表格逐格、逐列讀取，使多行的儲存格保持完整。旁邊有其他文字齊高的表格，或頁面的行對不上其儲
    存格時，如頁面其他部分一樣逐列讀。"""
    if not lines:  # 有格線、卻沒有任何一行讀得出字的頁面
        return []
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
        # 上緣彼此相距不到半行的儲存格起於同一列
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
    """向上延伸的行。第一行在最左；其上最低的片段在前。"""
    return sorted(lines, key=lambda line: (line["bbox"][0], -line["bbox"][3]))


def _level(lines: list[dict]) -> list[dict]:
    """單張紙各行的閱讀順序，它可能有自己的角度：頁面以單一角度扶正，一度就足以打亂寬紙張的列。"""
    slope = _slope(lines)
    levelled = []
    for at, line in enumerate(lines):
        box = line["bbox"]
        lows = [float(y) - slope * float(x) for x, y in line.get("polygon", ((box[0], box[1]), (box[2], box[3])))]
        levelled.append({"text": line["text"], "bbox": [box[0], min(lows), box[2], max(lows)], "at": at})
    return [lines[line["at"]] for line in reading_order(levelled)]


def _beside_another(lines: list[dict], tables: Sequence[Sequence[Box]]) -> float | None:
    """可能有紙張壓在上面的頁面的 _parting()：直帶兩側有字的頁面，在去除壓在上面的東西後也必須能在此分開，否則放在帳單上的
    收據會把帳單分開。"""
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
    """整張影像的閱讀順序：並排的文件依次讀，左者先；各文件逐張紙讀，最下層先；每張紙上橫躺的行在其他行之後；最後是便利貼。
    沒有以上任何情況的頁面就是一次 reading_order()，其格線表格各儲存格以框 [x0, y0, x1, y1] 表示，逐格讀取。"""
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
