"""第 0 階段：把影像檔的內容變成流程讀取的頁面：正立、RGB、8 位元、在紙上。

Pillow 自己的 `convert("RGB")` 對掃描器與螢幕寫出的兩類檔案不足。它丟掉透明度並顯示其下儲存的內容，通常是黑色：透明底上
的文字變成黑底黑字。它還把 16 位元截在 255，留下空白白頁。
"""
from __future__ import annotations

import numpy as np
from PIL import Image, ImageOps

OPAQUE = 128  # 255 為滿分：像素自身顯示比底下多
LIGHT = 128  # 255 為滿分：比此值淺的文字需要深色底才看得見
SMALL = 256  # 用於選底色的副本長邊


def _ground(image: Image.Image) -> int:
    """鋪透明圖片用的灰：白紙；當透明本身是底且其上文字是淺色（為深色頁面做的 logo）時用黑。"""
    shrink = max(1, max(image.size) // SMALL)
    small = image.reduce(shrink) if shrink > 1 else image
    alpha = np.asarray(small.getchannel("A"))
    shown = alpha >= OPAQUE
    if not shown.any() or 2 * np.count_nonzero(shown) > shown.size:  # 透明角落或邊距：周圍是紙
        return 255
    return 0 if float(np.asarray(small.convert("L"))[shown].mean()) > LIGHT else 255


def _on_paper(image: Image.Image) -> Image.Image:
    """帶 alpha 通道的影像 -> RGB，鋪在能顯示其文字的底上。"""
    alpha = image.getchannel("A")
    if alpha.getextrema()[0] == 255:  # 空無內容的 alpha 通道，多數截圖皆如此
        return image.convert("RGB")
    page = Image.new("RGB", image.size, (_ground(image),) * 3)
    page.paste(image.convert("RGB"), mask=alpha)
    return page


def _eight_bits(image: Image.Image) -> Image.Image:
    """超過 8 位元或浮點的灰階 -> 8 位元。由檔案實際使用的階調決定：16 位元檔中常見 12 位元，截掉 8 位元會讓頁面幾乎
    全黑。"""
    levels = np.asarray(image)
    if image.mode == "F":
        levels = np.nan_to_num(levels, nan=0.0, posinf=0.0, neginf=0.0)
        highest = float(levels.max(initial=0.0))
        if highest <= 1.0:  # 0 到 1
            return Image.fromarray(np.clip(np.rint(levels * 255), 0, 255).astype(np.uint8))
        levels = np.clip(levels, 0, 2.0 ** 31 - 1).astype(np.int32)
    # 能容納最亮階調的最小整數位元數；低於 0 的階調為黑
    bits = max(8, int(levels.max(initial=0)).bit_length())
    return Image.fromarray((np.clip(levels, 0, None) >> (bits - 8)).astype(np.uint8))


def to_rgb(image: Image.Image) -> Image.Image:
    """開啟的影像 -> 8 位元 RGB 影像，依其 EXIF 標籤旋轉。

    透明鋪在紙上，超過 8 位元的階調降到 8 位元，其他模式（palette、CMYK、1 位元、灰階）依 Pillow 的處理。"""
    image = ImageOps.exif_transpose(image)
    if image.mode in ("P", "L", "RGB") and "transparency" in image.info:  # 代表「此處什麼都沒有」的顏色
        image = image.convert("RGBA")
    if image.mode in ("RGBa", "La"):  # 顏色已乘上 alpha
        image = image.convert("RGBA" if image.mode == "RGBa" else "LA")
    if image.mode in ("RGBA", "LA", "PA"):
        return _on_paper(image if image.mode != "PA" else image.convert("RGBA"))
    if image.mode == "F" or image.mode.startswith("I"):  # I, I;16, I;16L, I;16B, I;16N
        image = _eight_bits(image)
    return image.convert("RGB")
