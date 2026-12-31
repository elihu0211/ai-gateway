"""表格的線：表單的骨架，抹除欄位時不能切斷的部分。

格線是長、細、直的墨線。長而細，讓它區別於字形與深色塊；直，則區別於簽名。紅墨排除在外，讓章的外框不被
當成線。

用它做兩件事，都只針對文字。圍著值擴大的框停在格線處，不越過它進入下一格（`fence`）。兩端都超出框的格線在
框穿過處不抹除（`protected`）：它屬於表格。起點或終點在框內的（例如大字的筆畫）則不是：它是被抹除內容的
一部分。
"""
from __future__ import annotations

from typing import NamedTuple

import cv2
import numpy as np
from numpy.typing import NDArray
from PIL import Image

from redaction.color import red_ink
from redaction.shapes import Box, Mask

MIN_LENGTH = 0.03  # 格線至少為頁面長邊的這個比例長...
MIN_LENGTH_PIXELS = 24  # ...且絕不短於此值
MAX_THICKNESS = 0.004  # 粗細最多為這個比例：更粗的是色條或色塊，不是線
MIN_THICKNESS_PIXELS = 3
CONTRAST = 30  # 墨比旁邊的紙暗這麼多（亮度）：淺灰線也算
SPAN = 0.5  # 格線沿框延伸至少這個比例時，才把框圍住
WINDOW = 8  # 在寬度為最粗線這麼多倍的窗口中找紙


class Rulings(NamedTuple):
    """橫跨頁面與縱貫頁面的線的像素，各連同接觸它們的紙像素（即筆畫的柔邊）。"""
    horizontal: Mask
    vertical: Mask

    @property
    def both(self) -> Mask:
        return self.horizontal | self.vertical


def rulings(image: Image.Image) -> Rulings:
    """頁面的表格線。"""
    rgb = np.asarray(image.convert("RGB"), dtype=np.uint8)
    gray = np.asarray(cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY), dtype=np.uint8)
    height, width = gray.shape
    longest = max(height, width)
    length = max(MIN_LENGTH_PIXELS, round(MIN_LENGTH * longest))
    thick = max(MIN_THICKNESS_PIXELS, round(MAX_THICKNESS * longest))
    # 沒有墨時紙的樣子：閉運算填掉所有比窗口細的深色筆畫。窗口
    # 比線寬大得多，讓穿過粗體字或墨塊的線仍是暗的
    window = np.ones((WINDOW * thick + 1,) * 2, np.uint8)
    paper = np.asarray(cv2.morphologyEx(gray, cv2.MORPH_CLOSE, window), dtype=np.int16)
    dark = (paper - gray.astype(np.int16)) > CONTRAST
    red = red_ink(np.asarray(cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV), dtype=np.uint8)) > 0
    ink: NDArray[np.uint8] = (dark & ~red).astype(np.uint8)

    def along(strip: tuple[int, int], block: tuple[int, int]) -> Mask:
        """墨形成長度達 `strip`、且不屬於厚度達 `block` 之色塊的條狀處。"""
        kernel = cv2.getStructuringElement
        strokes = np.asarray(cv2.morphologyEx(ink, cv2.MORPH_OPEN, kernel(cv2.MORPH_RECT, strip)), dtype=np.uint8)
        blocks = np.asarray(cv2.morphologyEx(ink, cv2.MORPH_OPEN, kernel(cv2.MORPH_RECT, block)), dtype=np.uint8)
        lines = strokes & (1 - blocks)
        edge = np.asarray(cv2.dilate(lines, np.ones((3, 3), np.uint8)), dtype=np.uint8) & (1 - ink)
        return (lines | edge).astype(bool)

    return Rulings(horizontal=along((length, 1), (length, thick + 1)), vertical=along((1, length), (thick + 1, length)))


def fence(core: Box, grown: Box, lines: Rulings) -> Box:
    """`grown` 是在 `core` 外加邊距形成的框；若沿某一邊的格線落在邊距內，就把該邊收回。邊距是為了不切掉筆畫，
    不是為了塗到下一格上。"""
    cx0, cy0, cx1, cy1 = core
    gx0, gy0, gx1, gy1 = grown
    both = lines.both

    def ruled(band: Mask) -> bool:
        return band.size > 0 and float(band.mean()) >= SPAN

    x0, y0, x1, y1 = gx0, gy0, gx1, gy1
    for y in range(cy0 - 1, gy0 - 1, -1):  # 從 core 往上，一次一列
        if ruled(both[y:y + 1, cx0:cx1]):
            y0 = y + 1
            break
    for y in range(cy1, gy1):
        if ruled(both[y:y + 1, cx0:cx1]):
            y1 = y
            break
    for x in range(cx0 - 1, gx0 - 1, -1):
        if ruled(both[cy0:cy1, x:x + 1]):
            x0 = x + 1
            break
    for x in range(cx1, gx1):
        if ruled(both[cy0:cy1, x:x + 1]):
            x1 = x
            break
    return x0, y0, x1, y1


def protected(lines: Rulings, boxes: list[Box]) -> Mask:
    """框內屬於兩端都超出框之格線的像素。"""
    keep = np.zeros(lines.horizontal.shape, dtype=bool)
    for mask, horizontal in ((lines.horizontal, True), (lines.vertical, False)):
        count, labels, stats, _ = cv2.connectedComponentsWithStats(mask.astype(np.uint8), connectivity=8)
        if count <= 1:
            continue
        found = np.asarray(labels)
        sizes = np.asarray(stats, dtype=np.int64)
        for x0, y0, x1, y1 in boxes:
            inside = found[y0:y1, x0:x1]
            for label in np.unique(inside):
                if label == 0:
                    continue
                x, y, w, h = (int(v) for v in sizes[label][:4])
                beyond = (x < x0 and x + w > x1) if horizontal else (y < y0 and y + h > y1)
                if beyond:
                    keep[y0:y1, x0:x1] |= inside == label
    return keep
