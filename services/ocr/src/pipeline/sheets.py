"""彼此重疊的紙：掃描時放在帳單上的收據。以上層紙的邊緣找出，不用模型，使一張的行不會跑進另一張的列。

紙的邊緣在掃描中呈現為淡而不斷的直線，或兩張紙色調不同處的小階差。表格格線看起來很像，因此僅有邊緣不能證明什麼。上層紙是
矩形，其邊是此類邊緣或影像邊界，且有一直一橫邊緣交於一角，下層紙的文字沿著它們被截斷：表格外的文字不會撞進表框。邊緣旁的
紙是平的。皺褶、摺痕、拍攝螢幕的條紋或桌面紋理也可能像邊緣，但那裡類似的線到處都是，單一條不證明什麼。

漏掉的沒有代價：頁面就當一張紙讀，如所有沒有此類邊緣的頁面。
"""
from __future__ import annotations

from collections.abc import Sequence
from functools import cached_property
from itertools import product

import cv2
import numpy as np

from pipeline.native import native

LIGHT = 0.8  # 紙色比例：更暗者是格線或文字
STEP = 1.5  # 灰階值，沿邊緣平均：更小者即使乾淨掃描也是雜訊
SLANT = 0.05  # 橫向與縱向之比，3 度：下層紙已扶正，上層紙照原樣擺放
SHORTEST = 0.1  # 頁面短邊比例：更短的邊緣是摺痕
LONGEST_GAP = 0.08  # 長邊比例：橫跨邊緣的文字會遮住它一段
COVERED = 0.7  # 矩形某邊顯示邊緣的比例，在沒有文字遮住處
CLEAR = 0.4  # 某邊沒有任何文字可遮住的比例
STRETCHES, SOMEWHERE = 5, 0.4  # 某邊這些各段中顯示邊緣的比例：表框在頁面之前就結束
MOST_EDGES = 10  # 每個方向取最長者
SMALLEST, LARGEST = 0.02, 0.7  # 上層紙占頁面比例
CUT_LINES = 2  # 在邊緣處終止的文字行數
DARK = 0.6  # 紙色比例：文字
PAPER = 0.72  # 上層紙中與頁面一樣淺的比例：框中圖片不是紙
FAINT = 12  # 灰階值：紙邊與紙這麼接近；印刷框較暗
BESIDE = range(8, 56, 4)  # 從邊緣向兩側多遠查看其紙，像素
# 矩形所有邊緣合計的空白紙中可有自身記號的比例。平紙上很少：掃描上貼的紙旁為 100 之 3（中位數），第 99 百分位為 25。在
# MDPBench 11 張照片中，皺褶、螢幕或摺痕冒充邊緣時，沒有矩形低於 100 之 27
BUSY = 0.2

Box = tuple[int, int, int, int]  # x0, y0, x1, y1


def _marks(gray: np.ndarray, paper: float) -> tuple[np.ndarray, np.ndarray]:
    """淡直邊緣顯示之處與可能顯示之處：每像素 1 或 0。墨旁什麼都無法判斷，因為每個筆劃的邊緣和邊緣一樣淡。旋轉影像以找橫邊
    緣。"""
    along = cv2.blur(gray.astype(np.float32), (1, 21))
    middle = cv2.erode(along, np.ones((1, 3), np.uint8))
    beside = cv2.blur(along, (3, 1))
    padded = cv2.copyMakeBorder(beside, 0, 0, 5, 5, cv2.BORDER_REPLICATE)
    left, right = padded[:, :-10], padded[:, 10:]  # 兩側各 5 像素處的東西
    dip, step = np.minimum(left, right) - middle, cv2.absdiff(left, right)
    clear = cv2.erode(gray, np.ones((9, 25), np.uint8)) > LIGHT * paper
    # 掃描顆粒，取自沒有東西處
    nothing = np.flatnonzero(clear)[::97]
    grain = float(np.median(np.abs(along.ravel()[nothing] - beside.ravel()[nothing]))) if len(nothing) else 0.0
    least = max(STEP, 6 * grain)
    return (clear & (np.maximum(dip, step) > least)).view(np.uint8), clear.view(np.uint8)


class _Edge:
    """沿影像向下的直邊緣：各高度處位置，以及顯示了多少。"""

    def __init__(self, at: float, slant: float, marks: np.ndarray):
        height, width = marks.shape
        self.rows = np.arange(height)
        self.columns = np.clip(np.round(at + slant * self.rows), 0, width - 1).astype(int)
        self.marked = marks[self.rows, self.columns] > 0
        self.length = int(np.count_nonzero(self.marked))
        self.middle = float(self.columns[height // 2])

    def survey(self, marks: np.ndarray, clear: np.ndarray) -> _Edge:
        """累計到各高度，顯示邊緣的列數與可能顯示的列數。Hough 在一頁找出上千條線，只保留十條：只對這些計數，且用一般數字，
        因為 runs() 一頁要單筆查詢數千次。"""
        could = self.marked | (clear[self.rows, self.columns] > 0)
        self.shown, self.could = ([0, *np.cumsum(rows).tolist()] for rows in (self.marked, could))
        self.maps = marks, clear
        return self

    @cached_property
    def _beside(self) -> tuple[list[int], list[int]]:
        """累計到各高度，邊緣旁的有記號與空白像素數。僅在被要求時建立：多數頁面沒有邊緣長到能當任何東西的邊。"""
        clear = self.maps[1]
        columns = self.columns[:, None] + np.array([side * off for side in (-1, 1) for off in BESIDE])
        inside = (columns >= 0) & (columns < clear.shape[1])
        rows, columns = self.rows[:, None], np.clip(columns, 0, clear.shape[1] - 1)
        marked, blank = ([0, *np.cumsum(((image[rows, columns] > 0) & inside).sum(1)).tolist()] for image in self.maps)
        return marked, blank

    def beside(self, start: int, end: int) -> tuple[int, int]:
        """兩高度之間，邊緣旁紙上的 (有記號像素, 空白像素)。"""
        marked, blank = self._beside
        return marked[end] - marked[start], blank[end] - blank[start]

    def _share(self, start: int, end: int) -> float | None:
        """一段中顯示邊緣的比例（占無文字遮擋者）；多半被遮擋時為 None。"""
        could = self.could[end] - self.could[start]
        return (self.shown[end] - self.shown[start]) / could if could >= CLEAR * (end - start) > 0 else None

    def runs(self, start: int, end: int) -> bool:
        """邊緣是否從一高度一路到另一高度。"""
        if (self._share(start, end) or 0.0) < COVERED:
            return False
        at = np.linspace(start, end, STRETCHES + 1).astype(int).tolist()
        parts = (self._share(first, last) for first, last in zip(at, at[1:]))
        return all(part is None or part >= SOMEWHERE for part in parts)


def _edges(gray: np.ndarray, paper: float, shortest: int, gap: int) -> list[_Edge]:
    """最長的直邊緣，由左至右。"""
    marks, clear = _marks(gray, paper)
    solid = cv2.morphologyEx(marks, cv2.MORPH_OPEN, np.ones((15, 1), np.uint8))
    found = native().upright_lines(solid, angle_step=np.pi / 720, max_slant=SLANT, votes=shortest // 2,
                                   min_length=shortest, max_gap=gap)
    wide = cv2.dilate(solid, np.ones((1, 5), np.uint8))
    edges: list[_Edge] = []
    for x0, y0, x1, y1 in found.astype(float):
        if abs(x1 - x0) <= SLANT * abs(y1 - y0):
            slant = (x1 - x0) / (y1 - y0)
            edges.append(_Edge(x0 - slant * y0, slant, wide))
    kept: list[_Edge] = []
    for edge in sorted(edges, key=lambda edge: -edge.length):
        if len(kept) == MOST_EDGES:
            break
        if all(abs(edge.middle - other.middle) > 12 for other in kept):
            kept.append(edge.survey(solid, clear))
    return sorted(kept, key=lambda edge: edge.middle)


def _touching(writing: np.ndarray, edge: _Edge, rows: np.ndarray, side: int) -> np.ndarray:
    """這些高度中，哪些緊鄰邊緣左側（-1）或右側（1）有文字。"""
    touched = np.zeros(len(rows), np.uint8)
    for off in range(3, 9):
        columns = edge.columns[rows] + side * off
        inside = (columns >= 0) & (columns < writing.shape[1])
        touched[inside] |= writing[rows[inside], columns[inside]]
    # 一行的筆劃相距數像素，兩行更遠
    return cv2.morphologyEx(touched[:, None], cv2.MORPH_CLOSE, np.ones((9, 1), np.uint8))[:, 0]


def _cut(writing: np.ndarray, edge: _Edge, start: int, end: int, outward: int) -> int:
    """兩高度之間，有多少行文字從外側撞進邊緣並停住。"""
    rows = np.arange(start, end)
    outside, within = (_touching(writing, edge, rows, side) for side in (outward, -outward))
    starts = np.flatnonzero(np.diff(np.concatenate([[0], outside]).astype(np.int8)) == 1)
    ends = np.flatnonzero(np.diff(np.concatenate([outside, [0]]).astype(np.int8)) == -1) + 1
    return sum(int(finish - begin >= 4 and not within[begin:finish].any()) for begin, finish in zip(starts, ends))


def find(image: np.ndarray) -> list[Box]:
    """扶正 RGB 頁面上層的紙，以其像素座標矩形表示；普通頁面為 []。"""
    height, width = image.shape[:2]
    if min(height, width) < 300:
        return []
    gray = cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)
    paper = float(np.percentile(gray[::7, ::7], 80))
    shortest, gap = round(SHORTEST * min(height, width)), round(LONGEST_GAP * max(height, width))
    upright = _edges(gray, paper, shortest, gap)
    level = _edges(cv2.transpose(gray), paper, shortest, gap) if upright else []
    if not level:
        return []
    dark = (gray < DARK * paper).astype(np.uint8)
    # 撞進邊緣的格線不算文字
    rulings = cv2.max(cv2.morphologyEx(dark, cv2.MORPH_OPEN, np.ones((1, shortest // 2), np.uint8)),
                      cv2.morphologyEx(dark, cv2.MORPH_OPEN, np.ones((shortest // 2, 1), np.uint8)))
    writing = np.where(cv2.dilate(rulings, np.ones((5, 5), np.uint8)) > 0, 0, dark).astype(np.uint8)

    light: np.ndarray | None = None  # 每個位置上方與左方有多少像素淺如紙
    found: list[tuple[int, Box]] = []
    columns: list[_Edge | None] = [None, *upright]
    rows: list[_Edge | None] = [None, *level]
    for left, right, top, bottom in product(columns, columns, rows, rows):
        if (left is None and right is None) or (top is None and bottom is None):
            continue
        x0, x1 = round(left.middle) if left else 0, round(right.middle) if right else width
        y0, y1 = round(top.middle) if top else 0, round(bottom.middle) if bottom else height
        if x1 <= x0 or y1 <= y0:
            continue
        across, down = (x0 + x1) // 2, (y0 + y1) // 2  # 邊緣是斜的：其位置取此矩形旁者
        x0, x1 = int(left.columns[down]) if left else 0, int(right.columns[down]) if right else width
        y0, y1 = int(top.columns[across]) if top else 0, int(bottom.columns[across]) if bottom else height
        if x1 - x0 < shortest or y1 - y0 < shortest or not SMALLEST <= (x1 - x0) * (y1 - y0) / (width * height) <= LARGEST:
            continue
        sides = [(edge, start, end) for edge, start, end in ((left, y0, y1), (right, y0, y1), (top, x0, x1),
                                                             (bottom, x0, x1)) if edge]
        if not all(edge.runs(start, end) for edge, start, end in sides):
            continue
        marked, blank = map(sum, zip(*(edge.beside(start, end) for edge, start, end in sides)))
        if marked > BUSY * blank:
            continue  # 類似這些邊緣的線到處都是
        if light is None:  # 少有頁面走到這裡，而走到的其矩形又多又大
            light = cv2.integral((gray > LIGHT * paper).view(np.uint8))
        if (light[y1, x1] - light[y0, x1] - light[y1, x0] + light[y0, x0]) / ((y1 - y0) * (x1 - x0)) < PAPER:
            continue  # 圖片與色彩的印刷面板，不是一張紙
        faint = paper - FAINT
        drawn = [gray[y0:y1, x] for x, edge in ((x0, left), (max(0, x1 - 1), right)) if edge and 0 < x < width - 1]
        drawn += [gray[y, x0:x1] for y, edge in ((y0, top), (max(0, y1 - 1), bottom)) if edge and 0 < y < height - 1]
        if any(float(np.median(side)) < faint for side in drawn if len(side)):
            continue  # 印刷框，不是紙的淡邊緣
        # 只在直邊：水平線正上方的是表格列，不是被截斷
        if sum(_cut(writing, edge, y0, y1, side) for edge, side in ((left, -1), (right, 1)) if edge) >= CUT_LINES:
            found.append(((x1 - x0) * (y1 - y0), (x0, y0, x1, y1)))
    kept: list[Box] = []
    # 由大到小：印在收據中間的橫線也會冒充邊緣，真正的那條更外面
    for _, box in sorted(found, reverse=True):
        if all(min(box[2], other[2]) <= max(box[0], other[0]) or min(box[3], other[3]) <= max(box[1], other[1])
               for other in kept):
            kept.append(box)
    return sorted(kept, key=lambda box: (box[1], box[0]))


def corners(box: Box) -> np.ndarray:
    """矩形的四點多邊形。"""
    x0, y0, x1, y1 = box
    return np.array([[x0, y0], [x1, y0], [x1, y1], [x0, y1]], np.float32)


def without(image: np.ndarray, polygons: Sequence[np.ndarray]) -> np.ndarray:
    """把這些位置塗成周圍紙色的頁面；沒有時為同一頁面。"""
    if not polygons:
        return image
    page = image.copy()
    height, width = image.shape[:2]
    for polygon in polygons:
        (x0, y0), (x1, y1) = np.floor(polygon.min(0)).astype(int) - 12, np.ceil(polygon.max(0)).astype(int) + 12
        at = np.s_[max(0, y0):min(height, y1), max(0, x0):min(width, x1)]
        place = np.zeros(image[at].shape[:2], np.uint8)
        cv2.fillConvexPoly(place, np.round(polygon - (max(0, x0), max(0, y0))).astype(np.int32), 1)
        place = cv2.dilate(place, np.ones((7, 7), np.uint8))  # 含其陰影
        around = image[at][place == 0].astype(np.int32)
        light = around[around.sum(1) >= np.percentile(around.sum(1), 60)] if len(around) else np.full((1, 3), 255)
        page[at][place > 0] = np.median(light, axis=0).astype(np.uint8)
    return page
