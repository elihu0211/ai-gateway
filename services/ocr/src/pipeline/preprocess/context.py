"""所有可插拔前處理階段共用的資料契約。"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

import cv2
import numpy as np


# 一張圖上的 (n, 2) 點 -> 另一張圖上的相同位置
PointMap = Callable[[np.ndarray], np.ndarray]


@dataclass(frozen=True)
class ToOriginal:
    """把處理後頁面的點帶回原始影像：先經 3x3，若頁面是由彎曲者攤平，再經該扭曲。不持有任何頁面，因此可隨所屬行送到另
    一行程。"""

    matrix: np.ndarray  # 3x3
    warp: PointMap | None = None

    def __call__(self, points: np.ndarray) -> np.ndarray:
        found = cv2.perspectiveTransform(points.reshape(-1, 1, 2).astype(np.float64), self.matrix).reshape(-1, 2)
        return found if self.warp is None else self.warp(found)


@dataclass(frozen=True)
class PreparedPage:
    image: np.ndarray  # RGB uint8
    to_original: np.ndarray  # 3x3，處理後 -> 原始；有扭曲時 -> 攤平頁面
    angle: float  # 已移除的歪斜角度
    applied: tuple[str, ...] = ()  # 修改過頁面的階段名稱
    timings_ms: tuple[tuple[str, float], ...] = ()  # (stage_name, elapsed_ms)
    base: PageContext | None = field(default=None, repr=False, compare=False)  # 第二次查看用的預縮放／校正前 context
    warp: PointMap | None = field(default=None, repr=False, compare=False)  # 攤平頁面 -> 原始（pipeline/dewarp.py）

    @property
    def to_page(self) -> ToOriginal:
        return ToOriginal(self.to_original, self.warp)

    def original_points(self, points: np.ndarray) -> np.ndarray:
        """處理後頁面上的 (N, 2) 點 -> 原始影像上的相同點。"""
        return self.to_page(points)


@dataclass(frozen=True)
class PageContext:
    """依序通過每個前處理階段的不可變狀態。"""

    image: np.ndarray  # RGB uint8
    matrix: np.ndarray  # 3x3，原始 -> 目前
    angle: float = 0.0
    applied: tuple[str, ...] = ()
    timings_ms: tuple[tuple[str, float], ...] = ()
    requested_angle: float | None = None

    def updated(
        self,
        image: np.ndarray,
        *,
        stage: str,
        homography: np.ndarray | None = None,
        angle: float | None = None,
    ) -> PageContext:
        """階段修改影像後回傳新的 context（自動組合其 3x3 矩陣）。"""
        new_matrix = (homography @ self.matrix) if homography is not None else self.matrix
        new_angle = self.angle if angle is None else angle
        return PageContext(
            image=image,
            matrix=new_matrix,
            angle=new_angle,
            applied=(*self.applied, stage),
            timings_ms=self.timings_ms,
            requested_angle=self.requested_angle,
        )

    def with_timing(self, stage: str, ms: float) -> PageContext:
        """記錄一個已執行階段的耗時（毫秒）。"""
        return PageContext(
            image=self.image,
            matrix=self.matrix,
            angle=self.angle,
            applied=self.applied,
            timings_ms=(*self.timings_ms, (stage, round(ms, 3))),
            requested_angle=self.requested_angle,
        )
