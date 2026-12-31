"""深色文字上的紅藍印章：找出它們、去掉紅章的墨讓文字可讀、標記兩者下方的行；並找出所有此類印章，供表單應蓋章的位置使用。

紅章下的深色墨在紅色通道仍深，而印章在該通道幾乎如紙一樣淺，因此壓在深色文字上的紅章墨會被去掉。藍章不去除：掃描把它混入
文字，其下文字染上印章顏色，去藍會連文字一起去掉。藍章下的行仍標記給人。空白紙上的印章、彩色印刷以及有人用紅藍寫的字保持
原樣。藍也是多數筆的顏色，因此藍色色塊必須有印章的封閉輪廓。藍色印刷區塊（如橫幅）填滿墨；印章是環加字元，大部分是紙。掃
描把藍章混入文字，使文字在藍色通道不再深：在每個通道都深且非印章自身顏色者即為文字。

印章也誤導文字偵測器，在環穿過處切斷文字，或把文字接到印章字元上。因此印章下的行在去墨頁面上重新尋找，只替換那些行：其他
行保留框與像素。

只依顏色與形狀尋找，不用模型。去識別化服務以相同方式尋找紅色印鑑（services/redact/src/redaction/color.py），不論那裡是否
有文字都塗掉。
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from typing import Literal, NamedTuple

import cv2
import numpy as np


@dataclass(frozen=True)
class Colour:
    """印章的墨。OpenCV hue 範圍 0 到 179，紅色在 0 附近。飽和度與明度是白紙上墨的值，0 到 255：淡章是淺色，深墨也可能帶色
    調。"""

    name: Literal["red", "blue"]
    channel: int  # RGB 中此墨幾乎如紙一樣淺的那個
    hues: tuple[tuple[int, int], ...]
    min_saturation: int
    min_value: int
    closed: bool  # 只有輪廓封閉的色塊是印章：筆也有這種顏色


RED = Colour("red", 0, ((0, 10), (170, 179)), 38, 128, False)
BLUE = Colour("blue", 2, ((95, 130),), 60, 60, True)
OUTLINE, FULL = 0.85, 0.75  # 封閉輪廓：沿其這麼多比例有墨，且色塊填滿它這麼多比例
PAPER = 0.2  # 長邊比例：紙在其一半範圍內最亮
WORKING_SIDE = 1000  # 搜尋時頁面縮小後的長邊
RULING = 0.08  # 長邊比例：這麼長的直紅線屬於表單
GAP = 0.015  # 短邊比例：比此更近的墨屬於同一印章
MIN_SIDE = 0.02  # 短邊比例：更小者是打勾或點
MIN_SOLID = 0.6  # 影像角落色塊占其凸包輪廓的比例
DARK = 0.6  # 印章墨在其通道的比例：更暗者是文字
NEUTRAL = 48  # 通道這麼接近就不是印章自身的墨
UNDER = 0.63  # 紙的比例：藍章下的文字在每個通道都這麼暗
MIN_DARK = 0.01  # 印章面積比例
MIN_APART = 0.04  # 印章面積比例
MIN_PAPER = 0.65  # 印章周圍比例
WHITE = 0.78  # 印章墨在其通道的比例：此值及更淺者變成紙
MIN_TOUCH = 0.01  # 印章下的文字（以行高平方計），使行成為該章下的行
MIN_WRITING = 0.05  # 同上，用於文字行：更少者是穿過印章字元的筆劃
MOST = 0.6  # 行或其文字的比例，使該行屬於另一行
TALLER = 2  # 高於頁面上任何其他行這麼多倍且高於印章：這不是行
MOST_LINES = 20  # 印章內的完整行數：包住更多則是彩色框
COLOURED_LINE = 0.1  # 行中此色墨的比例：這種行是用它印或寫的
RING = 0.5  # 藍章墨可填滿的比例：更多則色塊是印刷區塊
INNER = 0.05  # 藍章內部中自身墨的比例：印刷環內是黑字而非藍字
# 不論是否壓在文字上都會尋找的印章
SMALLEST = 0.035  # 頁面短邊比例：A4 上 7 mm，大於印刷字、小於印鑑
MAX_ELONGATION = 4  # 長寬比倍數
MAX_SIDE = 0.5  # 頁面短邊比例
BORDER = 0.05  # 印章寬度比例：墨離輪廓這麼近算是其邊框
MIN_BORDER = 0.8  # 輪廓比例
WHOLE = 0.95  # 同上，用於從更大色塊中取出的框
WITHIN = 0.12  # 印章寬度比例：超過此處其墨是文字
MIN_INSIDE = 0.02  # 內部比例
MIN_TAKEN = 0.9  # 色塊中墨由其內印章持有的比例

Part = Literal["over", "text"]  # 印章與行的關係：壓在其上，或行是印章自身文字


@dataclass(frozen=True)
class Stamp:
    """下面有文字的印章。遮罩裁到 `box`。"""

    box: tuple[int, int, int, int]  # x0, y0, x1, y1
    area: np.ndarray  # bool：印章輪廓，填滿
    dark: np.ndarray  # bool：輪廓內的文字，不含表格線
    ink: float  # 印章墨在其通道
    colour: Colour = RED

    @property
    def at(self) -> tuple[slice, slice]:
        x0, y0, x1, y1 = self.box
        return np.s_[y0:y1, x0:x1]


class Found(NamedTuple):
    """一個印章，不論是否壓在文字上。"""

    box: Sequence[float]  # x0, y0, x1, y1
    colour: Literal["red", "blue"]


def paper_around(image: np.ndarray) -> np.ndarray:
    """RGB 影像各處的紙色，用小副本計算：紙可能是粉紅色，光線不均。"""
    height, width = image.shape[:2]
    shrink = min(1.0, 125 / max(height, width))
    small = cv2.resize(image, (max(1, round(width * shrink)), max(1, round(height * shrink))),
                       interpolation=cv2.INTER_AREA)
    return cv2.dilate(small, np.ones((max(3, round(PAPER * max(small.shape))),) * 2, np.uint8))


def coloured_ink(page: np.ndarray, paper: np.ndarray, colour: Colour,
                 at: tuple[slice, slice] = np.s_[:, :]) -> np.ndarray:
    """RGB 頁面、其 paper_around() 與一部分 -> 該部分墨具此色處為 1，其他為 0。"""
    image = page[at]
    (y0, y1), (x0, x1) = ((round((side.start or 0) * small / full), int(np.ceil((side.stop or full) * small / full)))
                          for side, small, full in zip(at, paper.shape, page.shape))
    # 行可能低於小副本的一個像素：至少取一個
    paper = paper[min(y0, y1 - 1, paper.shape[0] - 1):y1, min(x0, x1 - 1, paper.shape[1] - 1):x1]
    paper = cv2.resize(paper, image.shape[1::-1], interpolation=cv2.INTER_LINEAR)
    white = cv2.cvtColor(cv2.divide(image, paper, scale=255), cv2.COLOR_RGB2HSV)
    found = np.zeros(image.shape[:2], bool)
    for low, high in colour.hues:
        found |= cv2.inRange(white, (low, colour.min_saturation, colour.min_value), (high, 255, 255)) > 0
    # 灰色沒有顏色，即使在彩色紙上
    others = [image[..., channel] for channel in range(3) if channel != colour.channel]
    return (found & (image[..., colour.channel] >= cv2.max(*others))).astype(np.uint8)


def _without_rulings(ink: np.ndarray, length: int, upright: int | None = None) -> np.ndarray:
    """去除表單線的遮罩（0 或更多）：細、至少這麼長、水平或垂直。照片中它們傾斜幾度。`upright`：直立線另用的長度。"""
    ink = (ink > 0).astype(np.uint8)
    near = cv2.dilate(ink, np.ones((3, 3), np.uint8))
    # 實心墨印鑑，以及切成條的文字，不算細
    thin = max(4, length // 10)
    solid = cv2.morphologyEx(near, cv2.MORPH_CLOSE, np.ones((thin, thin), np.uint8))
    near = cv2.subtract(near, cv2.morphologyEx(solid, cv2.MORPH_OPEN, np.ones((2 * thin, 2 * thin), np.uint8)))
    upright = upright or length
    for size, extent, least in (((1, length // 2), cv2.CC_STAT_WIDTH, length),
                                ((upright // 2, 1), cv2.CC_STAT_HEIGHT, upright)):
        # 斜線是一串短的水平段
        pieces = cv2.morphologyEx(near, cv2.MORPH_OPEN, np.ones(size, np.uint8))
        _, labels, stats, _ = cv2.connectedComponentsWithStats(pieces)
        long = stats[:, extent] >= least
        long[0] = False  # 背景
        lines = long[labels.astype(np.intp)].astype(np.uint8)
        ink = cv2.subtract(ink, cv2.dilate(lines, np.ones((3, 3), np.uint8)))
    return ink


def _surface(contour: np.ndarray, shape: tuple[int, ...]) -> bool:
    """彩色色塊是否是照片中頁面所在的底：沿影像邊緣延伸且其凸包輪廓涵蓋頁面。"""
    points = contour.reshape(-1, 2)
    edges = np.count_nonzero(points.min(0) <= 1) + np.count_nonzero(points.max(0) >= (shape[1] - 2, shape[0] - 2))
    solid = cv2.contourArea(contour) >= MIN_SOLID * cv2.contourArea(cv2.convexHull(contour))
    return bool(edges > 2 or edges == 2 and not solid)


def _closed(contour: np.ndarray, ink: np.ndarray) -> bool:
    """色塊是否是有自身輪廓的圖形（如印章），而非幾筆：它填滿其凸包，且沿凸包幾乎都有墨。"""
    hull = cv2.convexHull(contour)
    if cv2.contourArea(contour) < FULL * cv2.contourArea(hull):
        return False
    around = np.zeros(ink.shape, np.uint8)
    cv2.polylines(around, [hull], True, 1)
    near = cv2.dilate(ink, np.ones((7, 7), np.uint8))
    return bool(np.count_nonzero(near[around > 0]) >= OUTLINE * np.count_nonzero(around))


def outlines(image: np.ndarray, paper: np.ndarray, colour: Colour = RED, closed: bool | None = None,
             rulings: bool = False, gap: float = GAP) -> list[np.ndarray]:
    """RGB 頁面上某色墨的色塊，以凸包輪廓 (n, 2)（頁面像素）表示。`closed`：只取有自身輪廓者；省略時依顏色要求。`rulings`：
    保留長直線，其中包括大型方章的框。`gap`：比此更近的墨屬同一色塊。"""
    closed = colour.closed if closed is None else closed
    height, width = image.shape[:2]
    shrink = min(1.0, WORKING_SIDE / max(height, width))
    small = image if shrink == 1 else cv2.resize(image, (max(1, round(width * shrink)), max(1, round(height * shrink))),
                                                 interpolation=cv2.INTER_AREA)
    ink = coloured_ink(small, paper, colour)
    if not ink.any():
        return []
    # 以此色印刷表單的線會把其上每個印章併成一塊
    if not rulings:
        ink = _without_rulings(ink, max(8, round(RULING * max(ink.shape))))
    side = min(ink.shape)
    reach = max(1, round(gap * side))
    # 一個印章的環與字元是分開的
    joined = cv2.morphologyEx(ink, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * reach + 1,) * 2))
    # 照片中頁面下的桌面可能是紅的：先處理，因為框內的印章不會被查看
    for contour in cv2.findContours(joined, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]:
        if _surface(contour, joined.shape):
            x, y = contour[0, 0]
            cv2.floodFill(joined, None, (int(x), int(y)), (0,), flags=8)
    found = []
    for contour in cv2.findContours(joined, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]:
        if min(cv2.minAreaRect(contour)[1]) >= MIN_SIDE * side and (not closed or _closed(contour, ink)):
            found.append(cv2.convexHull(contour).reshape(-1, 2) / shrink)
    return found


def _around(outline: np.ndarray, image: np.ndarray, margin: int) -> tuple[tuple[int, int, int, int], np.ndarray]:
    """(輪廓外框加邊距，限影像內; 填滿的輪廓，裁到該框)"""
    x0, y0 = (max(0, int(v) - margin) for v in outline.min(0))
    x1, y1 = (min(limit, int(v) + margin + 1) for v, limit in zip(outline.max(0), image.shape[1::-1]))
    area = np.zeros((y1 - y0, x1 - x0), np.uint8)
    cv2.fillConvexPoly(area, np.round(outline - (x0, y0)).astype(np.int32), 1)
    return (x0, y0, x1, y1), area


def _on_paper(part: np.ndarray, area: np.ndarray, ink: float, margin: int) -> bool:
    """印章在紙上；照片中的花、手或臉周圍有較暗的東西。`part`：印章顏色的通道。"""
    around = part[(cv2.dilate(area, np.ones((2 * (margin // 2) + 1,) * 2, np.uint8)) > 0) & (area == 0)]
    return bool(np.count_nonzero(around > 0.9 * ink) >= MIN_PAPER * around.size)


def on_page(image: np.ndarray) -> list[Found]:
    """RGB 頁面上每個紅或藍印章，壓在文字或空白紙上，由上至下；框為其像素。

    印章有邊框，或是實心紅墨：其墨幾乎繞輪廓一圈，且內部更多。這些顏色的印刷與手寫只零星碰到輪廓。因此無邊框印章找不到，
    而框與其內文字同為這些顏色的印刷框則會被找到。
    """
    paper = paper_around(image)
    # 筆畫圓圈內的藍黑文字會冒充藍章文字
    found = [Found(box, colour.name) for colour in (RED, replace(BLUE, min_value=RED.min_value))
             for box in _of_colour(image, paper, colour)]
    return sorted(found, key=lambda stamp: (stamp.box[1], stamp.box[0]))


def _of_colour(image: np.ndarray, paper: np.ndarray, colour: Colour) -> list[tuple[int, int, int, int]]:
    side = min(image.shape[:2])
    margin = max(2, round(GAP * side))

    def ink_in(box: tuple[int, int, int, int]) -> np.ndarray:
        x0, y0, x1, y1 = box
        # 延伸超出印章的線屬於表單，不是邊框的一部分
        return _without_rulings(coloured_ink(image, paper, colour, np.s_[y0:y1, x0:x1]), round(0.95 * (x1 - x0)),
                                round(0.95 * (y1 - y0)))

    def is_stamp(outline: np.ndarray, least: float) -> bool:
        short, long = sorted(cv2.minAreaRect(outline.astype(np.float32))[1])
        if short < SMALLEST * side or long > MAX_ELONGATION * short or long > MAX_SIDE * side:
            return False
        box, area = _around(outline, image, margin)
        stamped = ink_in(box) & area
        if not stamped.any() or (colour.closed and stamped.sum() > RING * area.sum()):
            return False
        part = image[box[1]:box[3], box[0]:box[2], colour.channel]
        border, inside = _framed(stamped, area, short)
        return (border >= least and inside >= MIN_INSIDE
                and _on_paper(part, area, float(np.median(part[stamped > 0])), margin))

    found: list[tuple[int, int, int, int]] = []
    for rulings in (True, False):
        # 兩個相碰的章，或章與深色文字邊緣，成為一塊。它可分成多個章且所剩無幾，用此色寫的名字不會
        pieces = [outline for outline in outlines(image, paper, colour, False, rulings, GAP / 4)
                  if is_stamp(outline, WHOLE)]
        for patch in outlines(image, paper, colour, False, rulings):
            box, area = _around(patch, image, margin)
            inside = [piece for piece in pieces if cv2.pointPolygonTest(
                patch.astype(np.float32), [float(at) for at in piece.mean(0)], False) >= 0]
            taken = [patch] if is_stamp(patch, MIN_BORDER) else []
            if len(inside) > len(taken):
                ink = ink_in(box) & area
                if np.count_nonzero(ink[_filled(ink.shape, [piece - box[:2] for piece in inside])]) >= MIN_TAKEN * ink.sum():
                    taken = inside
            for outline in taken:
                low, high = np.floor(outline.min(0)).astype(int), np.ceil(outline.max(0)).astype(int)
                found.append((max(0, int(low[0])), max(0, int(low[1])),
                              min(image.shape[1], int(high[0])), min(image.shape[0], int(high[1]))))
    # 多數印章會被找到多次，且框容納其中內容
    kept: list[tuple[int, int, int, int]] = []
    for box in sorted(found, key=lambda box: (box[0] - box[2]) * (box[3] - box[1])):
        if all(shared(box, other) < MOST * (box[2] - box[0]) * (box[3] - box[1]) for other in kept):
            kept.append(box)
    return kept


def shared(box: Sequence[float], other: Sequence[float]) -> float:
    """兩框的共同面積。"""
    return (max(0.0, min(box[2], other[2]) - max(box[0], other[0]))
            * max(0.0, min(box[3], other[3]) - max(box[1], other[1])))


def _framed(ink: np.ndarray, area: np.ndarray, short: float) -> tuple[float, float]:
    """(輪廓沿線有墨的比例, 邊框內部中墨的比例)"""
    reach = 2 * max(1, round(BORDER * short)) + 1
    contour = cv2.findContours(area, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)[0][0].reshape(-1, 2).astype(np.intp)
    near = cv2.dilate(ink, np.ones((reach, reach), np.uint8))
    deep = 2 * max(1, round(WITHIN * short)) + 1
    within = cv2.erode(area, np.ones((deep, deep), np.uint8), borderType=cv2.BORDER_CONSTANT, borderValue=(0,))
    return (float(near[contour[:, 1], contour[:, 0]].mean()),
            float(np.count_nonzero(ink & within)) / max(1, int(np.count_nonzero(within))))


def over_writing(image: np.ndarray, paper: np.ndarray, colour: Colour = RED) -> list[Stamp]:
    """RGB 頁面上壓在深色文字上的某色印章。"""
    margin = max(2, round(GAP * min(image.shape[:2])))
    stamps = []
    for outline in outlines(image, paper, colour):
        (x0, y0, x1, y1), area = _around(outline, image, margin)
        part = image[y0:y1, x0:x1, colour.channel]
        stamped = (coloured_ink(image, paper, colour, np.s_[y0:y1, x0:x1]) & area) > 0
        if not stamped.any() or (colour.closed and stamped.sum() > RING * area.sum()):
            continue
        if colour.closed:
            inside = cv2.erode(area, np.ones((9, 9), np.uint8)) > 0
            if not inside.any() or (stamped & inside).sum() < INNER * inside.sum():
                continue
        ink = float(np.median(part[stamped]))
        dark = (part < DARK * ink) & (area > 0)
        if colour.closed:  # 其自身墨在此通道是淺的，因此文字是在另兩通道也深者
            crop = image[y0:y1, x0:x1]
            gray = cv2.cvtColor(crop, cv2.COLOR_RGB2GRAY)
            spread = crop.max(2).astype(np.int16) - crop.min(2).astype(np.int16)
            showing = (area > 0) & (part > 0.9 * ink)
            paper_gray = float(np.median(gray[showing])) if showing.any() else 255.0
            dark |= (area > 0) & (gray < UNDER * paper_gray) & (spread < NEUTRAL)
        dark = cv2.bitwise_and(_without_rulings(dark.astype(np.uint8), max(8, max(dark.shape) // 2)), area)
        # 深棕文字邊緣冒充紅墨；印章墨在遠離文字處也找得到
        apart = stamped & (cv2.dilate(dark, np.ones((9, 9), np.uint8)) == 0)
        if (_on_paper(part, area, ink, margin) and dark.sum() >= MIN_DARK * area.sum()
                and apart.sum() >= MIN_APART * area.sum()):
            stamps.append(Stamp((x0, y0, x1, y1), area > 0, dark > 0, ink, colour))
    return stamps


def lift(image: np.ndarray, stamps: list[Stamp]) -> np.ndarray:
    """去掉這些印章墨的頁面副本；其下文字由灰變黑。"""
    page = image.copy()
    margin = max(2, round(GAP * min(image.shape[:2]) / 2))
    for stamp in stamps:
        if stamp.colour.closed:  # 其下文字已染上其顏色，會一併去掉
            continue
        part = page[stamp.at]
        tone = part[..., stamp.colour.channel].astype(np.float32)
        plain = part[(tone >= stamp.ink) & ~stamp.area]
        paper = np.median(plain, axis=0) if len(plain) else np.array([255.0, 255.0, 255.0])
        black = float(np.percentile(tone[stamp.dark], 20))
        light = np.clip((tone - black) / max(1.0, WHITE * stamp.ink - black), 0, 1)[..., None]
        around = cv2.dilate(stamp.area.astype(np.uint8), np.ones((2 * margin + 1,) * 2, np.uint8)) > 0
        part[around] = (light * paper)[around].astype(np.uint8)
    return page


def _filled(shape: tuple[int, ...], polygons: Iterable[np.ndarray]) -> np.ndarray:
    mask = np.zeros(shape[:2], np.uint8)
    for polygon in polygons:
        cv2.fillConvexPoly(mask, np.round(polygon).astype(np.int32), 1)
    return mask > 0


class _Line:
    """頁面上的一行：包含某遮罩的多少。"""

    def __init__(self, polygon: np.ndarray, shape: tuple[int, ...]):
        self.polygon = polygon
        x, y, width, height = cv2.boundingRect(np.round(polygon).astype(np.int32))
        x0, y0 = min(max(0, x), shape[1] - 1), min(max(0, y), shape[0] - 1)
        self.at = np.s_[y0:max(y0 + 1, y + height), x0:max(x0 + 1, x + width)]
        self.mask = _filled((min(shape[0], self.at[0].stop) - y0, min(shape[1], self.at[1].stop) - x0),
                            [polygon - (x0, y0)])
        self.square = min(np.linalg.norm(polygon[0] - polygon[1]), np.linalg.norm(polygon[1] - polygon[2])) ** 2

    def holds(self, mask: np.ndarray) -> int:
        return int(np.count_nonzero(mask[self.at] & self.mask))

    def within(self, mask: np.ndarray, share: float = MOST) -> bool:
        return self.holds(mask) > share * int(np.count_nonzero(self.mask))

    def writing(self, page: np.ndarray, elsewhere: np.ndarray) -> tuple[int, int]:
        """行中的墨像素，以及其中 `elsewhere` 也含有的數量。"""
        red = page[..., 0][self.at].astype(np.int16)
        ink = (red < np.median(red[self.mask]) - 40) & self.mask
        # 窄表格格中行的框會吃進格線，新行沒有
        ink = _without_rulings(ink.astype(np.uint8), max(8, round(0.9 * self.square ** 0.5))) > 0
        return int(np.count_nonzero(ink)), int(np.count_nonzero(ink & elsewhere[self.at]))


def _over_a_line(image: np.ndarray, paper: np.ndarray, stamp: Stamp, lines: list[_Line]) -> bool:
    """頁面上的圖片中或照片中頁面周圍的彩色物，不碰任何行。紅色印刷的行中，字元的深色邊緣會冒充文字。"""
    area, dark = np.zeros(image.shape[:2], bool), np.zeros(image.shape[:2], bool)
    area[stamp.at], dark[stamp.at] = stamp.area, stamp.dark
    touched = [line for line in lines if line.holds(area)]
    if not touched or sum(line.within(area, 0.9) for line in touched) > MOST_LINES:
        return False
    beside = []
    for line in touched:
        rest = line.mask & ~area[line.at]
        if line.holds(dark) > MIN_TOUCH * line.square and np.count_nonzero(rest) > 0.2 * np.count_nonzero(line.mask):
            coloured = (coloured_ink(image, paper, stamp.colour, line.at) > 0) & rest
            black = (image[..., stamp.colour.channel][line.at] < DARK * stamp.ink) & rest
            beside.append(np.count_nonzero(coloured) > max(COLOURED_LINE * np.count_nonzero(rest), np.count_nonzero(black)))
    return not beside or not all(beside)


def _too_high(line: _Line, before: list[_Line], stamps: list[Stamp]) -> bool:
    """重新找到的行是否其實不是行：光線不均時偵測器可能把原印章處的色塊當成一行，內含數列文字。"""
    highest = max(other.square for other in before) ** 0.5
    widest = max(min(stamp.area.shape) for stamp in stamps)
    return bool(line.square ** 0.5 > max(TALLER * highest, widest))


ROI_MAX_SHARE = 0.55  # 所有印章 ROI 的聯集超過頁面此比例時，偵測整頁


def _roi_box(shape: tuple[int, ...], stamps: list[Stamp], before: list[_Line],
             area: np.ndarray) -> tuple[int, int, int, int] | None:
    """所有印章與其碰到的行的加邊聯集；涵蓋頁面多數時為 None。"""
    height, width = shape[:2]
    xs0, ys0, xs1, ys1 = [], [], [], []
    for stamp in stamps:
        x0, y0, x1, y1 = stamp.box
        xs0.append(x0); ys0.append(y0); xs1.append(x1); ys1.append(y1)
    for line in before:
        if line.holds(area):
            xs0.append(line.at[1].start); ys0.append(line.at[0].start)
            xs1.append(line.at[1].stop); ys1.append(line.at[0].stop)
    pad = max(64, round(0.05 * min(height, width)))
    rx0, ry0 = max(0, min(xs0) - pad), max(0, min(ys0) - pad)
    rx1, ry1 = min(width, max(xs1) + pad), min(height, max(ys1) + pad)
    if (rx1 - rx0) * (ry1 - ry0) >= ROI_MAX_SHARE * height * width:
        return None
    return rx0, ry0, rx1, ry1


def separate(image: np.ndarray, polygons: list[np.ndarray], detect: Callable[[np.ndarray], list[np.ndarray]],
             roi: bool = False) -> tuple[np.ndarray, list[np.ndarray], list[Part | None]]:
    """頁面與其上找到的行 -> 裁行用的頁面、行、印章與各行的關係。

    沒有印章壓在行上時全部原樣回傳，且不呼叫 `detect`。`roi=True` 時，只在印章的加邊外框上呼叫 `detect`（小於頁面的
    ROI_MAX_SHARE 時），回傳的多邊形換算回整頁座標。"""
    paper = paper_around(image)
    stamps = [stamp for colour in (RED, BLUE) for stamp in over_writing(image, paper, colour)]
    before = [_Line(polygon, image.shape) for polygon in polygons] if stamps else []
    stamps = [stamp for stamp in stamps if _over_a_line(image, paper, stamp, before)]
    if not stamps:
        return image, polygons, [None] * len(polygons)
    lifted = lift(image, stamps)
    area, dark = np.zeros(image.shape[:2], bool), np.zeros(image.shape[:2], bool)
    for stamp in stamps:
        area[stamp.at] |= stamp.area
        dark[stamp.at] |= stamp.dark
    box = _roi_box(image.shape, stamps, before, area) if roi else None
    if box is not None:
        rx0, ry0, rx1, ry1 = box
        after = [polygon + np.array([rx0, ry0], np.float32) for polygon in detect(lifted[ry0:ry1, rx0:rx1])]
    else:
        after = detect(lifted)

    def under(line: _Line) -> bool:
        return line.holds(dark) > MIN_TOUCH * line.square

    untouched = _filled(image.shape, (line.polygon for line in before if not under(line)))
    again = [line.polygon for line in (_Line(polygon, image.shape) for polygon in after)
             if under(line) and not line.within(untouched) and not _too_high(line, before, stamps)]
    renewed = _filled(image.shape, again)
    lines: list[tuple[np.ndarray, Part | None]] = []
    for line in before:
        part: Part | None = None
        if line.holds(area) or line.holds(renewed):
            ink, found = line.writing(lifted, renewed)
            if found > MOST * ink and ink > MIN_WRITING * line.square:
                continue  # 某個新行有它
            if under(line) and ink - found > MIN_WRITING * line.square:
                part = "over"
            elif line.within(area):
                part = "text"
        lines.append((line.polygon, part))
    lines.extend((polygon, "over") for polygon in again)
    return lifted, [polygon for polygon, _ in lines], [part for _, part in lines]
