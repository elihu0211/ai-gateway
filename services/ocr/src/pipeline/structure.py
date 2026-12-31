"""不用語言模型的頁面結構：版面區域（PP-DocLayoutV3）與表格儲存格（SLANet_plus），填入辨識器讀到的行。

每個字元都來自已辨識的行，因此不會寫出紙上沒有的東西。
"""
from __future__ import annotations

import html
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from pipeline import checks, form_fields, sheets, stamp_check, stamps
from pipeline.detector import MEAN, STD, cpu_session, infer, read_yaml
from pipeline.preprocess.stages.geometry import quarter_turn
from pipeline.regions import Regions
from pipeline.versions import version_of

TITLES = {"doc_title": "#", "paragraph_title": "##"}
PICTURES = {"image", "chart", "seal", "header_image", "footer_image"}


@dataclass(frozen=True)
class Region:
    type: str
    score: float
    bbox: tuple[float, float, float, float]
    order: float


@dataclass(frozen=True)
class Cell:
    bbox: tuple[float, float, float, float]
    colspan: int
    rowspan: int
    row: int


def overlap(line: list[float], box: tuple[float, float, float, float]) -> float:
    """行面積位於框內的比例。"""
    width = min(line[2], box[2]) - max(line[0], box[0])
    height = min(line[3], box[3]) - max(line[1], box[1])
    area = (line[2] - line[0]) * (line[3] - line[1])
    return max(0.0, width) * max(0.0, height) / area if area else 0.0


class Layout:
    def __init__(self, folder: Path, threads: int):
        shipped = read_yaml(folder / "inference.yml")
        self.labels, self.threshold = shipped["label_list"], shipped["draw_threshold"]
        self.version = version_of(folder / "inference.onnx")
        self.session = cpu_session(folder / "inference.onnx", threads)

    def __call__(self, image: np.ndarray) -> list[Region]:
        """RGB 頁面 -> 依閱讀順序的區域。"""
        height, width = image.shape[:2]
        resized = cv2.resize(image, (800, 800), interpolation=cv2.INTER_CUBIC)
        feed = {"im_shape": np.array([[800, 800]], np.float32),
                "image": (resized.astype(np.float32) / 255).transpose(2, 0, 1)[None],
                "scale_factor": np.array([[800 / height, 800 / width]], np.float32)}
        found = infer(self.session, feed)[0]
        regions = [Region(self.labels[int(row[0])], float(row[1]),
                          (float(row[2]), float(row[3]), float(row[4]), float(row[5])), float(row[6]))
                   for row in found if int(row[0]) >= 0 and row[1] >= self.threshold]
        # 同一位置兩個框：保留較有把握者
        kept: list[Region] = []
        for region in sorted(regions, key=lambda r: -r.score):
            if not any(overlap(list(region.bbox), other.bbox) > 0.8 for other in kept):
                kept.append(region)
        return sorted(kept, key=lambda r: (r.order, r.bbox[1], r.bbox[0]))


def table_tokens(characters: list[str]) -> list[str]:
    """PaddleOCR 表格模型的類別清單，取自隨附字典。"""
    merged = [c for c in characters if c != "<td>"] + ([] if "<td></td>" in characters else ["<td></td>"])
    return ["sos", *merged, "eos"]


def decode_table(tokens: list[str], boxes: np.ndarray) -> list[Cell]:
    """結構 token 與每步一個四點框 -> 帶跨度的儲存格。"""
    cells: list[Cell] = []
    row, spans, opened = -1, {"colspan": 1, "rowspan": 1}, None
    for token, box in zip(tokens, boxes):
        if token == "<tr>":
            row += 1
        elif token in ("<td", "<td></td>"):
            xs, ys = box[0::2], box[1::2]
            opened = (float(xs.min()), float(ys.min()), float(xs.max()), float(ys.max()))
            spans = {"colspan": 1, "rowspan": 1}
        elif token.strip().startswith(("colspan", "rowspan")):
            name, _, value = token.strip().partition("=")
            spans[name] = int(value.strip('"'))
        if opened and token in ("<td></td>", "</td>"):
            cells.append(Cell(opened, spans["colspan"], spans["rowspan"], max(row, 0)))
            opened = None
    return cells


class Table:
    def __init__(self, folder: Path, threads: int):
        shipped = read_yaml(folder / "inference.yml")
        self.tokens = table_tokens(shipped["PostProcess"]["character_dict"])
        self.version = version_of(folder / "inference.onnx")
        self.session = cpu_session(folder / "inference.onnx", threads)

    def __call__(self, image: np.ndarray) -> list[Cell]:
        """一張表格的 RGB 影像 -> 其儲存格，影像座標。"""
        longest = max(image.shape[:2])
        scale = 488 / longest
        resized = cv2.resize(image[:, :, ::-1], None, fx=scale, fy=scale)  # 模型期望 BGR
        pixels = (resized.astype(np.float32) / 255 - MEAN) / STD
        canvas = np.zeros((488, 488, 3), np.float32)
        canvas[:pixels.shape[0], :pixels.shape[1]] = pixels[:488, :488]
        boxes, scores = infer(self.session, {self.session.get_inputs()[0].name: canvas.transpose(2, 0, 1)[None]})[:2]
        tokens, at = [], []
        for step, index in enumerate(scores[0].argmax(1)):
            token = self.tokens[index]
            if token == "eos":
                break
            tokens.append(token)
            at.append(boxes[0][step] * longest)  # 框是補白正方形的比例
        return decode_table(tokens, np.array(at).reshape(len(at), 8))


def cluster(values: list[float], gap: float) -> list[float]:
    """排序後的位置；比 gap 更近的值是同一條格線。"""
    groups: list[list[float]] = []
    for value in sorted(values):
        if groups and value - groups[-1][-1] <= gap:
            groups[-1].append(value)
        else:
            groups.append([value])
    return [sum(group) / len(group) for group in groups]


def _without_frames(lines: np.ndarray, stamps: Sequence[Sequence[float]], reach: tuple[int, int]) -> np.ndarray:
    """去除落在印章內之直線的遮罩：方章的框會冒充儲存格。印章下的表格線延伸超出它；照片中它們傾斜斷裂，由 `reach`（列, 欄）
    重新接起。"""
    if not stamps:
        return lines
    _, labels, found, _ = cv2.connectedComponentsWithStats(cv2.dilate(lines, np.ones(reach, np.uint8)))
    x, y, width, height = found[:, :4].T
    kept = np.ones(len(found), bool)
    down, right = (size // 2 + 2 for size in reach)
    for x0, y0, x1, y1 in stamps:
        kept &= ~((x >= x0 - right) & (y >= y0 - down) & (x + width <= x1 + right) & (y + height <= y1 + down))
    kept[0] = True  # 遮罩中背景本來就是 0
    return np.where(kept[labels.astype(np.intp)], lines, 0).astype(np.uint8)


def closed_boxes(image: np.ndarray, text_height: float, stamps: Sequence[Sequence[float]] = ()) -> list[tuple]:
    """頁面格線圍住的內容：每個表格的每個儲存格框。"""
    gray = cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)
    ink = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 31, 15)
    # 此長度的筆劃是格線：比任何字元內筆劃長
    length = max(8, int(text_height * 1.1))
    across = cv2.morphologyEx(ink, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (length * 2, 1)))
    down = cv2.morphologyEx(ink, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, length)))
    across, down = _without_frames(across, stamps, (3, length)), _without_frames(down, stamps, (length, 3))
    lines = cv2.dilate(cv2.bitwise_or(across, down), np.ones((3, 3), np.uint8))
    count, _, stats, _ = cv2.connectedComponentsWithStats(255 - lines, connectivity=4)
    height, width = gray.shape
    boxes = []
    for x, y, w, h, area in stats[1:count]:
        outside = x == 0 or y == 0 or x + w == width or y + h == height
        if not outside and w >= text_height * 0.8 and h >= text_height * 0.7 and area >= 0.8 * w * h:
            boxes.append((float(x), float(y), float(x + w), float(y + h)))
    return boxes


def ruled_tables(image: np.ndarray, text_height: float) -> list[list[tuple]]:
    """整頁各表格的儲存格，用於其行的讀取順序。內含其他框者（如頁面外框）不是儲存格，填不滿其格網的框不是表格。"""
    boxes = closed_boxes(image, text_height)
    reach = text_height * 0.6
    boxes = [a for a in boxes if not any(
        b is not a and a[0] < (b[0] + b[2]) / 2 < a[2] and a[1] < (b[1] + b[3]) / 2 < a[3]
        and (b[2] - b[0]) * (b[3] - b[1]) < (a[2] - a[0]) * (a[3] - a[1]) for b in boxes)]
    tables: list[list[tuple]] = []
    for box in boxes:
        near = [table for table in tables if any(
            box[0] - reach < other[2] and other[0] - reach < box[2]
            and box[1] - reach < other[3] and other[1] - reach < box[3] for other in table)]
        tables = [table for table in tables if table not in near] + [[box, *(cell for table in near for cell in table)]]
    # 比 ruled_cells 低：低儲存格間的格線占格網更多，雜線反正會檢查
    return [table for table in tables if len(table) > 1 and _fills(table, 0.75)]


def split_at_rules(polygon: np.ndarray, tables: list[list[tuple]]) -> list[np.ndarray]:
    """橫跨相鄰兩個儲存格的橫行多邊形（左上、右上、右下、左下） -> 每格一段；其他原樣回傳。偵測器常把隔著欄線的兩格框
    成一行，辨字讀成沒有空白的一串，之後誰也分不開。

    只切在表格內部的欄線：兩側各是一個儲存格，且兩段都容得下字。合併儲存格裡沒有欄線，跨欄標題保持完整。"""
    top_left, top_right, bottom_right, bottom_left = polygon
    left, right = float(min(top_left[0], bottom_left[0])), float(max(top_right[0], bottom_right[0]))
    height = float(np.linalg.norm(bottom_left - top_left))
    if right - left <= 1.5 * height:  # 直欄或單字
        return [polygon]
    middle = float(polygon[:, 1].mean())
    across = [cell for table in tables for cell in table if cell[1] < middle < cell[3]]
    least = height * 0.6  # 窄於此的一段是偵測框外擴壓過欄線，不是另一格的字
    cuts: list[tuple[float, float]] = []  # 各欄線的 (左格右緣, 右格左緣)
    for before, after in sorted((a, b) for a in across for b in across if 0 <= b[0] - a[2] <= least):
        start = cuts[-1][1] if cuts else left
        if before[2] - start >= least and right - after[0] >= least:
            cuts.append((before[2], after[0]))
    if not cuts:
        return [polygon]

    def at(x: float) -> tuple[np.ndarray, np.ndarray]:
        """上下兩邊在水平位置 x 的點。"""
        return tuple(first + (second - first) * np.clip((x - first[0]) / (second[0] - first[0]), 0, 1)
                     for first, second in ((top_left, top_right), (bottom_left, bottom_right)))

    starts = [(top_left, bottom_left), *(at(after) for _, after in cuts)]
    ends = [*(at(before) for before, _ in cuts), (top_right, bottom_right)]
    return [np.array([top, end_top, end_bottom, bottom], polygon.dtype)
            for (top, bottom), (end_top, end_bottom) in zip(starts, ends)]


def _fills(cells: list[tuple], share: float = 0.85) -> bool:
    """儲存格是否覆蓋其跨越的格網？有部分開放時，那裡的內容不屬於任何儲存格。"""
    width = max(c[2] for c in cells) - min(c[0] for c in cells)
    height = max(c[3] for c in cells) - min(c[1] for c in cells)
    return sum((c[2] - c[0]) * (c[3] - c[1]) for c in cells) >= share * width * height


def ruled_cells(image: np.ndarray, text_height: float, stamps: Sequence[Sequence[float]] = ()) -> list[Cell]:
    """用格線畫的表格儲存格，精確處由模型猜測；線未圍成格網（如無框表格）時為 []。`stamps` 是影像上印章框。"""
    boxes = closed_boxes(image, text_height, stamps)
    if len(boxes) < 2:
        return []
    gap = text_height * 0.6
    xs = cluster([b[0] for b in boxes] + [b[2] for b in boxes], gap)
    ys = cluster([b[1] for b in boxes] + [b[3] for b in boxes], gap)
    if not _fills(boxes):
        return []  # 格網有部分開放：讓模型決定

    def nearest(edges: list[float], value: float) -> int:
        return min(range(len(edges)), key=lambda i: abs(edges[i] - value))

    cells = [Cell(b, max(1, nearest(xs, b[2]) - nearest(xs, b[0])), max(1, nearest(ys, b[3]) - nearest(ys, b[1])),
                  nearest(ys, b[1])) for b in boxes]
    return sorted(cells, key=lambda c: (c.row, c.bbox[0]))


def fill(cells: list[Cell], lines: list[dict]) -> tuple[list[list[dict]], list[dict]]:
    """把每行放進持有其大部分的儲存格。-> (各格的行, 剩下的行)。"""
    held: list[list[dict]] = [[] for _ in cells]
    left = []
    for line in lines:
        shares = [overlap(line["bbox"], cell.bbox) for cell in cells]
        best = max(range(len(cells)), key=shares.__getitem__, default=None)
        if best is None or shares[best] == 0:
            left.append(line)
        else:
            held[best].append(line)
    return held, left


def table_html(cells: list[Cell], held: list[list[dict]]) -> str:
    rows: dict[int, list[str]] = {}
    for cell, lines in zip(cells, held):
        span = "".join(f' {name}="{value}"' for name, value in (("colspan", cell.colspan), ("rowspan", cell.rowspan))
                       if value > 1)
        rows.setdefault(cell.row, []).append(
            f"<td{span}>{html.escape(''.join(line['text'] for line in lines), quote=False)}</td>")
    return "<table>" + "".join(f"<tr>{''.join(rows[r])}</tr>" for r in sorted(rows)) + "</table>"


def move(box: Sequence[float], matrix: np.ndarray) -> list[int]:
    """經軸對齊 3x3 矩陣的 [x0, y0, x1, y1]。"""
    corners = matrix @ np.array([[box[0], box[2]], [box[1], box[3]], [1, 1]], np.float64)
    low, high = corners[:2].min(1), corners[:2].max(1)
    return [round(float(low[0])), round(float(low[1])), round(float(high[0])), round(float(high[1]))]


def _shift(box: Sequence[float], x: int, y: int) -> list[float]:
    return [box[0] + x, box[1] + y, box[2] + x, box[3] + y]


class Structure:
    def __init__(self, folder: Path, threads: int):
        self.layout = Layout(folder / "layout", threads)
        self.table = Table(folder / "table", threads)

    def describe(self, image: np.ndarray, result: dict, stamp_fields: Sequence[str] = ()) -> dict:
        """原樣送入的頁面與其上讀到的內容 -> 相同結果，文字改為 Markdown，加上 regions 與 fields。

        爭議字元保留標記；欄位改帶選定讀法與 `review`。框保持在原送影像座標。彼此矛盾的金額與日期在 `warnings` 指名，其
        行與欄位交人檢查。有 `stamp_fields` 時另附印章，以及各欄位的位置與是否蓋章（stamp_check.places）。
        """
        turn = result.get("rotation", 0)
        upright = quarter_turn(turn, image.shape[1], image.shape[0])
        lines = [{"text": line.get("marked") or line["text"], "plain": line["text"],
                  "review": line.get("status") == "review", "confidence": line.get("confidence"),
                  **{key: line.get(key) for key in ("stamp", "sheet", "note", "upward")},
                  "bbox": move(line["bbox"], upright)}
                 for line in result["lines"]]
        found = checks.of_page(lines)
        contradicted = {at: finding.code for finding in reversed(found) for at in finding.lines}
        for at in contradicted:
            lines[at]["review"] = True

        def places(name: str) -> list[np.ndarray]:
            return [cv2.perspectiveTransform(np.array([part["polygon"]], np.float64), upright)[0].astype(np.float32)
                    for part in result.get(name, [])]

        page, notes = np.ascontiguousarray(np.rot90(image, turn // 90)), places("notes")
        stamped = stamps.on_page(sheets.without(page, notes))  # 便利貼是彩色的，其上內容不在表單上
        document = self(page, lines, places("sheets"), notes, stamped, stamp_fields)
        back = np.linalg.inv(upright)
        for part in (*document["regions"], *document["fields"]):
            part["bbox"] = move(part["bbox"], back)
        answer = {**result, "text": document["markdown"], "regions": document["regions"], "fields": document["fields"]}
        if stamp_fields:
            answer["stamps"] = [{"bbox": move(stamp.box, back), "color": stamp.colour} for stamp in stamped]
            answer["stamp_places"] = [{**place, "bbox": move(place["bbox"], back)} for place in document["stamp_places"]]
        if found:
            answer["lines"] = [{**line, "contradicted": contradicted[at]} if at in contradicted else line
                               for at, line in enumerate(result["lines"])]
            answer["review"] = sum(line.get("status") == "review" or "contradicted" in line for line in answer["lines"])
            answer["warnings"] = [{"code": finding.code, "labels": list(finding.labels)} for finding in found]
        return answer

    def __call__(self, image: np.ndarray, lines: list[dict], upper: Sequence[np.ndarray] = (),
                 notes: Sequence[np.ndarray] = (), found: Sequence[stamps.Found] = (),
                 stamp_fields: Sequence[str] = ()) -> dict:
        """正立 RGB 頁面與其行（頁面座標 bbox） -> {markdown, regions, fields, stamp_places}。`upper` 與 `notes` 是壓在頁面
        上的紙張與便利貼，`found` 是其上印章：每張紙單獨拆解，使表格或區域不跨紙，印章也不算給另一張紙上的位置。向上延伸
        或位於便利貼上的內容不屬任何列或欄位。"""
        blocks: list[dict] = []
        fields: list[dict] = []
        places: list[dict] = []
        bare = sheets.without(image, notes)
        parts = Regions(list(upper))
        lies_on = [parts.place(np.reshape(stamp.box, (2, 2)))[0] for stamp in found]
        for number, polygon in enumerate((None, *upper), 1):
            x0, y0, page = 0, 0, sheets.without(bare, upper)
            if polygon is not None:
                x0, y0 = (max(0, int(low)) for low in polygon.min(0))
                right, bottom = (int(np.ceil(high)) for high in polygon.max(0))
                page = np.ascontiguousarray(bare[y0:bottom, x0:right])
            own = [line for line in lines if (line.get("sheet") or 1) == number and not line.get("note")]
            here = [at for at, sheet in enumerate(lies_on) if sheet == number]
            stamped = [found[at]._replace(box=_shift(found[at].box, -x0, -y0)) for at in here]
            part = self._sheet(page, [{**line, "bbox": _shift(line["bbox"], -x0, -y0)} for line in own],
                               [stamp.box for stamp in stamped])
            for entry in (*part["regions"], *part["fields"]):
                entry["bbox"] = _shift(entry["bbox"], x0, y0)
                if upper:
                    entry["sheet"] = number
            blocks += part["regions"]
            fields += part["fields"]
            if stamp_fields:
                places += [{**place, "bbox": _shift(place["bbox"], x0, y0), "stamps": [here[at] for at in place["stamps"]]}
                           for place in stamp_check.places(stamp_fields, part["tables"], part["outside"], stamped)]
        for number, polygon in enumerate(notes, 1):
            written = [line for line in lines if line.get("note") == number]
            low, high = polygon.min(0), polygon.max(0)
            blocks.append({"type": "note", "bbox": [round(float(at)) for at in (*low, *high)], "score": 1.0,
                           "text": "\n".join(line["text"] for line in written),
                           **({"sheet": written[0].get("sheet") or 1} if upper and written else {})})
        return {"markdown": markdown(blocks), "regions": blocks, "fields": fields, "stamp_places": places}

    def _sheet(self, image: np.ndarray, lines: list[dict], found: Sequence[Sequence[float]]) -> dict:
        """單張紙、其行與印章框 -> 依閱讀順序的區域、欄位、各表格儲存格及其行，以及表格外的行。"""
        regions = self.layout(image)
        owner: dict[int, list[dict]] = {i: [] for i in range(len(regions))}
        loose = []
        for line in lines:
            shares = [overlap(line["bbox"], region.bbox) for region in regions]
            best = max(range(len(regions)), key=shares.__getitem__, default=None)
            if best is None or shares[best] < 0.5:
                loose.append(line)
            else:
                owner[best].append(line)
        aside = [line for line in loose if line.get("upward")]
        loose = [line for line in loose if not line.get("upward")]
        blocks = []
        outside, fields = list(loose), []  # 所有表格外的行；表格容納的內容
        tables: list[list[form_fields.Place]] = []
        for i, region in enumerate(regions):
            block = {"type": region.type, "bbox": [round(v) for v in region.bbox], "score": round(region.score, 2)}
            if region.type == "table":
                pad = max(12, int(0.015 * max(image.shape[:2])))  # 框可能切穿外框線
                x0, y0 = max(0, int(region.bbox[0]) - pad), max(0, int(region.bbox[1]) - pad)
                crop = image[y0:int(region.bbox[3]) + pad + 1, x0:int(region.bbox[2]) + pad + 1]
                cells = []
                if min(crop.shape[:2]) >= 16:
                    heights = sorted(line["bbox"][3] - line["bbox"][1] for line in owner[i])
                    cells = ruled_cells(crop, heights[len(heights) // 2] if heights else 24,
                                        [_shift(box, -x0, -y0) for box in found]) or self.table(crop)
                local = [{**line, "bbox": [line["bbox"][0] - x0, line["bbox"][1] - y0,
                                           line["bbox"][2] - x0, line["bbox"][3] - y0]} for line in owner[i]]
                held, left = fill(cells, local)
                tables.append([form_fields.Place(_shift(cell.bbox, x0, y0), cell.row, cell.rowspan, [
                    {**line, "bbox": _shift(line["bbox"], x0, y0)} for line in inside])
                    for cell, inside in zip(cells, held)])
                block["html"] = table_html(cells, held)
                for field in form_fields.of_table([form_fields.Place(cell.bbox, cell.row, cell.rowspan, inside)
                                                   for cell, inside in zip(cells, held)]):
                    x, y, right, bottom = field["bbox"]
                    fields.append({**field, "bbox": [x + x0, y + y0, right + x0, bottom + y0]})
                # 不得因表格模型漏掉一格而使任何讀到的內容消失
                block["text"] = "\n".join(line["text"] for line in left)
            else:
                aside += [line for line in owner[i] if line.get("upward")]
                owner[i] = [line for line in owner[i] if not line.get("upward")]
                block["text"] = "\n".join(line["text"] for line in owner[i])
                outside += owner[i]
            blocks.append(block)
        for line in loose:  # 所有區域之外：保持由上至下的位置
            at = next((n for n, b in enumerate(blocks) if b["bbox"][1] > line["bbox"][1]), len(blocks))
            blocks.insert(at, {"type": "text", "bbox": [round(v) for v in line["bbox"]], "score": 0.0,
                               "text": line["text"]})
        for line in aside:  # 它在其他旁邊向上延伸並跟在其後；在表格中留在其格內
            blocks.append({"type": "text", "bbox": [round(v) for v in line["bbox"]], "score": 0.0, "text": line["text"]})
        return {"regions": blocks, "fields": form_fields.of_lines(outside) + fields, "tables": tables, "outside": outside}


def markdown(blocks: list[dict]) -> str:
    parts = []
    for block in blocks:
        text = block.get("text", "")
        if block["type"] == "table":
            parts += [block["html"], text]
        elif block["type"] == "note" and text:
            parts.append("\n".join(f"> {line}" for line in text.split("\n")))
        elif block["type"] in TITLES and text:
            parts.append(f"{TITLES[block['type']]} {text.replace(chr(10), '')}")
        elif block["type"] in PICTURES:
            parts += [f"![{block['type']}]()", text]
        else:
            parts.append(text)
    return "\n\n".join(part for part in parts if part)
