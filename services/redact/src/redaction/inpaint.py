"""抹掉一個框，使它看起來像空白紙：框下的內容以周圍的內容取代。

舊像素一點都不保留，也不用來產生新像素：紙張取樣自框周圍的邊緣區，並排除所有正在抹除的框，所以相鄰欄位絕不
會被抹進來。平整的紙用它自己的顏色填滿；有紋理或陰影的背景由 OpenCV 的 Telea 修補填滿，把周圍向內延伸。
黑框會告訴下一個讀頁面的人那裡移除過東西、在哪裡；這個不會，而且保留表單的線與格子，讓之後的 OCR 能繞著讀。

為了不露出框的位置做了兩件事。JPEG 在筆畫周圍留下的淡波紋，會超出任何貼合筆畫的框幾個像素，若留下就像字的
陰影：框周圍略偏離紙張亮度、且從框不穿過墨跡就能到達的像素，也改成紙。穿過框的表格線則不動：由呼叫端指出
是哪些。
"""
from __future__ import annotations

import cv2
import numpy as np
from PIL import Image

from redaction.shapes import Box, Mask

RING = 8  # 框周圍取樣的邊緣像素寬度
MIN_SAMPLE = 24  # 框周圍紙張像素少於此值時，改取樣整頁
FLAT = 3  # 亮度離散度（四分位距）在此值以內視為平整紙張
INK = 40  # 比紙暗或亮這麼多的像素是墨跡，不是紙
RADIUS = 5  # Telea 修補的鄰域大小（像素）
LARGE = 200_000  # 大於這麼多像素的洞直接平塗，因為修補照片本來就會糊
FRINGE = 4  # 超出框多遠範圍內的筆畫波紋會清掉（像素）
FAINT = 8  # 偏離紙這麼多且小於 INK 的像素是波紋；而且至少是顆粒度的這麼多倍...
GRAIN = 3.0  # ...（紙張亮度的標準差），使紙本身的紋理保持原樣
SHIELD = 2  # 墨跡周圍不當作波紋的像素數：它們是墨跡的柔邊


def fringe(bright: np.ndarray, hole: Mask, box: Box, level: float, limit: float, lines: Mask | None) -> Mask:
    """`box` 的 FRINGE 範圍內屬於波紋的像素：偏離紙張亮度超過 `limit`，但不是墨（或其邊緣），且從框不經過墨
    就能到達。`box` 使用陣列座標（頁面的一個窗口）；`hole` 含所有正在抹除的框，包含本框。"""
    height, width = bright.shape
    x0, y0, x1, y1 = box
    off = np.abs(bright.astype(np.int16) - level)
    ink = ((off > INK) & ~hole) | (lines if lines is not None else False)
    shield = cv2.dilate(ink.astype(np.uint8), np.ones((2 * SHIELD + 1,) * 2, np.uint8)).astype(bool)
    near = np.zeros((height, width), bool)
    near[max(0, y0 - FRINGE):min(height, y1 + FRINGE), max(0, x0 - FRINGE):min(width, x1 + FRINGE)] = True
    inside = np.zeros((height, width), bool)
    inside[y0:y1, x0:x1] = True
    open_ground = (near & ~shield & ~hole) | inside
    _, labels = cv2.connectedComponents(open_ground.astype(np.uint8), connectivity=4)
    touching = np.unique(labels[inside])
    reached = np.isin(labels, touching[touching > 0])  # 與框相連的底
    return reached & ~inside & (off > limit) & (off <= INK)


def erase(image: Image.Image, boxes: list[Box], table: Mask | None = None, lines: Mask | None = None) -> Image.Image:
    """回傳框看起來像周圍紙張的新影像。和 `paint` 一樣只由像素建立。`table` 標記的像素（穿過框的表格線）不
    改動；`lines` 是頁面所有表格線，框周圍清波紋時不清它們。"""
    source = np.asarray(image.convert("RGB"))
    height, width = source.shape[:2]
    clipped = [(max(0, x0), max(0, y0), min(width, x1), min(height, y1)) for x0, y0, x1, y1 in boxes]
    clipped = [box for box in clipped if box[0] < box[2] and box[1] < box[3]]
    hole = np.zeros((height, width), bool)
    for x0, y0, x1, y1 in clipped:
        hole[y0:y1, x0:x1] = True
    out = source.copy()
    if not clipped:
        return Image.fromarray(out)

    bright = cv2.cvtColor(source, cv2.COLOR_RGB2GRAY)
    page = source[~hole]  # 所有不會被抹除的像素，用於周圍沒有紙的框
    page_colour = np.median(page, axis=0) if len(page) else np.array([255, 255, 255])

    for x0, y0, x1, y1 in clipped:
        rx0, ry0, rx1, ry1 = max(0, x0 - RING), max(0, y0 - RING), min(width, x1 + RING), min(height, y1 + RING)
        keep = ~hole[ry0:ry1, rx0:rx1]
        around = source[ry0:ry1, rx0:rx1][keep]
        if len(around) < MIN_SAMPLE:
            out[y0:y1, x0:x1] = page_colour
            continue
        sample = bright[ry0:ry1, rx0:rx1][keep]
        low, high = np.percentile(sample, (25, 75))
        level = float(np.median(sample))
        # 框周圍的波紋，一併改成紙（表格線絕不是由它構成）
        ripple = fringe(bright[ry0:ry1, rx0:rx1], hole[ry0:ry1, rx0:rx1], (x0 - rx0, y0 - ry0, x1 - rx0, y1 - ry0),
                        level, max(FAINT, GRAIN * float(high - low) / 1.349),
                        None if lines is None else lines[ry0:ry1, rx0:rx1])
        if high - low <= FLAT or (x1 - x0) * (y1 - y0) > LARGE:
            out[y0:y1, x0:x1] = np.median(around, axis=0)
            out[ry0:ry1, rx0:rx1][ripple] = np.median(around, axis=0)
            continue
        # 有紋理的紙：從邊緣區修補。每個框都算洞，讓被抹的像素不被使用；邊緣區的每一筆墨跡也算洞，
        # 例如表格線，否則會被帶進洞裡
        margin = RING + RADIUS
        cx0, cy0, cx1, cy1 = max(0, x0 - margin), max(0, y0 - margin), min(width, x1 + margin), min(height, y1 + margin)
        crop_bright = bright[cy0:cy1, cx0:cx1].astype(np.int16)
        ink = np.abs(crop_bright - int(level)) > INK
        mask = hole[cy0:cy1, cx0:cx1] | cv2.dilate(ink.astype(np.uint8), np.ones((3, 3), np.uint8)).astype(bool)
        mask[ry0 - cy0:ry1 - cy0, rx0 - cx0:rx1 - cx0] |= ripple
        patch = cv2.inpaint(np.ascontiguousarray(source[cy0:cy1, cx0:cx1]), mask.astype(np.uint8) * 255, RADIUS,
                            cv2.INPAINT_TELEA)
        out[y0:y1, x0:x1] = patch[y0 - cy0:y1 - cy0, x0 - cx0:x1 - cx0]
        out[ry0:ry1, rx0:rx1][ripple] = patch[ry0 - cy0:ry1 - cy0, rx0 - cx0:rx1 - cx0][ripple]
    if table is not None:
        out[table] = source[table]
    return Image.fromarray(out)
