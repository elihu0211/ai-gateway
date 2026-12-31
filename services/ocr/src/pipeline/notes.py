"""頁面上的便利貼：單一淺而清晰顏色、直邊的色塊。上面寫的字不屬於底下紙張的任何列、表格或欄位。

只依顏色與形狀尋找，不用模型。色紙不是便利貼（它是整頁）；有色底的表頭（周圍有格線或含多個儲存格）、高如一行印刷的螢光筆
劃、實心墨的淡色印章（字元是紙底）也不是。印刷螢光底、淡色按鈕與照片也不是：便利貼色塊幾乎整片是自身淺色，且該顏色即使最
淡處也保持清晰。
"""
from __future__ import annotations

import cv2
import numpy as np

from pipeline.detector import crop_line, order_corners

WORKING_SIDE = 1600  # 搜尋時頁面縮小後的長邊
MIN_SATURATION, MIN_VALUE = 26, 140  # 255 為滿分，白紙上：粉彩色，淺到能寫字
HUE_SPREAD = 9  # 180 為滿分：便利貼紙只有一種顏色
SHORT_SIDE, LONG_SIDE = 0.022, 0.4  # 頁面長邊的比例
FILLED = 0.9  # 色塊填滿其矩形的比例
PAPER = 0.8  # 色塊中便利貼自身淺色的比例
EVEN = 30  # 255 為滿分：第 20 百分位的飽和度；印刷、淡水彩與照片低於此
VIVID = 110  # 255 為滿分：飽和度中位數；印刷色條比便利貼紙更強
INK = 0.08  # 色塊中深色比例：QR code，而非便利貼上的字
CARVED = 0.05  # 內部與其餘一樣淺但顏色不到一半的比例：印章中挖出的字元
RULED = 0.5  # 某邊有深色格線沿線的比例：儲存格底色
DARK = 110  # 255 為滿分：格線或文字
CELLS = 3  # 其文字分成這麼多並排片段：表頭
MARGIN = 5  # 色塊周圍仍算屬於它的格線像素距離


def _ruled(dark: np.ndarray) -> bool:
    """是否有深色線沿色塊某邊或穿過它。壓在表格上的便利貼會遮住格線，格線止於其邊。"""
    for ink in (dark, np.ascontiguousarray(dark.T)):
        length = ink.shape[1] - 2 * MARGIN
        piece = max(8, length // 5)
        ink = np.pad(ink, ((0, 0), (piece, piece)))  # OpenCV 把影像外視為墨
        across = cv2.morphologyEx(ink, cv2.MORPH_OPEN, np.ones((1, piece), np.uint8))
        if cv2.dilate(across, np.ones((5, 1), np.uint8)).sum(1).max() >= RULED * length:
            return True
    return False


def _cells(dark: np.ndarray) -> int:
    """並排且間距大於色塊高度的文字片段：表頭標籤。"""
    inside = dark[2 * MARGIN:-2 * MARGIN, 2 * MARGIN:-2 * MARGIN]
    ink = inside.any(0).astype(np.uint8)[None]
    gap = max(3, inside.shape[0])
    joined = cv2.morphologyEx(np.pad(ink, ((0, 0), (gap, gap))), cv2.MORPH_CLOSE, np.ones((1, gap), np.uint8))[0]
    return int(np.count_nonzero(np.diff(joined.astype(np.int8)) == 1))


def find(image: np.ndarray) -> list[np.ndarray]:
    """扶正 RGB 頁面上的便利貼，以其像素座標中的四點多邊形表示，由上至下。"""
    height, width = image.shape[:2]
    shrink = min(1.0, WORKING_SIDE / max(height, width))
    small = image if shrink == 1 else cv2.resize(image, (max(1, round(width * shrink)), max(1, round(height * shrink))),
                                                 interpolation=cv2.INTER_AREA)
    hue, saturation, value = cv2.split(cv2.cvtColor(small, cv2.COLOR_RGB2HSV))
    coloured = ((saturation >= MIN_SATURATION) & (value >= MIN_VALUE)).astype(np.uint8)
    longest = max(small.shape[:2])
    if not coloured.any() or coloured.mean() > 0.5:  # 色紙
        return []
    coloured = cv2.morphologyEx(coloured, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    size = max(3, round(0.008 * longest))  # 蓋過便利貼上的字
    joined = cv2.morphologyEx(coloured, cv2.MORPH_CLOSE, np.ones((size, size), np.uint8))
    joined = cv2.morphologyEx(joined, cv2.MORPH_OPEN, np.ones((size, size), np.uint8))
    found: list[np.ndarray] = []
    for contour in cv2.findContours(joined, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]:
        centre, sides, angle = cv2.minAreaRect(contour)
        if not (min(sides) >= SHORT_SIDE * longest and max(sides) <= LONG_SIDE * longest):
            continue
        if cv2.contourArea(contour) < FILLED * sides[0] * sides[1]:
            continue
        x, y, across, down = cv2.boundingRect(contour)
        tones = hue[y:y + down, x:x + across][coloured[y:y + down, x:x + across] > 0].astype(np.int16)
        apart = np.abs((tones - int(np.median(tones)) + 90) % 180 - 90)  # 色相是一個圓
        if float(np.percentile(apart, 80)) > HUE_SPREAD:
            continue
        wider = order_corners(cv2.boxPoints((centre, (sides[0] + 2 * MARGIN, sides[1] + 2 * MARGIN), angle)))
        around = (cv2.cvtColor(crop_line(small, wider), cv2.COLOR_RGB2GRAY) < DARK).astype(np.uint8)
        if not _ruled(around) and _cells(around) < CELLS:
            polygon = order_corners(cv2.boxPoints((centre, sides, angle))) / np.float32(shrink)
            # 縮小後倖存的格線可能消失；在原頁面上再看一次
            wide = order_corners(cv2.boxPoints(((centre[0] / shrink, centre[1] / shrink),
                                                (sides[0] / shrink + 2 * MARGIN, sides[1] / shrink + 2 * MARGIN), angle)))
            full = (cv2.cvtColor(crop_line(image, wide), cv2.COLOR_RGB2GRAY) < DARK).astype(np.uint8)
            if not _ruled(full) and _paper(image, polygon):
                found.append(polygon)
    return sorted(found, key=lambda polygon: (float(polygon[:, 1].min()), float(polygon[:, 0].min())))


def _paper(image: np.ndarray, polygon: np.ndarray) -> bool:
    """色塊是否為單一淺色，而非有空隙的螢光底、淡按鈕、印章或照片。"""
    mask = np.zeros(image.shape[:2], np.uint8)
    cv2.fillConvexPoly(mask, np.round(polygon).astype(np.int32), 1)
    hsv = cv2.cvtColor(image, cv2.COLOR_RGB2HSV)
    pixels = hsv[mask > 0]
    if not len(pixels):
        return False
    rim = 2 * round(0.06 * float(min(np.linalg.norm(polygon[0] - polygon[1]), np.linalg.norm(polygon[1] - polygon[2])))) + 1
    inside = hsv[cv2.erode(mask, np.ones((rim, rim), np.uint8)) > 0].astype(np.int16)
    _, colour, light = np.median(inside, axis=0) if len(inside) else (0, 0, 0)
    if np.count_nonzero((inside[:, 1] < 0.5 * colour) & (inside[:, 2] >= light - 5)) > CARVED * len(inside):
        return False
    coloured = (pixels[:, 1] >= MIN_SATURATION) & (pixels[:, 2] >= MIN_VALUE)
    gray = cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)[mask > 0]
    return bool(coloured.mean() >= PAPER and float(np.percentile(pixels[:, 1], 20)) >= EVEN
                and float(np.median(pixels[:, 1])) <= VIVID and float((gray < DARK).mean()) <= INK)
