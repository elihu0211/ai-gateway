"""本套件各模組共用的型別。"""
from __future__ import annotations

from collections.abc import Callable

import numpy as np
from numpy.typing import NDArray
from PIL import Image

Box = tuple[int, int, int, int]  # 像素的 x0, y0, x1, y1；不含右緣與下緣
Polygon = tuple[tuple[int, int], ...]  # 讀取結果給出的字元四角
Gray = NDArray[np.int16]  # 頁面每個像素的亮度，帶正負號使差值不會繞回
Mask = NDArray[np.bool_]
Ink = NDArray[np.uint8]  # OpenCV 產生的遮罩：有墨處 255，無墨處 0
Detector = Callable[[Image.Image, list[str]], list[tuple[str, Box]]]  # 一張圖中的人臉與條碼
