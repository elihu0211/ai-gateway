"""把框從影像上塗掉。"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from functools import reduce
from typing import TYPE_CHECKING

import numpy as np
from PIL import Image, ImageDraw, ImageOps

from redaction.inpaint import erase
from redaction.plan import FILLS, NOTHING, Finding, Options, is_fill, plan, together, vision_boxes
from redaction.rulings import protected, rulings
from redaction.shapes import Box, Detector, Mask

if TYPE_CHECKING:
    from aigw_client import Reading

    Other = tuple[Reading, Mapping[str, Sequence[str]]]  # 同一張圖的另一次讀取，以及從中「得知」的內容


class SizeMismatch(ValueError):
    """讀取結果對應的圖片尺寸和本圖不同。"""


def upright(image: Image.Image) -> Image.Image:
    """OCR 服務讀取前會套用 EXIF 方向，所以它的框是這個方向。"""
    return ImageOps.exif_transpose(image)


def paint(image: Image.Image, boxes: list[Box], fill: str = "black", keep: Mask | None = None,
          lines: Mask | None = None) -> Image.Image:
    """回傳框以 `fill` 的純黑或 `#RRGGBB` 顏色塗滿的新影像；`fill` 為 "background" 時則做成像周圍的紙。只由
    像素建立：沒有 EXIF、沒有文字區塊，沒有可能遮藏下層內容的 alpha 通道。`keep` 標記的像素（穿過框的表格線）
    保持原樣；`lines` 是頁面所有表格線，背景填補時框周圍也不動它們。"""
    if not is_fill(fill):
        raise ValueError(f"fill is one of {', '.join(FILLS)}, or #RRGGBB")
    if fill == "background":
        return erase(image, boxes, keep, lines)
    clean = Image.new("RGB", image.size, "white")
    clean.paste(image.convert("RGB"))
    draw = ImageDraw.Draw(clean)
    for box in boxes:
        draw.rectangle(box, fill=fill)
    if keep is not None:
        out = np.asarray(clean).copy()
        out[keep] = np.asarray(image.convert("RGB"))[keep]
        return Image.fromarray(out)
    return clean


def _checked(image: Image.Image, reading: Reading) -> Image.Image:
    """框所屬的圖片。其他尺寸圖片的讀取結果會被拒絕：它的框會塗錯位置而讓資料露出。"""
    image = upright(image)
    if image.size != (reading.width, reading.height):
        raise SizeMismatch(f"the reading is of a {reading.width}x{reading.height} image, this one is "
                           f"{image.width}x{image.height}")
    return image


def analyze(image: Image.Image, reading: Reading, options: Options = Options(),
            detect: Detector = vision_boxes, told: Mapping[str, Sequence[str]] = NOTHING,
            also: Sequence[Other] = ()) -> list[Finding]:
    """（影像, 同一影像的讀取結果）-> 會塗掉什麼，但不實際塗。`also` 是該影像的其他讀取結果：各自照單獨處理
    的方式規劃，兩者都找到的只列一次。"""
    for other, _ in also:
        _checked(image, other)
    image = _checked(image, reading)
    return reduce(together, [plan(image, each, options, detect, told=known)
                             for each, known in ((reading, told), *also)])


def redact(image: Image.Image, reading: Reading, options: Options = Options(),
           detect: Detector = vision_boxes, told: Mapping[str, Sequence[str]] = NOTHING,
           also: Sequence[Other] = ()) -> tuple[Image.Image, list[Finding]]:
    """（影像, 同一影像的讀取結果）->（塗掉資料後的影像, 找到什麼）。`also` 同 analyze()。"""
    for other, _ in also:
        _checked(image, other)
    image = _checked(image, reading)
    lines = rulings(image)
    found = [plan(image, each, options, detect, lines, known) for each, known in ((reading, told), *also)]
    painted = image
    for findings in found:  # 各次讀取照單獨處理的方式作用於同一張圖：沒有一次會撤銷另一次塗的
        # 穿過文字框的表格線屬於表格，保留；在印章、圖片、人臉或條碼內絕不保留，
        # 那些線可能是它們的筆畫
        keep = protected(lines, [finding.box for finding in findings if finding.source in ("text", "review")])
        painted = paint(painted, [finding.box for finding in findings], options.fill, keep, lines.both)
    return painted, reduce(together, found)
