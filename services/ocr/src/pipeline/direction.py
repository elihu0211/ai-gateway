"""列或欄：當字元在兩個方向上間距一樣近時，文字的方向。

此時文字偵測器無法知道方向，只能取其一或兩者各取一些。詞彙可以分辨：讀對方向時字元組成詞，橫著讀幾乎不成詞。因此把
PP-OCRv6 讀到的內容照兩種方向組合，由 macOS 分詞，方向錯的行再依正確方向從頁面重新裁切。
"""
from __future__ import annotations

import importlib
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

from pipeline.chars import char_quads
from recognizers.base import LineRead

CoreFoundation: Any = importlib.import_module("CoreFoundation")  # PyObjC 沒有型別

CLOSE = 0.5  # 行內字距與到下一行距離之比，超過此值兩者皆有可能
ALIKE = 1.6  # 倍數：同一文字的字元尺寸差異小於此值
TOUCHING = 1.0  # 同一文字兩行之間最多相隔的字元數比例
ENOUGH = 8  # 字元數：更少則詞彙說明不了什麼
CLEARER = 0.15  # 一種方向中組成詞的字元比另一種多這個比例，且
WORDS = 4  # 多這麼多字元，方向才算確定
LABEL = 0.7  # 標籤字元中組成自身詞彙的比例
SPACE = 1.25  # 字元到下一個字元的間距超過此值，行尾可能是儲存格尾
NEXT = 1.6  # 分段找到的直欄中，字元到下一個字元的最大間距


@dataclass(frozen=True)
class Turned:
    """用來取代其他行的待讀行。"""

    dropped: list[int]
    polygons: list[np.ndarray]  # 左上、右上、右下、左下


@dataclass(frozen=True)
class Line:
    """已讀取的一行，及其字元。"""

    index: int
    vertical: bool
    text: str
    centers: np.ndarray  # (n, 2)
    size: float  # 字元的尺寸：行有多粗，因為未讀到的字元不改變它
    pitch: float  # 字元到下一個字元
    low: np.ndarray  # 框
    high: np.ndarray


def is_word_character(character: str) -> bool:
    return "\u4e00" <= character <= "\u9fff" or "\u3400" <= character <= "\u4dbf"


def words(text: str) -> np.ndarray:
    """每個字元所在的兩字以上中文詞起點，沒有則為 -1。"""
    found = np.full(len(text), -1)
    # 位置以 UTF-16 計數，罕用字佔兩個
    plain = "".join(character if ord(character) < 0x10000 else "\ufffd" for character in text)
    tokens = CoreFoundation.CFStringTokenizerCreate(None, plain, (0, len(plain)),
                                                    CoreFoundation.kCFStringTokenizerUnitWord, None)
    while CoreFoundation.CFStringTokenizerAdvanceToNextToken(tokens):
        start, length = CoreFoundation.CFStringTokenizerGetCurrentTokenRange(tokens)
        if length > 1 and all(map(is_word_character, plain[start:start + length])):
            found[start:start + length] = start
    return found


def in_words(text: str) -> np.ndarray:
    return words(text) >= 0


def _line(index: int, polygon: np.ndarray, vertical: bool, read: LineRead) -> Line:
    text = read.text if read.spans else ""  # 讀不出的字元仍把文字連在一起
    centers = char_quads(polygon, vertical, read.spans).mean(1)
    sides = np.linalg.norm(polygon - np.roll(polygon, -1, 0), axis=1)
    across = float(sides[0] + sides[2]) / 2 if vertical else float(sides[1] + sides[3]) / 2
    han = [is_word_character(character) for character in text]
    steps = [float(np.linalg.norm(b - a)) for a, b, c, d in zip(centers, centers[1:], han, han[1:]) if c and d]
    pitch = float(np.median(steps)) if len(steps) > 1 else 0.0
    return Line(index, vertical, text, centers, across, pitch, polygon.min(0), polygon.max(0))


def _texts(lines: list[Line]) -> list[list[Line]]:
    """可能朝任一方向讀的文字：相互接觸且字元尺寸相同的行，其中一些到下一行的距離與字元間距一樣近。"""
    size, pitch = np.array([line.size for line in lines]), np.array([line.pitch for line in lines])
    vertical = np.array([line.vertical for line in lines])
    low, high = np.array([line.low for line in lines]), np.array([line.high for line in lines])
    either = np.zeros(len(lines), bool)
    for along in (0, 1):
        same = np.flatnonzero(vertical == bool(along))
        for at in same:
            shared = np.minimum(high[same, along], high[at, along]) - np.maximum(low[same, along], low[at, along])
            apart = np.abs((low + high)[same, 1 - along] - (low + high)[at, 1 - along]) / 2
            beside = (shared > 0.5 * (high - low)[at, along]) & (apart > 0.5 * size[at])
            either[at] = (beside & (apart <= pitch[at] / CLOSE)).any()
    texts, free = [], np.ones(len(lines), bool)
    for start in np.flatnonzero(either):
        if not free[start]:
            continue
        free[start], text = False, [int(start)]
        for at in text:  # 走訪時會增長
            near = np.minimum(size, size[at])
            space = (np.maximum(low, low[at]) - np.minimum(high, high[at])).max(1)
            joins = free & (np.maximum(size, size[at]) <= ALIKE * near) & (space <= TOUCHING * near)
            free[joins] = False
            text += np.flatnonzero(joins).tolist()
        texts.append([lines[at] for at in sorted(text)])
    return texts


def _chains(points: np.ndarray, step: float, reach: float) -> list[list[int]]:
    """點 -> 沿 x 依序相鄰、平均間隔 `step` 且偏離行不超過 `reach` 的點串。"""
    after: dict[int, int] = {}
    before: dict[int, tuple[float, int]] = {}
    order = np.argsort(points[:, 0])
    for i in order:
        ahead = points - points[i]
        cost = np.where((ahead[:, 0] > 0.3 * step) & (ahead[:, 0] < 2.6 * step) & (np.abs(ahead[:, 1]) < reach),
                        ahead[:, 0] + 3 * np.abs(ahead[:, 1]), np.inf)
        j = int(cost.argmin())
        if np.isfinite(cost[j]) and (j not in before or cost[j] < before[j][0]):
            if j in before:
                del after[before[j][1]]
            before[j], after[int(i)] = (float(cost[j]), int(i)), j
    chains = []
    for i in map(int, order):
        if i not in before:
            chain = [i]
            while chain[-1] in after:
                chain.append(after[chain[-1]])
            chains.append(chain)
    return chains


def _together(chains: list[list[int]], points: np.ndarray, step: float, reach: float) -> list[list[int]]:
    """跨過未讀字元而在另一串末端接續的串。"""
    chains = sorted(chains, key=lambda chain: points[chain[0]][0])
    joined: list[list[int]] = []
    for chain in chains:
        start = points[chain[0]]
        best, where = np.inf, -1
        for at, earlier in enumerate(joined):
            tail = points[earlier[-4:]]
            gap = start[0] - tail[-1][0]
            if not 0.3 * step < gap < 3.5 * step or abs(start[1] - tail[-1][1]) > 2 * reach:
                continue
            slope = np.polyfit(tail[:, 0], tail[:, 1], 1)[0] if len(tail) > 2 else 0.0
            off = abs(start[1] - tail[-1][1] - slope * gap)
            if off < min(reach, best):
                best, where = off, at
        if where < 0:
            joined.append(list(chain))
        else:
            joined[where] += chain
    return joined


def _spacing(points: np.ndarray, size: float) -> float:
    """字元沿 x 的間距。"""
    steps = []
    for point in points:
        ahead = points - point
        near = ahead[(np.abs(ahead[:, 1]) < 0.35 * size) & (ahead[:, 0] > 0.4 * size), 0]
        if len(near):
            steps.append(float(near.min()))
    return float(np.median(steps)) if steps else size


def _strip(points: np.ndarray, step: float, high: float) -> np.ndarray:
    """沿 x 依序相鄰字元的外框。"""
    x, y = points[:, 0], points[:, 1]
    slope, base = np.polyfit(x, y, 1) if len(points) > 2 else (0.0, float(y.mean()))
    a, b = float(x.min()) - 0.55 * step, float(x.max()) + 0.55 * step
    up = high / 2
    return np.array([[a, base + slope * a - up], [b, base + slope * b - up],
                     [b, base + slope * b + up], [a, base + slope * a + up]], np.float32)


class _Way:
    """一段文字的字元，依某一方向組合：沿列或沿欄往下。"""

    def __init__(self, lines: list[Line], vertical: bool):
        self.owners = np.array([at for at, line in enumerate(lines) for _ in line.text], int)
        self.points = np.concatenate([line.centers for line in lines])[:, ::-1 if vertical else 1]
        self.vertical = vertical
        size = float(np.median([line.size for line in lines for _ in line.text]))
        self.step, self.high = _spacing(self.points, size), _spacing(self.points[:, ::-1], size)
        reach = 0.4 * self.high
        self.chains = _together(_chains(self.points, self.step, reach), self.points, self.step, reach)
        text = "".join(line.text for line in lines)
        self.word = np.full(len(text), -1)
        for chain in self.chains:
            self.word[chain] = words("".join(text[at] for at in chain))
        self.words = self.word >= 0
        self.known = np.array([line.vertical == vertical and len(line.text) > 1 for line in lines], bool)[self.owners]

    def cells(self) -> list[list[int]]:
        """在此方向行的結束處切開串：沒有詞跨越且其後有空隙，上下行亦同：表格在那裡另有一格。某字元未讀到處，它們有。"""
        parts = []
        for chain in map(np.array, self.chains):
            a, b = chain[:-1], chain[1:]
            ends = (self.owners[a] != self.owners[b]) & (self.known[a] | self.known[b])
            space = self.points[b, 0] - self.points[a, 0] > SPACE * self.step
            word = self.words[a] & (self.word[a] == self.word[b])
            cuts = [at + 1 for at in np.flatnonzero(ends & space & ~word) if self._free(a[at], b[at])]
            parts += [part.tolist() for part in np.split(chain, cuts)]
        return parts

    def _free(self, a: int, b: int) -> bool:
        """旁邊沒有任何行在這兩者之間有字元嗎？"""
        x, y = np.abs(self.points - (self.points[a] + self.points[b]) / 2).T
        return not ((x < 0.5 * self.step) & (y > 0.5 * self.high) & (y < 1.6 * self.high)).any()

    def polygon(self, chain: list[int]) -> np.ndarray:
        strip = _strip(self.points[chain], self.step, min(1.05 * self.high, 1.25 * min(self.step, self.high)))
        return strip[[0, 3, 2, 1], ::-1] if self.vertical else strip


def _set_right(lines: list[Line]) -> Turned | None:
    """一段文字 -> 依詞彙走向組出的行，其中有些是另一方向，或作為直欄而分段。"""
    count = sum(is_word_character(character) for line in lines for character in line.text)
    if count < ENOUGH:
        return None
    rows, columns = _Way(lines, False), _Way(lines, True)
    way = max(rows, columns, key=lambda way: way.words.sum())
    if abs(int(rows.words.sum()) - int(columns.words.sum())) < max(CLEARER * count, WORDS):
        return None

    def across() -> set[int]:
        return {at for at, line in enumerate(lines) if line.vertical != way.vertical and len(line.text) != 1}

    # 例如表格側邊的標籤：其字元彼此成詞，與旁邊的很少成詞
    labels = {at for at in across() if in_words(lines[at].text).sum() > max(
        way.words[way.owners == at].sum(), LABEL * sum(map(is_word_character, lines[at].text)))}
    if labels:
        lines = [line for at, line in enumerate(lines) if at not in labels]
        if not any(line.text for line in lines):
            return None  # 每一行單獨就能讀成詞，如斜放的浮水印的行
        way = _Way(lines, way.vertical)
    own = np.concatenate([in_words(line.text) for line in lines])
    wrong = across()
    if not any(way.words[way.owners == at].sum() > own[way.owners == at].sum() for at in wrong):
        wrong = set()  # 沒有任何依據
    cells = way.cells()
    through = [set(way.owners[cell].tolist()) for cell in cells]
    gone: set[int] = set()
    more = wrong
    while more - gone:  # 某行連同其字元位於同一行的所有其他行一起處理
        gone |= more
        more = set().union(*(owners for owners in through if owners & gone))
    parts = [cell for cell, owners in zip(cells, through) if owners & gone]
    for cell, owners in zip(cells, through):
        # 在列方向上，片段稍後再排序，在那裡它們可能是表格儲存格
        if owners & gone or len(owners) == 1 or not way.vertical:
            continue
        ends = np.flatnonzero(np.diff(way.points[cell, 0]) > NEXT * way.step) + 1
        for part in np.split(np.array(cell), ends):
            pieces = set(way.owners[part].tolist())
            if len(pieces) > 1 and sum(len(lines[at].text) for at in pieces) == len(part) and (
                    way.words[part].sum() > own[part].sum() + 1):  # 一段中詞彙較多
                parts.append(part.tolist())
                gone |= pieces
    return Turned([lines[at].index for at in gone], [way.polygon(part) for part in parts]) if parts else None


def set_right(polygons: Sequence[np.ndarray], vertical: Sequence[bool], reads: Sequence[LineRead]) -> Turned:
    """頁面的行與讀到的內容 -> 需要以另一方式從頁面裁切的行。"""
    if not reads:
        return Turned([], [])
    lines = list(map(_line, range(len(reads)), polygons, vertical, reads))
    dropped: list[int] = []
    instead: list[np.ndarray] = []
    for text in _texts(lines):
        found = _set_right(text)
        if found:
            dropped += found.dropped
            instead += found.polygons
    return Turned(sorted(dropped), instead)
