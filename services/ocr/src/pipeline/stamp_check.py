"""呼叫端指名的表單位置是否蓋了章。

位置依標籤找出，如同表單欄位：表格中是標籤本身的格與其旁（或標籤在上時其下）的格；其他處是標籤同列之後或正下方的內容。印
章只算給覆蓋最多的那一處。分辨不出者為 `unknown`，絕不是 `stamped`：缺章卻算蓋章是代價高的錯誤，其餘由人查看。
"""
from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any, Literal, NamedTuple

from pipeline.form_fields import Place, labels_in
from pipeline.labels import WAYS, bare
from pipeline.stamps import Found, shared

Box = Sequence[float]
Status = Literal["stamped", "missing", "unknown"]

LIKE = 0.5  # 較短標籤相對較長者的比例下限：提到標籤的句子不是標籤
WITHIN = 0.7  # 使一行成為印章文字的比例
RIVAL = 0.8  # 相對於印章在某位置覆蓋量：另一處有這麼多時不清楚指哪個
IN_TABLE = 0.3  # 印章位於表格儲存格內的比例；更少則屬於周圍文字
ROW = 0.15  # 印章高度比例：列距相近到此程度的標籤兩者皆算，或皆不算
FAR = 3  # 印章寬度倍數：可在其標籤之後多遠
FRAME = 0.8  # 印章與儲存格覆蓋交集比例：這是儲存格的印刷框
# 應蓋章或簽名位置的標籤如何結尾
_PLACE = re.compile(r"(章|印|簽名|簽署|欄|[：:])[)）]?\s*$")


def _size(box: Box) -> float:
    return (box[2] - box[0]) * (box[3] - box[1])


def _around(boxes: Sequence[Box]) -> list[float]:
    return [*(min(box[at] for box in boxes) for at in (0, 1)), *(max(box[at] for box in boxes) for at in (2, 3))]


def _way(asked: str, texts: Sequence[str]) -> tuple[int, str] | None:
    """(這些文字中最佳者是所問標籤的把握程度，0 最確定; 該文字)"""
    found = [(at, text) for text in texts for at, way in enumerate(WAYS)
             if (read := bare(text)) and way(asked, read)
             and min(len(asked), len(read)) >= LIKE * max(len(asked), len(read))]
    return min(found, default=None, key=lambda pair: pair[0])


def _text(cell: Place) -> str:
    return "".join(line["plain"] for line in cell.lines).strip()


class _Label(NamedTuple):
    bbox: Box
    key: tuple[int, ...]  # (表格外的行,) 或 (table, cell)

    @property
    def in_table(self) -> bool:
        return len(self.key) > 1


class _Page:
    def __init__(self, asked: Sequence[str], tables: Sequence[Sequence[Place]], outside: Sequence[dict[str, Any]],
                 found: Sequence[Found]):
        self.asked = [bare(field) for field in asked]
        self.found = found
        stamps = [stamp.box for stamp in found]
        self.tables = [[cell._replace(lines=self._written(cell.lines)) for cell in cells] for cells in tables]
        self.lines = self._written(outside)
        # 每個表格與每個印章：各格占多少
        self.covered = [[[shared(stamp, cell.bbox) for cell in cells] for stamp in stamps] for cells in self.tables]
        loose = [at for at, stamp in enumerate(stamps)
                 if sum(sum(covers[at]) for covers in self.covered) < IN_TABLE * _size(stamp)]
        self.labels = [_Label(line["bbox"], (at,)) for at, line in enumerate(self.lines) if self._is_label(line["plain"])]
        # 標籤旁的格可能在找到的表格中缺少
        self.labels += [_Label(_around([line["bbox"] for line in cell.lines]), (number, at))
                        for number, cells in enumerate(self.tables) for at, cell in enumerate(cells)
                        if self._is_label(_text(cell))]
        self.owners = {at: self._owners(stamps[at]) for at in loose}

    def _written(self, lines: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
        """非印章文字的行。紅章下的深色文字是文字；藍章下兩者無法區分，因其本身字元會冒充深色文字。"""
        return [line for line in lines if line.get("stamp") != "text" and not any(
            shared(line["bbox"], stamp.box) >= WITHIN * _size(line["bbox"])
            for stamp in self.found if stamp.colour == "blue" or line.get("stamp") != "over")]

    def _is_label(self, text: str) -> bool:
        """是否為某位置的標籤，不論是否被問到。"""
        return bool(_PLACE.search(text)) or any(_way(asked, [text, *labels_in(text)]) for asked in self.asked)

    def _owners(self, stamp: Box) -> list[tuple[int, ...]]:
        """所有格外的印章可能所屬的標籤：一個，除非不清楚。"""
        width, height, middle = stamp[2] - stamp[0], stamp[3] - stamp[1], (stamp[1] + stamp[3]) / 2
        rows: list[tuple[float, float, _Label]] = []  # (印章中心到標籤中心, 間隙, 標籤)
        above: list[tuple[float, _Label]] = []
        for label in self.labels:
            left, top, right, bottom = label.bbox
            level = (top + bottom) / 2
            if stamp[1] <= level <= stamp[3] and left < stamp[2] and (label.in_table or stamp[0] - right <= FAR * width):
                rows.append((abs(level - middle), abs(stamp[0] - right), label))
            elif not label.in_table and level < stamp[1] and stamp[1] - bottom <= height \
                    and left - width / 2 <= (stamp[0] + stamp[2]) / 2 <= right + width / 2:
                above.append((stamp[1] - bottom, label))
        if rows:
            nearest = min(row[0] for row in rows)
            meant: list[_Label] = []
            # 同列兩個標籤中，印章緊隨最近者
            for _, _, label in sorted((row for row in rows if row[0] - nearest <= ROW * height), key=lambda row: row[1]):
                if not any(min(label.bbox[3], other.bbox[3]) > max(label.bbox[1], other.bbox[1]) for other in meant):
                    meant.append(label)
            return [label.key for label in meant]
        return [min(above, key=lambda pair: pair[0])[1].key] if above else []

    def _owned(self, key: tuple[int, ...]) -> tuple[list[int], list[int]]:
        """(格外屬於某標籤的印章, 歸屬不清者)"""
        own = [stamp for stamp, owners in self.owners.items() if key in owners]
        return ([stamp for stamp in own if len(self.owners[stamp]) == 1],
                [stamp for stamp in own if len(self.owners[stamp]) > 1])

    def _of_line(self, at: int) -> tuple[Status, list[int]]:
        sure, unsure = self._owned((at,))
        return ("stamped", sure) if sure else ("unknown", unsure) if unsure else ("missing", [])

    def _next(self, cells: Sequence[Place], at: int) -> tuple[int | None, int | None]:
        """某格旁與下方的格。"""
        cell = cells[at]
        beside = [other for other, place in enumerate(cells) if place.row <= cell.row < place.row + place.rowspan
                  and place.bbox[0] >= (cell.bbox[0] + cell.bbox[2]) / 2 and other != at]
        below = [other for other, place in enumerate(cells) if place.row == cell.row + cell.rowspan
                 and min(place.bbox[2], cell.bbox[2]) - max(place.bbox[0], cell.bbox[0])
                 >= 0.5 * min(place.bbox[2] - place.bbox[0], cell.bbox[2] - cell.bbox[0])]
        return (min(beside, default=None, key=lambda other: cells[other].bbox[0]),
                min(below, default=None, key=lambda other: abs(cells[other].bbox[0] - cell.bbox[0])))

    def _held(self, table: int, area: Sequence[int]) -> tuple[list[int], list[int]]:
        """(這些格中的印章, 不清楚者)"""
        sure, unsure = [], []
        for stamp, covers in enumerate(self.covered[table]):
            mine = sum(covers[at] for at in area)
            rival = max((share for at, share in enumerate(covers) if at not in area), default=0.0)
            if stamp in self.owners or not mine:
                continue
            if rival < RIVAL * mine:
                sure.append(stamp)
            elif mine >= RIVAL * rival:
                unsure.append(stamp)
        return sure, unsure

    def _of_cell(self, table: int, at: int) -> tuple[Status, list[int], list[float]]:
        cells = self.tables[table]

        # 旁邊或下方的標籤屬於另一位置
        beside, below = (None if place is None or self._is_label(_text(cells[place])) else place
                         for place in self._next(cells, at))
        value, other = beside, below
        if below is not None and not _text(cells[below]) and (beside is None or _text(cells[beside])):
            value, other = below, beside  # 標籤在上、下方有空間
        elif beside is None:
            value, other = below, None
        area = [at] if value is None else [at, value]
        bbox = _around([cells[place].bbox for place in area])
        sure, unsure = (cell + owned for cell, owned in zip(self._held(table, area), self._owned((table, at))))
        if len([line for line in cells[at].lines if self._is_label(line["plain"])]) > 1:  # 兩個位置，無法區分
            sure, unsure = [], sure + unsure
        if sure:
            return "stamped", sure, bbox
        if other is not None:
            unsure += [stamp for stamp in sum(self._held(table, [other]), []) if stamp not in unsure]
        return ("unknown", unsure, bbox) if unsure else ("missing", [], bbox)

    def places(self, field: str) -> list[dict[str, Any]]:
        """欄位在頁面上的位置：標籤與最佳者一樣合的所有位置。"""
        asked = bare(field)
        found: list[dict[str, Any]] = []
        for number, cells in enumerate(self.tables):
            for at, cell in enumerate(cells):
                whole = _text(cell)
                hit = _way(asked, [whole, *labels_in(whole), *(line["plain"] for line in cell.lines)])
                if hit:
                    status, stamps, bbox = self._of_cell(number, at)
                    found.append({"way": hit[0], "label": hit[1], "status": status, "stamps": stamps, "bbox": bbox})
        for at, line in enumerate(self.lines):
            hit = _way(asked, [line["plain"], *labels_in(line["plain"])])
            if hit:
                status, stamps = self._of_line(at)
                found.append({"way": hit[0], "label": hit[1], "status": status, "stamps": stamps,
                              "bbox": list(line["bbox"])})
        best = min((place["way"] for place in found), default=0)
        return [{"field": field, **place, "label": place["label"].strip().rstrip("：: ")}
                for place in found if place["way"] == best]


def _is_frame(stamp: Box, cell: Box) -> bool:
    common = shared(stamp, cell)
    return common >= FRAME * (_size(stamp) + _size(cell) - common)


def places(asked: Sequence[str], tables: Sequence[Sequence[Place]], outside: Sequence[dict[str, Any]],
           stamps: Sequence[Found]) -> list[dict[str, Any]]:
    """正立頁面上每個表格的儲存格、格外的行與印章 -> 各所問欄位的位置：{field, way, label, status, stamps, bbox}。`way` 是
    標籤吻合的寬鬆程度，`stamps` 為索引。不在頁面上的欄位沒有項目。"""
    # 紅色或藍色印刷表單上，與周圍格同色的標籤看起來像印章
    real = [at for at, stamp in enumerate(stamps)
            if not any(_is_frame(stamp.box, cell.bbox) for cells in tables for cell in cells)]
    page = _Page(asked, tables, outside, [stamps[at] for at in real])
    return [{**place, "stamps": [real[at] for at in place["stamps"]]} for field in asked for place in page.places(field)]
