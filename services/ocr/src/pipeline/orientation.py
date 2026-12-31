"""頁面哪邊朝上：0、90、180 或 270 度（PP-LCNet 分類器，CPU）。

沒有它，橫掃或倒置掃描的頁面，不論行讀取器或完整模型都讀成雜訊。

分類器認得行沿頁邊的頁面。對斜放頁面（如照片）常沒把握，有時確信正立頁面倒立，因此這類頁面先扶平再給它看。它對某些放正的
頁面也會確信地判錯，例如由相似行組成的清單：頁面旋轉前，由行讀取器對閱讀方向表態。
"""
from __future__ import annotations

from pathlib import Path
from typing import Callable

import cv2
import numpy as np

from pipeline.detector import MEAN, STD, cpu_session, crop_line, infer, is_vertical
from pipeline.preprocess.stages.geometry import SLANTED, rotated, slant
from pipeline.versions import version_of
from recognizers.base import LineRead

PAGE_ANGLES = (0, 90, 180, 270)  # 使頁面轉正的逆時針旋轉度數
# 文字框少於此數不算頁面：單一行或欄上分類器常確信地判錯
PAGE_LINES = 3
# 彼此距離小於這麼多文字高度的文字框屬於同一區塊
BLOCK_GAP = 3.0
# 覆蓋頁面少於此比例的文字區塊是紙上的小紙條，不是印刷頁面
SLIP_SHARE = 0.25
# 傾斜頁面在扶平前縮到每邊這麼多像素：容納它的畫布最大為頁面兩倍，而分類器讀其每邊 224 像素
LEVELLED_SIDE = 2048
# 頁面旋轉前，其中這麼多行兩個方向各讀一次，按相對高度最長者優先
LINES_READ = 12
# 行的反方向讀法平均字元信心達此值且比分類器所指方向高出這麼多時，推翻分類器：高行要被讀成向上行需要這樣的條件。在合成
# 頁面上，分類器正確時反方向從未讀得更好，判錯半圈時則領先 0.33 以上
READS, LEAD = 0.75, 0.25


def largest_block(lines: list[np.ndarray]) -> list[np.ndarray]:
    """聚在一起的最多文字框。框的短邊是其文字高度，因此橫躺頁面也成立。"""
    corners = np.array([[*line.min(0), *line.max(0)] for line in lines])
    low, high = corners[:, :2], corners[:, 2:]
    reach = BLOCK_GAP * float(np.median((high - low).min(1)))
    near = ((low[:, None] - reach <= high[None]) & (low[None] - reach <= high[:, None])).all(2)
    blocks, left = [], set(range(len(lines)))
    while left:
        block = [left.pop()]
        for index in block:  # 走訪時會增長
            found = [other for other in left if near[index, other]]
            left.difference_update(found)
            block.extend(found)
        blocks.append(sorted(block))
    return [lines[index] for index in max(blocks, key=len)]


def level(image: np.ndarray, lines: list[np.ndarray]) -> tuple[np.ndarray, list[np.ndarray]]:
    """行沿頁邊的頁面及其上的行；已如此時原樣回傳。只去除傾斜：四種朝向仍待判定。為此旋轉的頁面回傳時可能較小，僅供判斷而非
    讀取。"""
    angle = slant(lines)
    if len(lines) < PAGE_LINES or abs(angle) < SLANTED:
        return image, lines
    scale = min(1.0, LEVELLED_SIDE / max(image.shape[:2]))
    if scale < 1:
        image = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    turned, matrix = rotated(image, angle)
    return turned, [(line * scale @ matrix[:2, :2].T + matrix[:2, 2]).astype(np.float32) for line in lines]


def stretch(line: np.ndarray) -> float:
    """文字框長為高的倍數。"""
    one, other = np.linalg.norm(line[1] - line[0]), np.linalg.norm(line[3] - line[0])
    return float(max(one, other) / max(1.0, min(one, other)))


class Orientation:
    def __init__(self, folder: Path, threads: int, detector: Callable[[np.ndarray], list],
                 reader: Callable[[list[np.ndarray]], list[LineRead]], confidence: float = 0.8):
        self.version = version_of(folder / "inference.onnx")
        self.session = cpu_session(folder / "inference.onnx", threads)
        self.detector, self.reader, self.confidence = detector, reader, confidence

    def scores(self, image: np.ndarray) -> np.ndarray:
        """PAGE_ANGLES 各角度的可能性。分類器看影像中央的正方形。"""
        height, width = image.shape[:2]
        scale = 256 / min(height, width)
        small = cv2.resize(image, (max(224, round(width * scale)), max(224, round(height * scale))),
                           interpolation=cv2.INTER_AREA)
        top, left = (small.shape[0] - 224) // 2, (small.shape[1] - 224) // 2
        pixels = (small[top:top + 224, left:left + 224].astype(np.float32) / 255 - MEAN) / STD
        return infer(self.session, {self.session.get_inputs()[0].name: pixels.transpose(2, 0, 1)[None]})[0][0]

    def scores_of(self, image: np.ndarray, lines: list[np.ndarray]) -> np.ndarray:
        """頁面中含這些文字框部分的 `scores`。"""
        points = np.concatenate(lines)
        left, top = np.maximum(points.min(0), 0).astype(int)
        right, bottom = np.ceil(points.max(0)).astype(int)
        return self.scores(image[top:bottom + 1, left:right + 1])

    def scores_of_slip(self, image: np.ndarray, lines: list[np.ndarray]) -> np.ndarray | None:
        """當最大文字區塊是較大紙張上的小紙條且分類器有把握時，取其 `scores_of`；否則為 None。遠離紙條的頁碼或印章不屬於該
        區塊。"""
        if len(lines) < PAGE_LINES:
            return None
        block = largest_block(lines)
        width, height = np.ptp(np.concatenate(block), axis=0)
        if len(block) < PAGE_LINES or width * height >= SLIP_SHARE * image.shape[0] * image.shape[1]:
            return None
        scores = self.scores_of(image, block)
        return scores if scores.max() >= self.confidence else None

    def reads_the_other_way(self, image: np.ndarray, lines: list[np.ndarray], turn: int) -> bool:
        """頁面的行朝 `turn` 度的反方向讀是否明顯較好。"""
        crops = [crop_line(image, line) for line in sorted(lines, key=stretch, reverse=True)[:LINES_READ]]
        sure = []
        for quarters in (turn // 90, turn // 90 + 2):
            turned = [np.rot90(crop, quarters) for crop in crops]
            # 如同任何直欄讀取，高行橫躺著讀
            reads = self.reader([np.ascontiguousarray(np.rot90(crop) if is_vertical(crop) else crop) for crop in turned])
            sure.append(float(np.mean([np.mean(read.confidences) if read.confidences else 0.0 for read in reads])))
        return sure[1] >= READS and sure[1] - sure[0] >= LEAD

    def page_turn(self, image: np.ndarray) -> int:
        """使 RGB 頁面正立需逆時針旋轉的度數；不確定時為 0。

        傾斜頁面依扶平後的樣貌判斷其文字（`level`）；回傳的旋轉適用於原頁面。行反方向讀得明顯更好時，以此為旋轉。

        分類器看的是所給影像的中央。大紙上放一小紙條時多為空白紙，它可能沒把握，更糟的是確信地判錯：它對紙條本身的判斷優
        先。否則詢問整頁，仍無法判斷時詢問頁面中有文字的部分。"""
        found = self.detector(image)
        page, lines = level(image, found)
        scores = self.scores_of_slip(page, lines)
        if scores is None and page is not image:
            # 扶平頁面的畫布四角由邊緣拉伸而成，分類器對它們會確信地給出錯誤結果：只詢問文字部分
            scores = self.scores_of(page, lines)
        elif scores is None:
            scores = self.scores(page)
            if scores.max() < self.confidence:
                if len(lines) < PAGE_LINES:
                    return 0
                scores = self.scores_of(page, lines)
        best = int(scores.argmax())
        turn = PAGE_ANGLES[best] if scores[best] >= self.confidence else 0
        if turn and found and self.reads_the_other_way(image, found, turn):
            turn = (turn + 180) % 360
        if turn and len(self.detector(np.ascontiguousarray(np.rot90(image, turn // 90)))) < PAGE_LINES:
            return 0
        return turn
