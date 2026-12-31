"""第 3 階段與主流程：前處理、偵測、每行平行讀兩次、裁定，只把爭議行送給第三個讀取器。

每個 worker 行程內有一個引擎。兩個 CTC 讀取器在 CPU 上執行。啟用 `coreml`（預設開啟）時，偵測、讀取器 A 與讀取器 B（MPS
BF16）針對其形狀在服務的推論行程中以 GPU 執行。
"""
from __future__ import annotations

import logging
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field, replace
from functools import partial

import numpy as np

from config import Config
from pipeline import stamps
from pipeline.arbiter import (REVIEW, Arbitrator, apply_third_readings, covered, finalise, for_decoder,
                              load_common_characters)
from pipeline.chars import attach
from pipeline.detector import FAINT, TextDetector, crop_line, is_blank, is_vertical, reduction
from pipeline.dewarp import LONGEST, Dewarp, Warp, document_quad, holds, looks_photographed, runs_within, spreads
from pipeline.direction import set_right
from pipeline.layout import page_order
from pipeline.orientation import Orientation
from pipeline.preprocess import PageContext, PreparedPage, prepare
from pipeline.preprocess.stages.geometry import closer, line_height, quarter_turn, straighter
from pipeline.regions import Regions
from pipeline.reread import reread
from pipeline.structure import ruled_tables, split_at_rules
from recognizers import ppocr_v6_reader
from recognizers.base import LineRead, ReadOptions

log = logging.getLogger("uvicorn.error")

# 高的行視為直欄由上往下讀，除非 PP-OCRv6 對它作為向上行的把握有這麼高，且比直欄讀法高出這麼多。長為寬這麼多倍的一段就
# 足以判斷
UPWARD, UPWARD_LEAD, UPWARD_PIECE = 0.75, 0.25, 10

# 裁切圖 -> 各自的 decoder 文字，沒有時為 ""
ThirdReader = Callable[[list[np.ndarray]], list[str]]
# 頁面或其一部分 -> 在其上找到的行
Detect = Callable[[np.ndarray], list[np.ndarray]]

# 讀取器 A 對淡行字元平均需要多少把握：在合成頁面上量測，褪色印刷可讀到 0.99 以上，背面透出的字有一半低於 0.63
FAINT_SURE = 0.9
# 已攤平頁面上，行多邊形每邊用於給出其 bbox 的點數：行在那裡是彎的
SIDE_POINTS = 32


@dataclass
class Segmented:
    page: PreparedPage
    turn: int  # 頁面為轉正而逆時針旋轉的度數
    regions: Regions  # 壓在頁面上的紙張與便條
    plain: tuple[np.ndarray, np.ndarray]  # 頁面，以及去除其上物品的頁面
    lifted: tuple[np.ndarray, np.ndarray]  # 同樣兩者但去掉紅色印章墨跡
    tables: list = field(default_factory=list)  # 頁面上各表格的儲存格
    polygons: list[np.ndarray] = field(default_factory=list)
    crops: list[np.ndarray] = field(default_factory=list)
    vertical: list[bool] = field(default_factory=list)
    stamped: list[stamps.Part | None] = field(default_factory=list)  # 印章與各行的關係
    upward: list[bool] = field(default_factory=list)  # 橫躺、向上延伸；多邊形從第一個字元起
    # 攤平頁面未包含、從原始照片讀取的部分：其上方與下方
    before: Segmented | None = None
    after: Segmented | None = None

    def in_order(self) -> list[Segmented]:
        """為此頁讀取的所有內容，各有自己的座標，依閱讀順序。"""
        return [part for part in (self.before, self, self.after) if part is not None]

    def add(self, polygon: np.ndarray, part: stamps.Part | None) -> None:
        """一行，除非其中沒有任何文字。在印章下的行從去除紅墨的頁面裁切。"""
        whole, lowest = self.lifted if part == "over" else self.plain
        # 被截斷的行不得吃進覆蓋它的東西的邊緣
        above = self.regions and self.regions.place(polygon) != (1, None)
        crop = crop_line(whole if above else lowest, polygon)
        if not is_blank(crop, FAINT):
            self.polygons.append(polygon)
            self.crops.append(crop)
            self.vertical.append(is_vertical(crop))
            self.stamped.append(part)
            self.upward.append(False)

    def only(self, places: list[int]) -> Segmented:
        """同一頁面只含這些行。"""
        return replace(self, **{name: [getattr(self, name)[at] for at in places] for name in LINES})

    def with_lines(self, other: Segmented) -> Segmented:
        return replace(self, **{name: getattr(self, name) + getattr(other, name) for name in LINES})


LINES = ("polygons", "crops", "vertical", "stamped", "upward")


class DualReadEngine:
    dewarp: Dewarp | None = None  # 沒有其模型時，拍攝頁面照原樣讀取

    def __init__(self, config: Config, third_reader: ThirdReader | None = None):
        self.third_reader = third_reader
        self.config = config
        ppocr = config.models.ppocr
        self.detector = TextDetector(ppocr / "det", config.detector, config.cpu.det_threads, config.coreml)
        self.reader_a = ppocr_v6_reader.from_config(config)
        folder = config.models.orientation
        wanted = config.preprocess.orientation and (folder / "inference.onnx").is_file()
        self.orientation = Orientation(folder, config.cpu.det_threads, self.detector, self.reader_a.read) if wanted else None
        weights = config.models.dewarp / "inference.onnx"
        self.dewarp = Dewarp(weights, config.cpu.det_threads) if weights.is_file() else None
        self.arbitrate = Arbitrator(config.arbiter, load_common_characters(config.models.common_chars))
        self.parallel = ThreadPoolExecutor(1, thread_name_prefix="reader-a")
        self._reader_b = None

    @property
    def reader_b(self):
        """首次使用時載入：只跑 PP-OCRv6 的行程永不匯入 PyTorch。"""
        if self._reader_b is None:
            from recognizers.sikadeer_flash_reader import SikaDeerFlashReader

            recognizer = self.config.recognizer
            self._reader_b = SikaDeerFlashReader(self.config.models.sikadeer, self.config.cpu.reader_b_threads,
                                                 recognizer.b_backend, recognizer.b_height, recognizer.b_max_ratio,
                                                 recognizer.b_batch, recognizer.traditional_only, self.config.coreml,
                                                 self.config.models.sikadeer_full)
        return self._reader_b

    def versions(self) -> dict[str, str | None]:
        """本引擎每次讀取所經過的權重，供頁面結果使用。"""
        found = {"pp_ocrv6_det": self.detector.version, "pp_ocrv6_rec": self.reader_a.version}
        if self.orientation:
            found["orientation"] = self.orientation.version
        return found

    def _also_read_with(self, page: PreparedPage) -> dict[str, str | None]:
        """此頁除上述之外經過的權重。"""
        return {"dewarp": self.dewarp.version} if self.dewarp and page.warp is not None else {}

    @staticmethod
    def _rotate_prepared(page: PreparedPage, turn: int) -> PreparedPage:
        """將已處理頁面旋轉四分之一轉，同時保留精確的反向映射。"""
        if not turn:
            return page
        k = turn // 90
        height, width = page.image.shape[:2]
        q = quarter_turn(turn, width, height)
        rotated = np.ascontiguousarray(np.rot90(page.image, k))
        to_original = page.to_original @ np.linalg.inv(q)
        base = page.base
        if base is not None:
            bh, bw = base.image.shape[:2]
            qb = quarter_turn(turn, bw, bh)
            base = PageContext(
                image=np.ascontiguousarray(np.rot90(base.image, k)),
                matrix=qb @ base.matrix,
                angle=base.angle,
                applied=base.applied,
                timings_ms=(),
                requested_angle=None,
            )
        return PreparedPage(
            image=rotated,
            to_original=to_original,
            angle=page.angle,
            applied=page.applied,
            timings_ms=page.timings_ms,
            base=base,
        )

    def prepared(
        self,
        image: np.ndarray,
        turn: int,
        *,
        _page: PreparedPage | None = None,
        lone: bool = False,
    ) -> tuple[PreparedPage, Regions, Detect, list[np.ndarray]]:
        """讀取用的頁面、壓在上面的紙張與便條、在其上尋找行的方式，以及找到的行。`lone` 頁面已知其上沒有任何東西，不做尋找。

        這些行顯示頁面還缺什麼：行傾斜時，依該角度重新處理；偵測器看到的行太小難以讀好時，需看得更近，已完整看過的頁面則
        放大。只有這種頁面會看第二次。"""
        options = self.config.preprocess
        page = _page if _page is not None else prepare(image, options, turn)
        find = (lambda _: Regions()) if lone else Regions.of
        regions, detector = find(page.image), self.detector
        lines = regions.detect(page.image, detector)
        if options.enlarge_below or options.deskew:
            seen = reduction(page.image.shape, self.config.detector.max_side)
            larger, look = closer(line_height(lines), seen, max(page.image.shape[:2]), options)
            angle = straighter(lines, page.angle, options)
            if larger > 1 or angle is not None:
                page = prepare(image, options, turn, larger, angle, _base=page.base)
                regions = find(page.image)
            if look is not None:
                detector = partial(self.detector, look=look)
            if larger > 1 or angle is not None or look is not None:
                lines = regions.detect(page.image, detector)
        return page, regions, partial(regions.detect, detector=detector), lines

    def _upright(self, image: np.ndarray) -> tuple[PreparedPage | None, int]:
        """處理並轉到應有朝向的頁面 -> (page, 逆時針旋轉度數)；沒有東西可判斷方向時不回傳頁面。"""
        if not self.orientation:
            return None, 0
        page = prepare(image, self.config.preprocess, 0)
        turn = self.orientation.page_turn(page.image)
        return self._rotate_prepared(page, turn), turn

    def _warp(self, image: np.ndarray, page: PreparedPage | None, turn: int) -> tuple[Warp, np.ndarray] | None:
        """照片中拍攝的文件如何攤平，以及文件四角；照原樣讀取的頁面一律為 None。"""
        height, width = image.shape[:2]
        if not self.dewarp or not 1 < min(width, height) <= max(width, height) <= LONGEST:
            return None
        try:
            found = document_quad(image)
            if not found or not looks_photographed(*found, width, height):
                return None
            # 壓在頁面上的東西在自己的頁面上是平的，而模型只知道一個
            if Regions.of((page or prepare(image, self.config.preprocess, turn)).image):
                return None
            upright = np.ascontiguousarray(np.rot90(image, turn // 90))
            warp = self.dewarp.warp(upright, np.linalg.inv(quarter_turn(turn, width, height)))
            return None if spreads(warp.outline(), found[1]) else (warp, found[1])
        except Exception as error:  # 頁面仍可照原樣讀取；其內容不寫入日誌
            log.warning("a page is read without flattening it: %s", type(error).__name__)
            return None

    def segment(self, image: np.ndarray, dewarp: bool = True) -> Segmented:
        """RGB 頁面 -> 拉直的行裁切圖；沒有任何文字的框被丟棄。印章下的行從去除印墨的頁面裁切，橫躺的行在此轉正。拍攝的頁面
        先攤平，除非 `dewarp` 指示照原樣讀。"""
        upright, turn = self._upright(image)
        found = self._warp(image, upright, turn) if dewarp else None
        if found is None:
            return self._segment(image, turn, upright)
        warp, document = found
        # 文件周圍的文字從原始照片讀取：一行只有在兩者都看到時（在文件上且在網格涵蓋範圍內）才僅屬攤平頁面。照片已搜尋
        # 過紙張與便條，那是第一次查看中最久的步驟
        sent = self._segment(image, turn, upright, lone=True)
        outline = warp.outline()
        quads = [sent.page.original_points(polygon) for polygon in sent.polygons]
        beyond = [at for at, quad in enumerate(quads) if not (holds(outline, quad) and holds(document, quad))]
        middle = (warp.grid[1].mean() + 1) / 2 * sent.page.image.shape[0]
        above = [at for at in beyond if sent.polygons[at][:, 1].mean() < middle]
        before, after = (sent.only(places) if places else None
                         for places in (above, [at for at in beyond if at not in above]))
        del sent  # 只有其中仍有內容待讀時才保留其影像
        flat = warp.flatten(np.ascontiguousarray(np.rot90(image, turn // 90)))
        upright, again = self._upright(flat)  # 在行已拉直的攤平頁面上重新判斷
        segmented = self._segment(flat, again, upright, lone=True)
        segmented = replace(segmented, page=replace(segmented.page, warp=warp), turn=(turn + again) % 360,
                            before=before, after=after)
        # 超出攤平頁面的行只有部分在其上：整行從原照片讀一次
        whole = [quads[at] for at in beyond]
        return segmented.only([at for at, polygon in enumerate(segmented.polygons)
                               if not runs_within(segmented.page.original_points(polygon), whole)])

    def _segment(self, image: np.ndarray, turn: int, upright: PreparedPage | None, lone: bool = False) -> Segmented:
        """對單張原樣照片執行 segment()，偏離正立 `turn` 度。"""
        page, regions, detect, lines = self.prepared(image, turn, _page=upright, lone=lone)
        lifted, polygons, parts = stamps.separate(page.image, lines, detect, roi=not regions)
        segmented = Segmented(page, turn, regions, (page.image, regions.lowest(page.image)), (lifted, regions.lowest(lifted)))
        if polygons:
            height = np.median([np.linalg.norm(polygon[3] - polygon[0]) for polygon in polygons])
            segmented.tables = ruled_tables(page.image, float(height))
        for polygon, part in zip(polygons, parts):
            for piece in split_at_rules(polygon, segmented.tables):
                segmented.add(piece, part)
        segmented.upward = self._run_up(segmented.crops, segmented.vertical)
        for at in np.flatnonzero(segmented.upward):
            # 其左下角是文字的左上角：每個讀取器拿到的都是照閱讀方向的行
            segmented.polygons[at] = np.roll(segmented.polygons[at], 1, axis=0)
            segmented.crops[at] = np.ascontiguousarray(np.rot90(segmented.crops[at], 3))
            segmented.vertical[at] = False
        return self._without_show_through(segmented)

    def _without_show_through(self, segmented: Segmented) -> Segmented:
        """淡行只在讀取器 A 有把握時保留：背面透出的字是鏡像的，讀出來不成內容，而褪色的字讀得和其他一樣好。"""
        faint = [at for at, crop in enumerate(segmented.crops) if is_blank(crop)]
        if not faint:
            return segmented
        reads = self.reader_a.read([np.rot90(segmented.crops[at]) if segmented.vertical[at] else segmented.crops[at]
                                    for at in faint])
        unsure = {at for at, read in zip(faint, reads)
                  if not read.confidences or np.mean(read.confidences) < FAINT_SURE}
        return segmented.only([at for at in range(len(segmented.crops)) if at not in unsure])

    def _set_right(self, segmented: Segmented, reads: list[LineRead], banned: str) -> tuple[Segmented, list[LineRead], list[int]]:
        """橫跨詞彙走向的行沿詞彙方向重新裁切。-> 行、讀取器 A 對它們的讀法，以及原本哪些行保留；新行接在其後。每張紙與便條
        單獨查看，使任何行都不會由兩者拼成，且不含向上的行。"""
        papers: dict[tuple[int, int | None], list[int]] = {}
        for at, polygon in enumerate(segmented.polygons):
            if not segmented.upward[at]:
                papers.setdefault(segmented.regions.place(polygon), []).append(at)
        dropped: set[int] = set()
        new = segmented.only([])
        for lines in papers.values():
            turned = set_right([segmented.polygons[at] for at in lines], [segmented.vertical[at] for at in lines],
                               [reads[at] for at in lines])
            gone = {lines[at] for at in turned.dropped}
            stamped = any(segmented.stamped[at] == "over" for at in gone)
            for polygon in turned.polygons:
                new.add(polygon, "over" if stamped else None)
            dropped |= gone
        kept = [at for at in range(len(reads)) if at not in dropped]
        if not dropped:
            return segmented, reads, kept
        return segmented.only(kept).with_lines(new), [reads[at] for at in kept] + self._read_a(new, banned), kept

    def _run_up(self, crops: list[np.ndarray], vertical: list[bool]) -> list[bool]:
        """哪些高行其實是橫躺、向上延伸的文字，如貼在頁邊的便條。"""
        upward = [False] * len(crops)
        tall = [at for at, column in enumerate(vertical) if column]
        if not tall:
            return upward
        pieces = [crops[at][:UPWARD_PIECE * crops[at].shape[1]] for at in tall]
        down = self.reader_a.read([np.rot90(piece) for piece in pieces])
        up = self.reader_a.read([np.rot90(piece, 3) for piece in pieces])
        for at, column, line in zip(tall, down, up):
            sure, other = (float(np.mean(read.confidences)) if read.confidences else 0.0 for read in (line, column))
            # 一個字元說明不了什麼，點或橫線兩邊讀起來一樣
            upward[at] = sum(map(str.isalnum, line.text)) > 1 and sure >= UPWARD and sure - other >= UPWARD_LEAD
        return upward

    def _read_a(self, segmented: Segmented, banned: str = "") -> list[LineRead]:
        # PP-OCRv6 只由左至右讀，因此直欄要橫躺
        crops = [np.rot90(c) if v else c for c, v in zip(segmented.crops, segmented.vertical)]
        under_stamp = [at for at, part in enumerate(segmented.stamped) if part == "over"]
        return reread(crops, self.reader_a.read(crops, banned), under_stamp, lambda again: self.reader_a.read(again, banned))

    @staticmethod
    def _place(segmented: Segmented, index: int, line: dict) -> dict:
        polygon = segmented.polygons[index]
        low, high = polygon.min(0), polygon.max(0)
        line["bbox"] = [float(low[0]), float(low[1]), float(high[0]), float(high[1])]
        line["polygon"] = polygon
        line["vertical"] = segmented.vertical[index]
        if segmented.stamped[index]:
            line["stamp"] = segmented.stamped[index]
        if segmented.upward[index]:
            line["upward"] = True
        if segmented.regions:
            sheet, note = segmented.regions.place(polygon)
            if segmented.regions.upper:
                line["sheet"] = sheet
            if note:
                line["note"] = note
            if segmented.regions.cut_off(polygon):
                line["cut_off"] = True
        return line

    @staticmethod
    def _parts(segmented: Segmented, shape: tuple[int, ...]) -> dict[str, list[dict]]:
        """上層紙張與便條在原始影像上的位置；沒有時，頁面無任何項目。"""
        def points(polygon: np.ndarray) -> list[list[int]]:
            original = np.clip(segmented.page.original_points(polygon), 0, np.array([shape[1], shape[0]]))
            return [[round(float(x)), round(float(y))] for x, y in original]

        upper, notes = segmented.regions.upper, segmented.regions.notes
        return {**({"sheets": [{"sheet": at, "polygon": points(part)} for at, part in enumerate(upper, 2)]} if upper else {}),
                **({"notes": [{"note": at, "polygon": points(part)} for at, part in enumerate(notes, 1)]} if notes else {})}

    @staticmethod
    def _boxes(line: dict, reading: LineRead, chars: bool) -> None:
        """記下此行詞框與字元框的來源：PP-OCRv6 讀到了什麼、在哪裡。chars：呼叫端另外要字元框。"""
        if reading.spans:
            line["_chars"] = (reading.text, reading.confidences, reading.spans, chars)

    @staticmethod
    def _finish(segmented: Segmented, lines: list[dict], shape: tuple[int, ...]) -> list[dict]:
        """在拉直頁面上的閱讀順序，座標在原始影像上。"""
        lines = page_order(lines, segmented.tables)
        limit = np.array([shape[1], shape[0]])
        flattened = segmented.page.warp is not None
        for line in lines:
            polygon = line.pop("polygon")
            if "_chars" in line:  # 文字定稿時，行自身的多邊形在原始座標中切分
                reading, confidences, spans, chars = line.pop("_chars")
                # 攤平頁面上切的是平的行，每個四邊形各自沿彎曲帶回
                frame, *back = ((polygon, segmented.page.to_page) if flattened
                                else (segmented.page.original_points(polygon),))
                line["_place"] = (reading, confidences, spans, chars, frame, line["vertical"], (shape[1], shape[0]), *back)
            points = np.clip(segmented.page.original_points(polygon), 0, limit)
            line["polygon"] = [[round(float(x)), round(float(y))] for x, y in points]
            if flattened:  # 邊在原始影像上是曲線，框包住全部
                sides = np.linspace(0, 1, SIDE_POINTS, endpoint=False)[:, None]
                around = np.concatenate([a + sides * (b - a) for a, b in zip(polygon, np.roll(polygon, -1, axis=0))])
                points = np.clip(segmented.page.original_points(around), 0, limit)
            line["bbox"] = [*(int(v) for v in points.min(0)), *(int(round(v)) for v in points.max(0))]
        return lines

    def read_single(self, image: np.ndarray, options: ReadOptions = ReadOptions()) -> dict:
        """只用 PP-OCRv6：快速，沒有第二意見。只有被東西蓋住的行標記給人。"""
        segmented = self.segment(image, options.dewarp)
        lines = [line for part in segmented.in_order() for line in self._lines_of_one(part, options, image.shape)]
        return attach({"text": "\n".join(line["text"] for line in lines), "lines": lines,
                       "review": sum(line.get("status") == REVIEW for line in lines),
                       "skew_degrees": round(segmented.page.angle, 1), "rotation": segmented.turn,
                       "model_versions": {**self.versions(), **self._also_read_with(segmented.page)},
                       **self._parts(segmented, image.shape)})

    def _lines_of_one(self, segmented: Segmented, options: ReadOptions, shape: tuple[int, ...]) -> list[dict]:
        segmented, reads, _ = self._set_right(segmented, self._read_a(segmented, options.banned), options.banned)
        lines = []
        for i, read in enumerate(reads):
            if read.text.strip():
                line = self._place(segmented, i, {"text": read.text, "confidence": round(read.confidence, 3)})
                self._boxes(line, read, options.char_boxes)
                if covered(line):
                    line.update(status=REVIEW, marked=read.text)
                lines.append(line)
        return self._finish(segmented, lines, shape)

    def first_pass(self, image: np.ndarray, options: ReadOptions = ReadOptions()) -> tuple[dict, list[np.ndarray]]:
        """兩個 CTC 讀取器與裁定。同時回傳仍有爭議行的裁切圖；把它們的第三讀法交給 apply_third_readings()，沒有第三讀取器則
        呼叫 finalise()；之後 chars.attach() 給行加上詞框與字元框。"""
        reader_b = self.reader_b
        clock = [time.perf_counter()]
        segmented = self.segment(image, options.dewarp)
        clock.append(time.perf_counter())
        lines = [line for part in segmented.in_order() for line in self._lines_of_two(part, options, image.shape)]
        clock.append(time.perf_counter())
        crops = [line["crop"] for line in lines if for_decoder(line)]
        for line in lines:
            del line["crop"]
        result = {"lines": lines, "skew_degrees": round(segmented.page.angle, 1), "rotation": segmented.turn,
                  "model_versions": {**self.versions(), **self._also_read_with(segmented.page),
                                     "sikadeer_flash": reader_b.version},
                  "timings": {"segment": round(clock[1] - clock[0], 3), "read": round(clock[2] - clock[1], 3)},
                  **self._parts(segmented, image.shape)}
        return result, crops

    def _lines_of_two(self, segmented: Segmented, options: ReadOptions, shape: tuple[int, ...]) -> list[dict]:
        """兩個 CTC 讀取器與裁定；行仍持有其裁切圖。"""
        reader_b = self.reader_b
        future = self.parallel.submit(self._read_a, segmented, options.banned)
        second = reader_b.read(segmented.crops, segmented.vertical, options.banned)
        segmented, first, kept = self._set_right(segmented, future.result(), options.banned)
        if len(kept) < len(segmented.crops):
            new = slice(len(kept), None)
            second = [second[at] for at in kept] + reader_b.read(segmented.crops[new], segmented.vertical[new], options.banned)
        else:
            second = [second[at] for at in kept]

        lines = []
        for i, (a, b) in enumerate(zip(first, second)):
            if not a.text.strip() and not b.text.strip():
                continue
            verdict = self.arbitrate(a, b)
            readings = {reader.name: {"text": read.text, "confidence": round(read.confidence, 3),
                                      "uncertain": read.uncertain(self.config.arbiter.uncertain_below)}
                        for reader, read in ((self.reader_a, a), (reader_b, b))}
            line = self._place(segmented, i, {
                "text": verdict.text, "marked": verdict.marked, "status": verdict.status,
                "confidence": round(verdict.confidence, 3), "agreement": round(verdict.agreement, 3),
                "differences": [asdict(d) for d in verdict.differences], "readings": readings,
                "crop": segmented.crops[i]})
            self._boxes(line, a, options.char_boxes)
            lines.append(line)
        return self._finish(segmented, lines, shape)

    def read(self, image: np.ndarray, options: ReadOptions = ReadOptions()) -> dict:
        """單一行程中的完整串接流程。"""
        result, crops = self.first_pass(image, options)
        if self.third_reader is None or not crops:
            return attach(finalise(result))
        started = time.perf_counter()
        result = attach(apply_third_readings(result, self.third_reader(crops), options.banned,
                                             self.config.recognizer.traditional_only))
        result["timings"]["third"] = round(time.perf_counter() - started, 3)
        return result
