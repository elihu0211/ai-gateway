"""頁面上彼此分開讀取的部分：一切所在的底紙、其上的紙張，以及便利貼。沒有後兩者的頁面，這些全部不作用。"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

import cv2
import numpy as np

from pipeline import notes, sheets

NEAR = 0.35  # 行高比例：比此值更靠近覆蓋其紙張的東西，行在該處被截斷


def _inside(polygon: np.ndarray, point: np.ndarray) -> bool:
    return cv2.pointPolygonTest(polygon.astype(np.float32), (float(point[0]), float(point[1])), False) >= 0


@dataclass(frozen=True)
class Regions:
    upper: list[np.ndarray] = field(default_factory=list)  # 上層紙張，從 2 起編號；1 是最下層
    notes: list[np.ndarray] = field(default_factory=list)  # 從 1 起編號

    @classmethod
    def of(cls, image: np.ndarray) -> Regions:
        """在扶正 RGB 頁面上。先找便利貼：其邊會被當成紙張邊緣。"""
        found = notes.find(image)
        return cls([sheets.corners(box) for box in sheets.find(sheets.without(image, found))], found)

    def __bool__(self) -> bool:
        return bool(self.upper or self.notes)

    def lowest(self, image: np.ndarray) -> np.ndarray:
        """去除壓在其上所有東西的頁面。"""
        return sheets.without(image, [*self.upper, *self.notes])

    def detect(self, image: np.ndarray, detector: Callable[[np.ndarray], list[np.ndarray]]) -> list[np.ndarray]:
        """各部分的行，只在該部分內尋找，使任何行不會跨到另一部分。"""
        if not self:
            return detector(image)
        found = detector(self.lowest(image))
        plain = sheets.without(image, self.notes)
        for page, parts in ((plain, self.upper), (image, self.notes)):
            for part in parts:
                height, width = image.shape[:2]
                x0, y0 = np.maximum(np.floor(part.min(0)).astype(int), 0)
                x1, y1 = np.minimum(np.ceil(part.max(0)).astype(int), (width, height))
                piece = page[y0:y1, x0:x1].copy()
                around = np.ones(piece.shape[:2], np.uint8)
                cv2.fillConvexPoly(around, np.round(part - (x0, y0)).astype(np.int32), 0)
                piece[around > 0] = np.median(piece[around == 0], axis=0).astype(np.uint8)  # 傾斜便利貼旁的東西
                found += [polygon + np.array([x0, y0], np.float32) for polygon in detector(np.ascontiguousarray(piece))
                          if _inside(part, polygon.mean(0) + (x0, y0))]
        return found

    def place(self, polygon: np.ndarray) -> tuple[int, int | None]:
        """(行所在的紙張, 所在的便利貼或 None)"""
        middle = polygon.mean(0)
        sheet = next((at for at, part in enumerate(self.upper, 2) if _inside(part, middle)), 1)
        return sheet, next((at for at, part in enumerate(self.notes, 1) if _inside(part, middle)), None)

    def cut_off(self, polygon: np.ndarray) -> bool:
        """最下層紙張的行是否結束在有東西壓住之處：其餘部分可能在下面。"""
        sheet, note = self.place(polygon)
        if note is not None or sheet > 1:
            return False
        sides = np.linalg.norm(polygon - np.roll(polygon, -1, axis=0), axis=1)
        near = NEAR * min(sides[0], sides[1])
        frame = np.concatenate([polygon, (polygon + np.roll(polygon, -1, axis=0)) / 2])  # 角與各邊中點
        return any(cv2.pointPolygonTest(part.astype(np.float32), (float(x), float(y)), True) >= -near
                   for part in (*self.upper, *self.notes) for x, y in frame)
