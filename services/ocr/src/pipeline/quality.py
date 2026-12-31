"""一頁好不好讀。不用模型量測，依原樣頁面與在其上找到的行。

缺陷項目就是 OCR 服務為掃描或照片命名的那些（Google Document AI 的影像品質：blurry、noisy、dark、faint、text too small、
text cut off）。這裡不改變任何頁面或讀取結果：數字寫進結果，讓呼叫端能要求更好的掃描，而非信任從差的掃描讀出的內容。

每項量測都在有文字處進行，因為那才是要讀的：模糊照片旁有清晰印刷的頁面是清晰頁面。找不到行的頁面整頁量測；上面什麼都沒有
的紙張沒有品質值。

LIMITS 對每項量測保存兩個值：尚無任何損失的值，與讀取明顯受損的值。它們屬於讀該頁的引擎：Apple Vision 在相同文字周圍畫的
框比偵測器高，受模糊與雜訊的影響也更大。找出方式見 docs/zh-TW/ocr-evaluation.md，〈影像品質〉。
"""
from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

import cv2
import numpy as np

MOST_LINES = 48  # 查看的行數，在頁面上均勻分布
WIDEST = 1024  # 每行查看的像素數，取自中段
EDGE = 0.98  # 行中像素逐一變化小於其邊緣者所佔比例
SHARP = 2.0  # 依本處量測方式，最銳利的邊緣所佔像素
USUAL = 32.0  # 像素：雜訊上限所依據的行高
ENDS = (0.0005, 0.9995)  # 作為最暗與最亮階調所取的頁面像素比例
FLAT = np.array([[1, -2, 1], [-2, 4, -2], [1, -2, 1]], np.int16)  # 扣除後剩下的就是雜訊（Immerkaer 1996）
DARK = 0.5  # 占全範圍比例：紙越暗，對比不足稱為偏暗而非偏淡

# 量測項：它顯示的缺陷
DEFECTS = {"text_height": "text_too_small", "blur": "blurry", "contrast": "faint", "noise": "noisy",
           "cut_off": "text_cut_off"}
# 引擎：量測項：(到此為止無損失, 從此明顯變差)，含 pipeline/preprocess/stages/lighting.py 的校正
#   text_height  中位行的像素
#   blur         超出 SHARP 使邊緣變寬的量，占其行高比例
#   contrast     文字與紙之間，占全範圍
#   noise        標準差占對比的比例，以 USUAL 高的行為準：較大的字可承受按比例更多，較小的字更少
#   cut_off      超出影像的行比例；是選定的，非量測
LIMITS: dict[str, dict[str, tuple[float, float]]] = {
    "pp-ocr": {"text_height": (12.0, 9.0), "blur": (0.07, 0.11), "contrast": (0.07, 0.03), "noise": (0.12, 0.24),
               "cut_off": (0.0, 0.2)},  # hybrid-ocr 以相同方式找行與讀行
    "apple-vision": {"text_height": (22.0, 15.0), "blur": (0.04, 0.08), "contrast": (0.06, 0.02),
                     "noise": (0.09, 0.20), "cut_off": (0.0, 0.2)},
}
# 引擎：頁面照原樣讀取（關閉 preprocess.full_range）時的對比上限：偵測器與 Apple Vision 自行對褪色頁面的表現
AS_IT_CAME: dict[str, tuple[float, float]] = {"pp-ocr": (0.28, 0.15), "apple-vision": (0.10, 0.05)}


def limits_for(engine: str, spread: bool = True) -> dict[str, tuple[float, float]]:
    """本引擎所讀頁面的評級上限。spread：讀取前是否把褪色頁面的階調展開，未展開時需要多很多的對比才讀得出來。"""
    return LIMITS[engine] if spread else {**LIMITS[engine], "contrast": AS_IT_CAME[engine]}


def _levels(values: np.ndarray, *shares: float) -> list[float]:
    """以計數求 8 位元值的百分位數：逐行排序的成本比讀它還高。"""
    counted = np.cumsum(np.bincount(values.reshape(-1), minlength=256))
    return [float(np.searchsorted(counted, share * counted[-1], side="left")) for share in shares]


def _box(line: Mapping[str, Any], width: int, height: int) -> tuple[int, int, int, int] | None:
    x0, y0, x1, y1 = (int(round(float(value))) for value in line["bbox"])
    x0, y0, x1, y1 = max(0, x0), max(0, y0), min(width, x1), min(height, y1)
    return (x0, y0, x1, y1) if x1 - x0 >= 4 and y1 - y0 >= 4 else None


def _height(line: Mapping[str, Any]) -> float:
    """文字高度：行多邊形或其框的短邊。"""
    polygon = line.get("polygon")
    if polygon is not None and len(polygon) == 4:
        points = np.asarray(polygon, np.float64)
        sides = np.linalg.norm(points - np.roll(points, -1, axis=0), axis=1)
        return float(min((sides[0] + sides[2]) / 2, (sides[1] + sides[3]) / 2))
    x0, y0, x1, y1 = line["bbox"]
    return float(min(x1 - x0, y1 - y0))


def _line(gray: np.ndarray) -> tuple[float, float, float]:
    """從灰階頁面裁出的行 -> (紙的階調, 文字的階調, 邊緣寬度像素)。"""
    low, paper, high = _levels(gray, 0.05, 0.5, 0.95)  # 行的大部分是紙，不論兩者哪個較亮
    ink = low if paper - low >= high - paper else high
    # 相隔一個像素的差值取半：兩像素間的銳利邊緣給出一半對比，因此其寬度為 2，從紙到墨需 6 像素者為 6
    across = cv2.absdiff(gray[:, 2:], gray[:, :-2])
    down = cv2.absdiff(gray[2:, :], gray[:-2, :])
    steepest = max(_levels(across, EDGE)[0], _levels(down, EDGE)[0]) / 2
    return paper, ink, abs(paper - ink) / steepest if steepest > 0 else float("inf")


def _runs_out(gray: np.ndarray, box: tuple[int, int, int, int], paper: float, contrast: float) -> bool:
    """行的文字是否延伸到影像邊緣（其餘部分缺失處）。靠近邊緣的行框也會到達邊緣，因此最外兩列像素必須有墨。"""
    height, width = gray.shape
    x0, y0, x1, y1 = box
    strips = [gray[y0:y1, :2]] * (x0 <= 1) + [gray[y0:y1, -2:]] * (x1 >= width - 1) + [
        gray[:2, x0:x1]] * (y0 <= 1) + [gray[-2:, x0:x1]] * (y1 >= height - 1)
    return contrast >= 16 and any(
        np.count_nonzero(np.abs(strip.astype(np.int16) - paper) > contrast / 2) >= 2 for strip in strips)


def noise(gray: np.ndarray) -> float:
    """雜訊的標準差（灰階值）。頁面一半以上是平坦的紙，扣除 FLAT 後剩下的都是雜訊，因此取中位數：文字邊緣不計。"""
    height, width = gray.shape
    part = gray[max(0, height // 2 - 512):height // 2 + 512, max(0, width // 2 - 512):width // 2 + 512]
    if min(part.shape) < 8:
        return 0.0
    left = np.abs(cv2.filter2D(part, cv2.CV_16S, FLAT, borderType=cv2.BORDER_REFLECT))
    counted = np.cumsum(cv2.calcHist([left.astype(np.uint16)], [0], None, [2041], [0, 2041]))  # 最多 8 * 255
    return float(np.searchsorted(counted, counted[-1] / 2)) / (6 * 0.6745)


def stands_out(spread: float, grain: float) -> bool:
    """相差這麼多的階調是否多於空白紙張的雜訊。"""
    return spread > 8 + 8 * grain


def _good(value: float, fine: float, poor: float) -> float:
    """`fine` 以上為 1，`poor` 以下為 0，之間為直線。"""
    return float(np.clip((value - poor) / (fine - poor), 0.0, 1.0))


def _graded(measures: dict[str, float | None], limits: Mapping[str, tuple[float, float]]) -> dict[str, Any]:
    felt = dict(measures)
    if felt["noise"] is not None:
        felt["noise"] *= USUAL / (felt["text_height"] or USUAL)
    goodness = {name: _good(value, fine, poor) for name, (fine, poor) in limits.items()
                if (value := felt[name]) is not None}
    defects = [DEFECTS[name] for name, good in goodness.items() if good < 0.5]
    brightness = measures["brightness"]
    if "faint" in defects and brightness is not None and brightness < DARK:
        defects[defects.index("faint")] = "dark"  # 相同的損失，但處理方式不同
    return {"score": round(min(goodness.values()), 2), "defects": defects, **measures}


def _without_lines(gray: np.ndarray, limits: Mapping[str, tuple[float, float]]) -> dict[str, Any] | None:
    """沒有找到行的頁面，整體看：其上內容仍能從紙上突顯。空白紙張為 None；暗到什麼都突顯不出的紙張，不論有無文字都是
    偏暗。"""
    darkest, paper, lightest = _levels(gray[::2, ::2], ENDS[0], 0.5, ENDS[1])
    ink = darkest if paper - darkest >= lightest - paper else lightest
    contrast, grain = abs(paper - ink), noise(gray)
    measures = {"text_height": None, "blur": None, "contrast": round(contrast / 255, 3),
                "brightness": round(max(paper, ink) / 255, 3), "noise": round(grain / max(contrast, 1.0), 3),
                "cut_off": None}
    if stands_out(contrast, grain):
        return _graded(measures, limits)
    if measures["brightness"] >= limits["contrast"][0]:  # 亮到若有字就看得出來
        return None
    return {"score": 0.0, "defects": ["dark"], **measures}


def measure(pixels: np.ndarray, lines: Sequence[Mapping[str, Any]], engine: str = "pp-ocr",
            spread: bool = True) -> dict[str, Any] | None:
    """RGB 頁面與在其上讀到的行（`bbox`，有時含 `polygon`，頁面像素座標） -> 0 到 1 的 `score`、使其低於一半的 `defects`，
    以及量測值本身。空白頁面為 None。engine 與 spread：頁面依誰的上限評級，同 limits_for() 給的。

    分數取最差量測項者：清晰但暗到無法讀的頁面不算一半好。"""
    height, width = pixels.shape[:2]
    gray = cv2.cvtColor(pixels, cv2.COLOR_RGB2GRAY)
    boxes = [(line, box) for line in lines if (box := _box(line, width, height))]
    limits = limits_for(engine, spread)
    if not boxes:
        return _without_lines(gray, limits)
    step = max(1, -(-len(boxes) // MOST_LINES))
    lights, contrasts, blurs, cut = [], [], [], 0
    for line, (x0, y0, x1, y1) in boxes[::step]:
        middle = (x0 + x1) // 2  # 長行取中段就夠
        part = gray[y0:y1, max(x0, middle - WIDEST // 2):min(x1, middle + WIDEST // 2)]
        paper, ink, edge = _line(part)
        cut += _runs_out(gray, (x0, y0, x1, y1), paper, abs(paper - ink))
        lights.append(max(paper, ink))  # 紙，或深底上的文字：有多少光
        contrasts.append(abs(paper - ink))
        # 寬度以平方相加：清晰頁面的邊緣，以及模糊使其變成的樣子
        blurs.append(math.sqrt(max(0.0, edge * edge - SHARP * SHARP)) / max(1.0, _height(line)))
    contrast = float(np.median(contrasts))
    blur = float(np.median(blurs))
    return _graded(limits=limits, measures={
        "text_height": round(float(np.median([_height(line) for line, _ in boxes])), 1),
        # 完全沒有邊緣時，這些框內的東西無法與紙區分
        "blur": round(blur, 3) if np.isfinite(blur) else 1.0,
        "contrast": round(contrast / 255, 3),
        "brightness": round(float(np.median(lights)) / 255, 3),
        "noise": round(noise(gray) / max(contrast, 1.0), 3),
        "cut_off": round(cut / len(lights), 3),
    })
