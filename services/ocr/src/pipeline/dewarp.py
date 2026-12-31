"""拍攝時彎曲或斜放的頁面，讀取前先攤平。

Apple Vision 指出照片中文件的位置，只有看起來是拍攝的頁面才處理：整份在照片內且有邊距，輪廓不是與照片正對的矩形。掃描、
截圖、貼在背景上的頁面或在照片邊緣被裁掉的頁面照原樣讀取。UVDoc 接著對攤平頁面上的一組網格點，指出各點在照片中的位置。頁
面依該網格重新映射，在其上讀到的內容經同一網格帶回。UVDoc 不管給它什麼照片都會攤平，因此只在其網格涵蓋範圍大致等於
Vision 所見時才使用，文件周圍的文字則從原始照片讀取（pipeline/dual_read_engine.py）。
"""
from __future__ import annotations

import importlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from pipeline.apple import bind_to_cpu
from pipeline.detector import cpu_session
from pipeline.versions import version_of

# 閘門對 Apple Vision 找到的文件提出的要求
SURE = 0.9  # 其信心值
EDGE = 0.01  # 沒有任何角比寬或高的這個比例更靠近照片邊緣
FILLS = 0.8  # 覆蓋照片的比例低於此值
# 以及下列之一：正對拍攝的紙張（如螢幕上）兩者皆無
SKEWED = 1.5  # 某角偏離直角的度數
UNEVEN = 1.03  # 某邊為對邊長度的幾倍

NET = (488, 712)  # UVDoc 運作的寬、高
GRID = "p2o.pd_op.add.41.0"  # 公開的 graph 中：(1, 2, 45, 31)，x 與 y 為照片的 -1..1
STRIP = 512  # 一次重新映射的列數，使大頁面的 map 永不需全部持有
LONGEST = 32766  # cv2.remap 以 16 位元計數
OUTLINE = 64  # 攤平頁面每邊用來描出它在照片上位置的點數
# 行超出其高度這個比例以內仍算在其上：偵測器在文字周圍也留這麼多
REACHES = 0.15
# 攤平頁面最多可涵蓋 Vision 所找文件的這麼多倍。在 MDPBench 照片上最多為 1.7 倍，截圖內照片周圍則為 2.7 倍以上，此時兩
# 者看到的不是同一個東西
SPREADS = 2.0


def document_quad(image: np.ndarray) -> tuple[float, np.ndarray] | None:
    """對 RGB 照片執行 Apple Vision：(信心值, 文件四角像素)；沒有時為 None。"""
    objc: Any = importlib.import_module("objc")
    Foundation: Any = importlib.import_module("Foundation")
    Quartz: Any = importlib.import_module("Quartz")
    Vision: Any = importlib.import_module("Vision")
    height, width = image.shape[:2]
    with objc.autorelease_pool():
        pixels = image.tobytes()
        data = Foundation.NSData.dataWithBytes_length_(pixels, len(pixels))
        picture = Quartz.CGImageCreate(
            width, height, 8, 24, width * 3, Quartz.CGColorSpaceCreateWithName(Quartz.kCGColorSpaceSRGB),
            Quartz.kCGImageAlphaNone, Quartz.CGDataProviderCreateWithCFData(data), None, False,
            Quartz.kCGRenderingIntentDefault)
        request = Vision.VNDetectDocumentSegmentationRequest.alloc().init()
        bind_to_cpu(request)
        handler = Vision.VNImageRequestHandler.alloc().initWithCGImage_options_(picture, None)
        ok, error = handler.performRequests_error_([request], None)
        if not ok:
            raise RuntimeError(f"Apple Vision failed: {error}")
        found = request.results() or []
        if not found:
            return None
        document = found[0]
        corners = (document.topLeft(), document.topRight(), document.bottomRight(), document.bottomLeft())
        # Vision 從左下角起算，單位為照片的比例
        quad = np.array([(corner.x * width, (1 - corner.y) * height) for corner in corners])
        return float(document.confidence()), quad


def looks_photographed(confidence: float, quad: np.ndarray, width: int, height: int) -> bool:
    """找到的文件是否確實是文件：四角都在照片內、留有邊距，且是斜看或彎曲的：有角不是直角，或對邊不等。"""
    x, y = quad[:, 0], quad[:, 1]
    area = 0.5 * abs(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1))) / (width * height)
    inside = (x.min() >= EDGE * width and x.max() <= (1 - EDGE) * width
              and y.min() >= EDGE * height and y.max() <= (1 - EDGE) * height)
    if not (confidence >= SURE and inside and area < FILLS):
        return False
    sides = np.roll(quad, -1, axis=0) - quad
    top, right, bottom, left = lengths = np.maximum(np.linalg.norm(sides, axis=1), 1e-6)
    cosines = np.sum(sides * np.roll(sides, -1, axis=0), axis=1) / (lengths * np.roll(lengths, -1))
    skewed = np.degrees(np.arcsin(np.clip(np.abs(cosines), 0, 1))).max()
    uneven = max(top / bottom, bottom / top, left / right, right / left)
    return bool(skewed >= SKEWED or uneven >= UNEVEN)


def between(values: np.ndarray, rows: np.ndarray, columns: np.ndarray) -> np.ndarray:
    """在列與欄的每個交點取 values (channels, height, width)，交點可落在原格點之間：雙線性，如 align_corners resize
    的取法。"""
    def near(at: np.ndarray, size: int) -> tuple[np.ndarray, np.ndarray]:
        low = np.clip(np.floor(at).astype(np.int32), 0, size - 2)
        return low, (at - low).astype(np.float32)

    top, down = near(rows, values.shape[1])
    left, along = near(columns, values.shape[2])
    upper = values[:, top].astype(np.float32)
    across = upper + (values[:, top + 1].astype(np.float32) - upper) * down[:, None]
    return across[:, :, left] * (1 - along) + across[:, :, left + 1] * along


@dataclass(frozen=True)
class Warp:
    """把攤平頁面上的點帶回原照片。兩者尺寸相同，`back` 接著撤銷攤平前給照片的四分之一轉。"""

    grid: np.ndarray  # (2, rows, columns)：攤平頁面網格各點所在位置的 x、y（-1..1）
    width: int
    height: int
    back: np.ndarray = field(default_factory=lambda: np.eye(3))

    def pixels(self, places: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """(2, ...) 的 -1..1 -> 正立照片中的像素 x、y。"""
        return (places[0] + 1) * ((self.width - 1) / 2), (places[1] + 1) * ((self.height - 1) / 2)

    def __call__(self, points: np.ndarray) -> np.ndarray:
        """攤平頁面上的 (n, 2) -> 照片上的 (n, 2)。超出網格邊緣時沿用最後一格。"""
        points = np.asarray(points, np.float64).reshape(-1, 2)
        rows, columns = self.grid.shape[1:]
        u = points[:, 0] * ((columns - 1) / (self.width - 1))
        v = points[:, 1] * ((rows - 1) / (self.height - 1))
        left = np.clip(np.floor(u).astype(int), 0, columns - 2)
        top = np.clip(np.floor(v).astype(int), 0, rows - 2)
        along, down = u - left, v - top
        upper = self.grid[:, top, left] * (1 - along) + self.grid[:, top, left + 1] * along
        lower = self.grid[:, top + 1, left] * (1 - along) + self.grid[:, top + 1, left + 1] * along
        x, y = self.pixels(upper * (1 - down) + lower * down)
        return np.stack([x, y], axis=1) @ self.back[:2, :2].T + self.back[:2, 2]

    def outline(self) -> np.ndarray:
        """環繞攤平頁面所含照片部分的 (n, 2)。"""
        right, bottom = self.width - 1, self.height - 1
        return self(along(np.array([[0, 0], [right, 0], [right, bottom], [0, bottom]], np.float64), OUTLINE))

    def flatten(self, image: np.ndarray) -> np.ndarray:
        """攤平頁面：每個像素取自網格指出其在正立照片中的位置。"""
        flat = np.empty_like(image)
        columns = np.arange(self.width) * ((self.grid.shape[2] - 1) / (self.width - 1))
        rows = np.arange(self.height) * ((self.grid.shape[1] - 1) / (self.height - 1))
        for top in range(0, self.height, STRIP):
            map_x, map_y = self.pixels(between(self.grid, rows[top:top + STRIP], columns))
            cv2.remap(image, map_x.astype(np.float32), map_y.astype(np.float32), cv2.INTER_LINEAR,
                      dst=flat[top:top + STRIP], borderMode=cv2.BORDER_REPLICATE)
        return flat


def along(corners: np.ndarray, count: int) -> np.ndarray:
    """多邊形每邊從其角起取 `count` 個點。"""
    steps = np.linspace(0, 1, count, endpoint=False)[:, None]
    return np.concatenate([a + steps * (b - a) for a, b in zip(corners, np.roll(corners, -1, axis=0))])


def spreads(outline: np.ndarray, document: np.ndarray) -> bool:
    """攤平頁面涵蓋的照片範圍是否遠大於在照片上找到的文件。"""
    return cv2.contourArea(outline.astype(np.float32)) > SPREADS * cv2.contourArea(document.astype(np.float32))


def holds(outline: np.ndarray, quad: np.ndarray) -> bool:
    """一行（照片上的四角）是否位於某輪廓所環繞的部分上。"""
    sides = np.linalg.norm(np.roll(quad, -1, axis=0) - quad, axis=1)
    height = min(sides[0] + sides[2], sides[1] + sides[3]) / 2
    round_it = outline.astype(np.float32)
    return all(cv2.pointPolygonTest(round_it, (float(x), float(y)), True) >= -REACHES * height
               for x, y in along(quad, 8))


def runs_within(quad: np.ndarray, others: list[np.ndarray]) -> bool:
    """一行（四角）是否整段都落在其他某行上，那行就涵蓋它的全部內容。超出其他行的行可能包含它們都沒有的內容，讀兩次勝
    過不讀。"""
    sides = np.linalg.norm(np.roll(quad, -1, axis=0) - quad, axis=1)
    lengthwise = 0 if sides[0] + sides[2] >= sides[1] + sides[3] else 1
    a, b, c, d = np.roll(quad, -lengthwise, axis=0)  # a 到 b 與 d 到 c 沿著行
    height = min(sides[0] + sides[2], sides[1] + sides[3]) / 2
    steps = np.linspace(0, 1, 16)[:, None]
    middle = (a + d) / 2 + steps * ((b + c) / 2 - (a + d) / 2)
    return any(all(cv2.pointPolygonTest(other.astype(np.float32), (float(x), float(y)), True) >= -REACHES * height
                   for x, y in middle) for other in others)


def with_grid(model: bytes) -> bytes:
    """公開的 UVDoc 只給攤平後的照片；這裡把其網格加為輸出。Protobuf 會把 ModelProto 的第二個 `graph` 欄位合併進第一個，而
    graph 的 outputs 是 repeated 欄位，因此不需解析任何東西，磁碟上的檔案維持下載時原樣。"""
    def message(number: int, content: bytes) -> bytes:  # 一個位元組欄位，短於 128
        return bytes((number << 3 | 2, len(content))) + content

    # ModelProto.graph (7)、GraphProto.output (12)、ValueInfoProto.name (1)
    return model + message(7, message(12, message(1, GRID.encode())))


class Dewarp:
    """CPU 上的 UVDoc，第一個需要它的頁面時載入。"""

    def __init__(self, model: Path, threads: int):
        self.model = model
        self.threads = threads
        self.version = version_of(model)
        self._session: Any = None

    def grid(self, image: np.ndarray) -> np.ndarray:
        """正立 RGB 照片的 (2, 45, 31)。在此縮到模型尺寸，方式同 graph 本身的做法，使 graph 不必處理整張照片。"""
        if self._session is None:
            self._session = cpu_session(with_grid(self.model.read_bytes()), self.threads)
        height, width = image.shape[:2]
        rows, columns = np.linspace(0, height - 1, NET[1]), np.linspace(0, width - 1, NET[0])
        small = between(image.transpose(2, 0, 1)[::-1], rows, columns)  # 模型接收 BGR
        return np.asarray(self._session.run([GRID], {"image": (small / 255)[None]})[0][0])

    def warp(self, image: np.ndarray, back: np.ndarray) -> Warp:
        """正立 RGB 照片如何攤平，以及 `back`：回到原始送入照片的路徑。"""
        height, width = image.shape[:2]
        return Warp(self.grid(image), width, height, back)
