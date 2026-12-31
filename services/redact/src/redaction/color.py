"""紅色墨跡：紅色的印章與戳記。

只靠顏色找，不用模型：臺灣的公司章或個人章幾乎都是紅色，版面模型也無法認出每一個。找到的是一塊緊密的紅色
區域，大到足以是印章。這也會抓到紅色標誌或整段紅字；抓不到藍色或黑色的章。
"""
from __future__ import annotations

import math

import cv2
import numpy as np
from numpy.typing import NDArray
from PIL import Image

from redaction.shapes import Box, Ink

# OpenCV 的色相範圍是 0 到 179，紅色跨在兩端，所以窗口取最前 8 級與最後 7 級：
# 即距純紅 16 度內。放寬會納入皮膚與木頭的橘、棕色。褪色的章仍是紅的但偏淡，
# 所以飽和度下限不高；明度下限用來排除陰影。
HUE_LOW, HUE_HIGH = 8, 172
MIN_SATURATION, MIN_VALUE = 100, 60

WORKING_SIDE = 1000  # 搜尋前把頁面長邊縮到此值：重要的是形狀
MIN_SIDE = 0.03  # 印章在兩個方向上至少占頁面短邊的這個比例
MAX_ELONGATION = 4  # 長寬比不超過此值：一行紅字會長得多
MIN_INK = 0.04  # 區塊中紅墨所占比例：印章筆畫稀疏，但不會稀疏到這種程度
MAX_AREA = 0.5  # 占頁面比例：整頁都紅的頁面上沒有印章


def red_ink(hsv: NDArray[np.uint8]) -> Ink:
    """像素（OpenCV 的 HSV）紅到足以是印章墨色者為 255，否則為 0。"""
    low = cv2.inRange(hsv, (0, MIN_SATURATION, MIN_VALUE), (HUE_LOW, 255, 255))
    high = cv2.inRange(hsv, (HUE_HIGH, MIN_SATURATION, MIN_VALUE), (179, 255, 255))
    return np.asarray(cv2.bitwise_or(low, high), dtype=np.uint8)


def red_boxes(image: Image.Image) -> list[Box]:
    """`image` 上大到足以是印章的緊密紅墨區塊，以像素框表示。"""
    width, height = image.size
    shrink = min(1.0, WORKING_SIDE / max(width, height))
    small = image.convert("RGB")
    if shrink < 1:
        small = small.resize((max(1, round(width * shrink)), max(1, round(height * shrink))), Image.Resampling.BOX)
    red = red_ink(np.asarray(cv2.cvtColor(np.asarray(small), cv2.COLOR_RGB2HSV), dtype=np.uint8))

    h, w = red.shape
    # 一枚章的外圈、字與星是分開的：把相距約頁面 1.5% 內的部分接起來
    gap = max(2, round(0.015 * min(h, w)))
    joined = cv2.morphologyEx(red, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * gap + 1,) * 2))
    count, _, found_stats, _ = cv2.connectedComponentsWithStats(joined, connectivity=8)
    stats = np.asarray(found_stats, dtype=np.int64)  # 每個區塊一列：x、y、寬、高、面積

    found: list[Box] = []
    for i in range(1, count):
        x, y, bw, bh, _ = (int(v) for v in stats[i])
        if min(bw, bh) < MIN_SIDE * min(h, w) or max(bw, bh) > MAX_ELONGATION * min(bw, bh):
            continue
        if bw * bh > MAX_AREA * h * w:
            continue
        if cv2.countNonZero(red[y:y + bh, x:x + bw]) < MIN_INK * bw * bh:
            continue
        # 換回頁面像素，向外取整；閉運算沒有讓區塊超出其墨跡
        found.append((max(0, math.floor(x / shrink)), max(0, math.floor(y / shrink)),
                      min(width, math.ceil((x + bw) / shrink)), min(height, math.ceil((y + bh) / shrink))))
    # 位在另一區塊內的區塊（閉運算沒接到的圈中星）本來就會隨外圈一起塗掉
    found = [box for box in found if not any(other != box and other[0] <= box[0] and other[1] <= box[1]
                                             and other[2] >= box[2] and other[3] >= box[3] for other in found)]
    return sorted(found, key=lambda box: (box[1], box[0]))
