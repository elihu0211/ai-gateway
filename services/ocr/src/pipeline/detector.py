"""第 2 階段：PP-OCRv6 文字行偵測、透視裁切，以及圍繞它們的防護。

偵測器以四點多邊形找出整行，能讓連筆手寫與不均勻間距保持在一起；投影剖面分割則會把它拆散。
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, cast

import cv2
import numpy as np
import onnxruntime
import yaml

from config import Coreml, Detector as DetectorOptions
from pipeline.inference import Remote, on_gpu
from pipeline.versions import version_of

MEAN = np.array([0.485, 0.456, 0.406], np.float32)
STD = np.array([0.229, 0.224, 0.225], np.float32)
# 供 cv2.LUT 使用：像素的 256 個階調各自的 (level / 255 - MEAN) / STD 值，讓整頁只需走一次而非四次。數值到最後一個位元
# 都相同。通道順序是 RGB 影像的；模型接收 BGR，因此讀結果時通道倒過來
LEVELS = np.ascontiguousarray(((np.arange(256, dtype=np.float32)[:, None] / 255 - MEAN) / STD)[:, None, ::-1])

# 當行距與行內字距一樣近時，偵測器分不出列與欄：它的色塊往兩個方向延伸並長在一起。從兩側壓扁後，列中的字元比列距更近
TANGLED = 2.5  # 自身筆劃寬度的倍數：一行寬如其筆劃，兩行黏在一起則為三倍
SQUEEZE = (0.5, 0.4)  # 頁面寬度的比例（直欄時為高度）：反覆查看直到沒有剩下
CUT = 0.6  # 當時分開仍相連行的機率：連接處不如行本身確定
SOLVED = 0.7  # 另一次查看後，糾纏區域最多可剩這個比例，否則維持原狀
# 比偵測器一次能接收的尺寸更大的頁面會分塊查看，各塊重疊這麼多像素：模型對某像素的判斷取決於周圍，靠近邊緣時部分周圍缺
# 失
SHARED = 128

Side = Literal["width", "height"]


@dataclass(frozen=True)
class Patch:
    """機率圖上的一個連通色塊。"""

    outline: np.ndarray  # 輪廓，頁面座標
    polygon: np.ndarray  # 它代表的行，頁面座標
    line: bool  # 夠確定是一行
    tangled: bool  # 列與欄長在一起，不是一行


def cpu_session(model: Path | bytes, threads: int) -> onnxruntime.InferenceSession:
    """綁在 CPU 上的 ONNX Runtime session，為多行程並行調校。"""
    options = onnxruntime.SessionOptions()
    options.intra_op_num_threads = threads
    options.inter_op_num_threads = 1
    options.execution_mode = onnxruntime.ExecutionMode.ORT_SEQUENTIAL
    options.graph_optimization_level = onnxruntime.GraphOptimizationLevel.ORT_ENABLE_ALL
    options.enable_cpu_mem_arena = False  # 否則一個大頁面會佔住記憶體直到重新啟動
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")  # 閒置執行緒不得耗核心
    source = model if isinstance(model, bytes) else str(model)
    return onnxruntime.InferenceSession(source, options, providers=["CPUExecutionProvider"])


def read_yaml(path: Path) -> dict[str, Any]:
    """模型的 inference.yml。它是一個 mapping；其他形式都不是模型的檔案。"""
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path} is not a mapping")
    return cast("dict[str, Any]", data)


def infer(session: onnxruntime.InferenceSession, feed: dict[str, Any]) -> list[np.ndarray]:
    """一次執行的輸出，以陣列表示。ONNX Runtime 把輸出型別標為 array、list、dict 或 sparse tensor，而這裡的模型給的是陣列；
    這是唯一聲明此事之處。"""
    return [np.asarray(output) for output in session.run(None, feed)]


class TextDetector:
    """DB 偵測器：機率圖 -> 旋轉框。"""

    def __init__(self, folder: Path, options: DetectorOptions, threads: int, coreml: Coreml | None = None):
        shipped = read_yaml(folder / "inference.yml")["PostProcess"]
        self.threshold = options.threshold if options.threshold is not None else shipped["thresh"]
        self.box_threshold = options.box_threshold if options.box_threshold is not None else shipped["box_thresh"]
        self.unclip = options.unclip_ratio if options.unclip_ratio is not None else shipped["unclip_ratio"]
        self.max_candidates = shipped.get("max_candidates", 3000)
        self.max_side = options.max_side
        self.version = version_of(folder / "inference.onnx")
        self._model_path = folder / "inference.onnx"
        self._threads = threads
        self._session: onnxruntime.InferenceSession | None = None
        # 頁面補白到少數幾種尺寸之一，由 GPU 讀取；更大的頁面與其他留在 CPU。GPU 服務行程中 CPU session 延遲至退回時再建
        self.gpu = on_gpu(
            self._model_path,
            lambda: self.session,
            [(1, 3, h, w) for h, w in coreml.det_shapes],
            coreml,
            declared=("batch", 3, "height", "width"),
        ) if coreml else None
        if not isinstance(self.gpu, Remote):
            self._session = cpu_session(self._model_path, self._threads)
        self.last: tuple[bytes, list[np.ndarray]] | None = None  # 上次被詢問的頁面，以及在其上找到的內容

    @property
    def session(self) -> onnxruntime.InferenceSession:
        if self._session is None:
            self._session = cpu_session(self._model_path, self._threads)
        return self._session

    def probability_map(self, pixels: np.ndarray) -> np.ndarray:
        """正規化 (height, width, 3) 頁面的機率圖，大小同頁面。任一邊超過 `max_side` 的頁面分塊查看，使其耗用記憶體不超過其
        他頁面。"""
        most = -(-self.max_side // 32) * 32
        if max(pixels.shape[:2]) <= most:
            return self.looked_at(pixels)
        whole = np.empty(pixels.shape[:2], np.float32)
        for top, bottom, upper, lower in pieces(pixels.shape[0], most):
            for left, right, first, last in pieces(pixels.shape[1], most):
                part = self.looked_at(np.ascontiguousarray(pixels[top:bottom, left:right]))
                whole[upper:lower, first:last] = part[upper - top:lower - top, first - left:last - left]
        return whole

    def looked_at(self, pixels: np.ndarray) -> np.ndarray:
        """模型一次能接收的範圍的機率圖。"""
        height, width = pixels.shape[:2]
        tensor = pixels.transpose(2, 0, 1)[None]
        # 超過頁面 4 倍的 bucket，GPU 花費的代價高於 CPU 節省的
        bucket = self.gpu.fit(tensor.shape, waste=4.0) if self.gpu else None
        if self.gpu and bucket:
            # 零（平均色）放進補白區。重複最後一列與一欄在算繪頁面上框移動較少，但手機照片有暗邊，拉長到補白區後會讓小
            # 字消失且沒有錯誤（實測）
            padded = np.pad(tensor, ((0, 0), (0, 0), (0, bucket[2] - height), (0, bucket[3] - width)))
            return self.gpu.run(padded)[0, 0, :height, :width]
        return infer(self.session, {self.session.get_inputs()[0].name: tensor})[0][0, 0]

    def __call__(self, image: np.ndarray, look: float | None = None) -> list[np.ndarray]:
        """RGB 頁面 -> 頁面座標中的多邊形 (4, 2)，順序不定。look：以其自身尺寸的多大比例查看頁面，用於需要比 reduction() 更
        大時：否則大頁面上的字可能小到找不到。

        上次詢問的頁面不會看第二次。檢查頁面哪邊朝上的程式，詢問的像素與隨後的讀取相同（除非頁面接著被縮放或扶正），而一
        次查看需要一秒。為此不保留其像素，只保留能與其他頁面區別的資訊。"""
        scale = reduction(image.shape, self.max_side) if look is None else min(1.0, look)
        page = hashlib.sha256(np.ascontiguousarray(image)).digest() + repr((image.shape, scale)).encode()
        if self.last is None or self.last[0] != page:
            patches = self.patches(image, scale=scale)
            side = direction(patches)
            for squeeze in SQUEEZE:
                if any(patch.tangled for patch in patches):
                    patches = untangled(patches, self.patches(image, side, squeeze, scale), image.shape)
            self.last = (page, [patch.polygon for patch in patches if patch.line])
        return [polygon.copy() for polygon in self.last[1]]  # 呼叫端可任意處置它們

    def patches(self, image: np.ndarray, side: Side = "width", squeeze: float = 1,
                scale: float | None = None) -> list[Patch]:
        """一邊壓扁後偵測器在頁面上找到的內容。"""
        height, width = image.shape[:2]
        scale = reduction(image.shape, self.max_side) if scale is None else scale
        across, down = (scale * (squeeze if side == pressed else 1) for pressed in ("width", "height"))
        size = (max(32, round(width * across / 32) * 32), max(32, round(height * down / 32) * 32))
        pixels = cv2.LUT(cv2.resize(image, size), LEVELS)[:, :, ::-1]  # 已正規化，且依模型期望為 BGR
        probability = self.probability_map(pixels)
        to_page = np.array([width / size[0], height / size[1]], np.float32)
        mask = (probability > self.threshold).astype(np.uint8)
        found = self.outlined(probability, mask, to_page)
        joined = [np.round(patch.outline / to_page).astype(np.int32) for patch in found if patch.tangled]
        if joined and squeeze < 1:
            within = cv2.fillPoly(np.zeros_like(mask), joined, 1)
            found = self.outlined(probability, mask & ((within == 0) | (probability > CUT)), to_page)
        return found

    def outlined(self, probability: np.ndarray, mask: np.ndarray, to_page: np.ndarray) -> list[Patch]:
        """機率圖上遮罩的色塊。"""
        depth = cv2.distanceTransform(mask, cv2.DIST_L2, 3)  # 筆劃寬度的一半，取其中段
        contours, _ = cv2.findContours(mask, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
        found = []
        for contour in contours[:self.max_candidates]:
            center, (w, h), angle = cv2.minAreaRect(contour)
            if min(w, h) < 3:
                continue
            x, y, box_width, box_height = cv2.boundingRect(contour)
            at = np.s_[y:y + box_height, x:x + box_width]
            inside = np.zeros((box_height, box_width), np.uint8)
            cv2.fillPoly(inside, [contour - (x, y)], 1)
            line = cv2.mean(probability[at], inside)[0] >= self.box_threshold
            tangled = min(w, h) > TANGLED * 2 * cv2.minMaxLoc(depth[at], inside)[1]
            if not (line or tangled):
                continue
            grow = w * h * self.unclip / (2 * (w + h))  # DB "unclip"：面積 * 比例 / 周長
            points = cv2.boxPoints((center, (w + 2 * grow, h + 2 * grow), angle))
            outline = (contour[:, 0] * to_page).astype(np.float32)
            found.append(Patch(outline, order_corners(points * to_page), line, tangled))
        return found


def reduction(shape: tuple[int, ...], most: int) -> float:
    """此形狀的頁面，以每邊接收 `most` 像素且未獲告知其他資訊的偵測器查看時，佔其自身尺寸的比例。"""
    return min(1.0, most / max(shape[:2]))


def pieces(length: int, most: int) -> list[tuple[int, int, int, int]]:
    """長 `length` 像素的邊分成最多 `most` 的片段，每片與下一片重疊 SHARED -> 每片的起訖位置，以及保留的部分：保留到重疊區
    中點。全部是 32 的倍數，邊長亦然。"""
    if length <= most:
        return [(0, length, 0, length)]
    count = -(-(length - SHARED) // (most - SHARED))
    size = min(most, -(-(length + (count - 1) * SHARED) // (count * 32)) * 32)
    starts = [round(at * (length - size) / (count - 1) / 32) * 32 for at in range(count)]
    cuts = [0, *((starts[at] + size + starts[at + 1]) // 2 for at in range(count - 1)), length]
    return [(start, start + size, cuts[at], cuts[at + 1]) for at, start in enumerate(starts)]


def direction(patches: list[Patch]) -> Side:
    """頁面要壓扁的邊：寬度，除非糾纏處之外清楚的是直欄。"""
    tangles = [(patch.outline.min(0), patch.outline.max(0)) for patch in patches if patch.tangled]
    wide = tall = 0.0
    for patch in patches:
        low, high = patch.outline.min(0), patch.outline.max(0)
        reach = 2 * (high - low).min()  # 糾纏處旁的行也可能方向錯誤
        if patch.line and not any((low - reach < t_high).all() and (high + reach > t_low).all()
                                  for t_low, t_high in tangles):
            wide, tall = wide + float(high[0] - low[0]), tall + float(high[1] - low[1])
    return "height" if tall > wide else "width"


def untangled(first: list[Patch], second: list[Patch], shape: tuple[int, ...]) -> list[Patch]:
    """第一次查看；其中糾纏處及所有碰到它的部分，若第二次較好則取自第二次。"""
    ground = np.zeros(shape[:2], np.uint8)
    for patch in first + second:
        cv2.fillPoly(ground, [np.round(patch.outline).astype(np.int32)], 1)
    groups = cv2.connectedComponents(ground)[1]

    def group(patch: Patch) -> int:
        x, y = np.round(patch.outline[0]).astype(int)
        return int(groups[min(y, shape[0] - 1), min(x, shape[1] - 1)])

    def tangled(patches: list[Patch]) -> dict[int, float]:
        """每組中糾纏的面積。"""
        areas: dict[int, float] = {}
        for patch in patches:
            if patch.tangled:
                areas[group(patch)] = areas.get(group(patch), 0) + cv2.contourArea(patch.outline)
        return areas

    lines = {group(patch) for patch in second if patch.line and not patch.tangled}
    left = tangled(second)
    solved = {key for key, area in tangled(first).items() if key in lines and left.get(key, 0) <= SOLVED * area}
    return [patch for patch in first if group(patch) not in solved] + [
        patch for patch in second if group(patch) in solved]


def order_corners(points: np.ndarray) -> np.ndarray:
    """左上、右上、右下、左下。"""
    total, difference = points.sum(1), np.diff(points, axis=1)[:, 0]
    return np.array([points[total.argmin()], points[difference.argmin()],
                     points[total.argmax()], points[difference.argmax()]], np.float32)


def crop_line(image: np.ndarray, polygon: np.ndarray) -> np.ndarray:
    """透視變換：多邊形拉直成正立矩形。"""
    top, right, bottom, left = (np.linalg.norm(polygon[i] - polygon[(i + 1) % 4]) for i in range(4))
    width, height = max(1, int(max(top, bottom))), max(1, int(max(left, right)))
    target = np.array([[0, 0], [width, 0], [width, height], [0, height]], np.float32)
    return cv2.warpPerspective(image, cv2.getPerspectiveTransform(polygon, target), (width, height),
                               borderMode=cv2.BORDER_REPLICATE, flags=cv2.INTER_CUBIC)


# 文字筆劃與紙張相差多少階調。只在兩者中較低者出現的，是淡字或紙背透出的字，由讀它的人分辨
STROKE, FAINT = 40, 20


def is_blank(crop: np.ndarray, level: int = STROKE) -> bool:
    """沒有筆劃的框：平坦，或幾乎沒有深底淺（或淺底深）的像素。"""
    if min(crop.shape[:2]) < 4:
        return True
    gray = cv2.cvtColor(crop, cv2.COLOR_RGB2GRAY).astype(np.int16)
    return float((np.abs(gray - int(np.median(gray))) > level).mean()) < 0.005


def is_vertical(crop: np.ndarray) -> bool:
    return crop.shape[0] >= 1.5 * crop.shape[1]


def split_wide(line: np.ndarray, max_ratio: float) -> list[np.ndarray]:
    """把寬度超過 max_ratio * height 的水平行切段。

    每一刀穿過目標位置附近墨最少的欄，使其落在字元之間。否則很長的行會被壓縮到筆劃黏在一起。
    """
    height, width = line.shape[:2]
    limit = max(1, int(height * max_ratio))
    if width <= limit:
        return [line]
    gray = cv2.cvtColor(line, cv2.COLOR_RGB2GRAY).astype(np.int16)
    ink = (np.abs(gray - int(np.median(gray))) > 40).sum(axis=0)
    pieces, start = [], 0
    while width - start > limit:
        low, high = start + max(1, int(limit * 0.7)), start + limit
        window = ink[low:high + 1]
        candidates = np.flatnonzero(window == window.min()) + low
        cut = int(candidates[-1])
        pieces.append(line[:, start:cut])
        start = cut
    pieces.append(line[:, start:])
    return pieces
