"""個資在頁面上的位置：依文字內容與非文字內容產生框。

對讀取結果（見 aigw_client.Reading）與像素的純函式。這裡不碰網路。
"""
from __future__ import annotations

import difflib
import importlib
import math
import re
import statistics
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

import numpy as np
from PIL import Image

from redaction.color import red_boxes
from redaction.cells import has_open_label, open_cells
from redaction.detect import ENTITIES, Hit, find, is_label, label_kinds, normalise, value_span, Span
from redaction.layout import in_one_line, next_line, runs_up_or_down, same_row, size_of, without_unplaced
from redaction.rulings import Rulings, fence, rulings
from redaction.shapes import Box, Detector, Gray, Mask

NOTHING: Mapping[str, Sequence[str]] = {}

if TYPE_CHECKING:  # 讀取結果是 OCR 用戶端的；本套件只需要它的形狀
    from aigw_client import Line, Reading

# `visual` 種類 -> 它塗掉的版面區域。`image` 是版面模型找到的每張圖片，標誌與照片皆是。版面模型沒有
# 簽名這個類別。
REGION_KINDS = {"seal": {"seal"}, "image": {"image", "header_image", "footer_image"}}
COLOR_KINDS = ("red_seal",)  # 只靠顏色找：大到足以是印章的紅墨區塊
VISION_KINDS = ("faces", "barcodes")  # 由 Apple Vision 找到，在執行塗抹的程序中
VISUAL = (*REGION_KINDS, *COLOR_KINDS, *VISION_KINDS)


FILLS = ("black", "background")  # 純黑，或做成像周圍的紙
COLOUR = re.compile(r"#[0-9a-fA-F]{6}")  # 或呼叫端指定的單一顏色


def is_fill(value: str) -> bool:
    return value in FILLS or COLOUR.fullmatch(value) is not None


def refused(entities: Sequence[str], visual: Sequence[str], ocr_model: str, mask_review: bool, pad: int, fill: str,
            dpi: int | None) -> str | None:
    """這組要求做不到的原因，或 None。同步端點與文件工作共用，兩邊收的東西才一樣。"""
    for name, given, known in (("entities", entities, ENTITIES), ("visual", visual, VISUAL)):
        unknown = [kind for kind in given if kind not in known]
        if unknown:
            return f"unknown {name} {', '.join(unknown)}; available: {', '.join(known)}"
    if not entities and not visual:
        return "nothing to look for: give entities, visual, or both"
    if any(kind in REGION_KINDS for kind in visual) and ocr_model == "apple-vision":
        return "seal and image regions come from the layout model: use pp-ocr or hybrid-ocr"
    if mask_review and ocr_model != "hybrid-ocr":
        return "mask_review marks the lines hybrid-ocr could not settle: use ocr_model hybrid-ocr"
    if not 0 <= pad <= 64:
        return "pad is 0 to 64 pixels"
    if not is_fill(fill):
        return f"unknown fill {fill!r}; available: {', '.join(FILLS)}, or #RRGGBB"
    if dpi is not None and not 72 <= dpi <= 300:
        return "dpi is 72 to 300"
    return None


class NoVision(RuntimeError):
    """要求了人臉或條碼，而 Apple Vision 無法查看。"""


@dataclass(frozen=True)
class Options:
    entities: tuple[str, ...] = ENTITIES  # 要找的文字種類；() 表示一種都不找
    visual: tuple[str, ...] = ()  # 文字之外還要塗什麼，見 VISUAL
    mask_review: bool = False  # 把 hybrid-ocr 讀取中仍標記待覆核的每一行塗掉
    pad: int = 4  # 每個框四周加的像素
    slack: float = 0.2  # 命中處沿文字方向另外加寬字元高度的這個比例
    fill: str = "black"  # 框怎麼抹：FILLS 之一，或 #RRGGBB


@dataclass(frozen=True)
class Finding:
    """一個被塗的框。它絕不帶資料本身。"""
    kind: str  # 實體（tw_id、phone ...）、視覺種類（seal、image、red_seal、faces、barcodes）或 "review"
    box: Box  # 塗上的結果
    source: str  # text | layout | color | vision | review


def grow(box: Box, pad: int, width: int, height: int, pad_y: int | None = None) -> Box:
    """框四邊各加寬 `pad` 像素，或左右加 `pad`、上下加 `pad_y`；限制在影像內。"""
    x0, y0, x1, y1 = box
    pad_y = pad if pad_y is None else pad_y
    return max(0, x0 - pad), max(0, y0 - pad_y), min(width, x1 + pad), min(height, y1 + pad_y)


def named_hits(text: str, names: Sequence[str], others: Sequence[Hit]) -> list[Hit]:
    """`text` 中 `names` 任一姓名出現的每個位置，規則已找到姓名的地方除外。拉丁字母姓名不在較長的單字內尋找：
    Ann 不在 Annual 裡。"""
    norm, origin = normalise(text)
    taken = [(h.start, h.end) for h in others if h.kind == "name"]
    out: list[Hit] = []
    for name in sorted(names, key=len, reverse=True):  # 最長的優先，讓 王小明 算一次命中，而不會另外命中 小明
        pattern = re.escape(normalise(name)[0])
        for match in re.finditer(rf"(?<![A-Za-z]){pattern}(?![A-Za-z])" if name.isascii() else pattern, norm):
            start, end = origin[match.start()], origin[match.end() - 1] + 1
            if not any(start < b and a < end for a, b in taken):
                taken.append((start, end))
                out.append(Hit("name", start, end))
    return out


COUNT = r"(?:\d+|[〇零一二三四五六七八九十百]+)"
NUMBERED = re.compile(rf"\d|{COUNT}號")  # 區分地址與地名的依據
# 被行尾切斷的地址如何接續、如何開頭：花蓮縣秀林鄉富世村1 / 2號
GOES_ON = re.compile(rf"(?:{COUNT}?(?:之{COUNT})?[段巷弄鄰號樓室])*(?:(?<=[號樓])之{COUNT})?")
BEGAN = re.compile(r"[\u4e00-\u9fff]{2}[縣市][\u4e00-\u9fff]{0,12}$")


def address_hits(lines: Sequence[str], addresses: Sequence[str]) -> dict[int, list[Hit]]:
    """行索引 -> `addresses` 之一在該行的位置。地址可能跨行尾，此時每一行都命中；模型常只抄下其中一行的部分，
    所以另一部分在這裡尋找。不含號碼的地點保留：很多人住在那裡。空白略過，臺 視同 台：模型抄寫時不一定照原樣。"""

    def plain(text: str) -> tuple[str, list[int]]:
        kept = [(char, at) for char, at in zip(*normalise(text)) if not char.isspace()]
        return "".join(char for char, _ in kept).replace("臺", "台"), [at for _, at in kept]

    whole = ""
    ends = {0}  # 一行的開頭與前一行的結尾
    places: list[tuple[int, int]] = []  # `whole` 的每個字元：它所在的行，以及在該行的位置
    for index, line in enumerate(lines):
        text, at = plain(line)
        whole += text
        places += [(index, i) for i in at]
        ends.add(len(whole))
    marked: dict[int, set[int]] = {}
    for address in addresses:
        for match in re.finditer(re.escape(plain(address)[0]) or r"(?!)", whole):
            start, end = match.span()
            if start in ends and (began := BEGAN.search(whole, max((e for e in ends if e < start), default=0), start)):
                start = began.start()
            if end in ends and (more := GOES_ON.match(whole, end)):
                end = more.end()
            if not NUMBERED.search(whole, start, end):
                continue
            for index, i in places[start:end]:
                marked.setdefault(index, set()).add(i)
    out: dict[int, list[Hit]] = {}
    for index, held in marked.items():
        text, run = lines[index], list[int]()
        for i in [*sorted(held), len(text) + 1]:  # 最後一個超過結尾，用來結束最後一段
            if run and text[run[-1] + 1:i].strip() or i > len(text):
                out.setdefault(index, []).append(Hit("address", run[0], run[-1] + 1))
                run = []
            run.append(i)
    return out


RUNNING = 15  # 寬度至少為高度這麼多倍的行是連續文字行


def broken_hits(lines: Sequence[Line], entities: Collection[str]) -> dict[int, list[Hit]]:
    """行索引 -> 被行尾切斷的值在該行的部分：nx / zstvf46@example.com。姓名除外：不知道有幾個字，下一行會因此
    失去開頭。在行尾已完整的值也除外，例如 11樓之4 在 115年 上方：下面的是別的東西。"""
    out: dict[int, list[Hit]] = {}
    at = {id(line): index for index, line in enumerate(lines)}
    kinds = [kind for kind in entities if kind != "name"]
    for index, line in enumerate(lines):
        if not kinds or runs_up_or_down(line) or (after := next_line(line, lines)) is None or is_label(line.text):
            continue
        text = line.text.rstrip()
        lead = len(after.text) - len(after.text.lstrip())
        rest = after.text[lead:]
        # 上下兩個數字（如收據上）不是同一個數字：只有連續文字行才會把數字斷開
        digits = text[-1:].isdigit() and rest[:1].isdigit()
        running = line.bbox[2] - line.bbox[0] >= RUNNING * (line.bbox[3] - line.bbox[1])
        for hit in find(text + rest, kinds):
            if not hit.start < len(text) < hit.end:
                continue
            if digits and hit.kind != "address" and not running:
                continue
            if any(own.kind == hit.kind and own.end == len(text) for own in find(text, kinds)) and not (
                    hit.kind == "email" and rest[0] in ".-"):
                continue
            out.setdefault(index, []).append(Hit(hit.kind, hit.start, len(text)))
            out.setdefault(at[id(after)], []).append(Hit(hit.kind, lead, lead + hit.end - len(text)))
    return out


def joined(hits: Sequence[Hit], more: Sequence[Hit]) -> list[Hit]:
    """`hits` 加上 `more` 的命中；兩個同種類且重疊的合為一個，涵蓋兩者所及。"""
    out = list(hits)
    for hit in more:
        over = [h for h in out if h.kind == hit.kind and h.start < hit.end and hit.start < h.end]
        out = [h for h in out if h not in over]
        out.append(Hit(hit.kind, min(h.start for h in [hit, *over]), max(h.end for h in [hit, *over])))
    return out


def placed(start: int, end: int, other: str, text: str) -> Span:
    """另一次讀取的同一行 `other` 中，第 `start` 到 `end` 字元在 `text` 中的位置。當其中多數字元在那裡沒有對應
    時，回傳整個 `text`：讀得不同的部分無法定位得更精確。"""
    opcodes = difflib.SequenceMatcher(None, other, text, autojunk=False).get_opcodes()

    def at(position: int, closing: bool) -> int:
        for tag, i1, i2, j1, j2 in opcodes:
            if i1 <= position < i2:
                return j1 + position - i1 + closing if tag == "equal" else j2 if closing else j1
        return len(text)

    first, last = at(start, False), at(end - 1, True)
    return (first, last) if 5 * (last - first) >= 4 * (end - start) else (0, len(text))


def alternative_hits(line: Line, entities: Collection[str]) -> list[Hit]:
    """規則在一行的其他讀取版本中找到的內容，對位到該行文字上。兩個讀取器意見不同時，未被選中的那個可能才把
    編號讀對。"""
    return [Hit(hit.kind, *placed(hit.start, hit.end, other, line.text))
            for other in line.alternatives for hit in find(other, entities)]


def text_findings(reading: Reading, options: Options, lines: Rulings | None = None,
                  told: Mapping[str, Sequence[str]] = NOTHING) -> list[Finding]:
    """讀取文字中個資的框。

    沒有字元框的行整行塗掉，因為行內某處的命中無法定位得更精確；設定 `mask_review` 時，仍標記待覆核的行整行
    塗掉，因為它的文字可能恰好錯在資料所在處。

    字元框來自辨識器輸出的峰值，所以兩端會差幾個像素：沿文字方向，命中處加寬 `pad` 或字元高度的 `slack` 倍，
    取較大者；垂直方向加 `pad`，避免切到相鄰行。文字走向從字元框本身讀出，因為側著拍的頁面上，橫行在影像中是
    直向的。

    加上的邊距停在表格的格線（`lines`，見 redaction.rulings）：邊距是為了不讓筆畫被切短，否則會塗過格線、塗到
    另一側的儲存格。"""
    width, height, pad = reading.width, reading.height, options.pad

    def held(core: Box, grown: Box) -> Box:
        return grown if lines is None else fence(core, grown, lines)

    def place(line: Line, hit: Hit) -> Finding:
        if line.chars is None:  # 行內某處的命中無法定位得更精確
            return Finding(hit.kind, held(line.bbox, grow(line.bbox, pad, width, height)), "text")
        run = line.chars[hit.start:hit.end]
        xs = [p[0] for c in run for p in c.polygon]
        ys = [p[1] for c in run for p in c.polygon]
        reach = max(pad, round(options.slack * statistics.median(size_of(c.polygon) for c in run)))
        box = (min(xs), min(ys), max(xs), max(ys))
        grown = grow(box, pad, width, height, reach) if runs_up_or_down(line) else grow(box, reach, width, height, pad)
        return Finding(hit.kind, held(box, grown), "text")

    out: list[Finding] = []
    seen: set[tuple[int, str, int, int]] = set()
    cells = cell_values(reading, options)  # 值在各自的格子裡，離開它們的標籤
    names = told.get("name", ())
    asked = told.get("address", ()) if "address" in options.entities else ()
    addresses = address_hits([line.text for line in reading.lines], asked)
    broken = broken_hits(reading.lines, options.entities)
    for index, line in enumerate(reading.lines):
        hits = find(line.text, options.entities) if options.entities else []
        hits = joined(hits, [*addresses.get(index, ()), *broken.get(index, ())])
        if options.entities and line.text:
            hits = joined(hits, alternative_hits(line, options.entities))
        if names and "name" in options.entities:
            hits += named_hits(line.text, names, [*hits, *(hit for other, hit in cells if other is line)])
        if options.mask_review and line.status == "review":
            box = held(line.bbox, grow(line.bbox, pad, width, height))
            out += [Finding(hit.kind, box, "text") for hit in hits] or [Finding("review", box, "review")]
            continue
        for hit in hits:
            seen.add((id(line), hit.kind, hit.start, hit.end))
            out.append(place(line, hit))
    for line, hit in cells:
        if (id(line), hit.kind, hit.start, hit.end) not in seen:
            out.append(place(line, hit))
    if lines is not None:
        out += [Finding(kind, box, "text") for kind, box in open_cells(reading, options.entities, lines)]
    return out


def misread(kind: str, text: str) -> Hit | None:
    """整行是一個編號，雖然不是 `kind` 的規則認得的（因為某個數字讀錯或漏讀）：它在該編號的標籤旁，仍然是那個
    編號。"""
    if kind == "name" or not re.fullmatch(r"[^\u3040-\u9fff]{6,30}", text) or sum(map(str.isdigit, text)) < 4:
        return None
    return Hit(kind, 0, len(text))


def under(heading: Line, lines: Sequence[Line]) -> list[Line]:
    """標題下方欄中的各行，一列接一列，到下一個標籤或出現空隙為止。"""
    column: list[Line] = []
    last = heading
    while True:
        x0, _, x1, y1 = last.bbox
        tall = heading.bbox[3] - heading.bbox[1]
        below = [other for other in lines if not runs_up_or_down(other) and other is not last
                 and -0.3 * tall <= other.bbox[1] - y1 <= 2.5 * tall and other.bbox[1] > last.bbox[1]
                 and min(x1, other.bbox[2]) - max(x0, other.bbox[0]) >= 0.5 * min(x1 - x0, other.bbox[2] - other.bbox[0])]
        following = min(below, key=lambda other: other.bbox[1], default=None)
        if following is None or is_label(following.text):
            return column
        column.append(following)
        last = following


def cell_values(reading: Reading, options: Options) -> list[tuple[Line, Hit]]:
    """表單把值放在獨立格子時，每個值的（行, 命中）：該行只有 姓名：，姓名是同一列右側那一行。若該鄰居是另一個
    標籤（例如一列欄標題），值就是標籤正下方的那一行（有的話），編號則取整欄。本身是標籤的行絕不是值；旁邊與
    下方都沒有東西的標籤什麼都不取：下一個欄位不是它的值。"""
    if not options.entities:
        return []

    def value_of(kind: str, line: Line) -> tuple[Line, Hit] | None:
        span = value_span(kind, line.text)
        hit = Hit(kind, *span) if span else misread(kind, line.text)
        return (line, hit) if hit else None

    found: list[tuple[Line, Hit]] = []
    for label in reading.lines:
        kinds = label_kinds(label.text, options.entities)
        if not kinds or runs_up_or_down(label):
            continue
        x0, _, x1, y1 = label.bbox
        tall = y1 - label.bbox[1]
        beside = [other for other in reading.lines if other is not label and not runs_up_or_down(other)
                  and same_row(label, other) and other.bbox[0] >= x1 - tall]
        value = min(beside, key=lambda other: other.bbox[0], default=None)
        if value is not None and is_label(value.text):  # 一列標題：值在它們下方
            below = [other for other in reading.lines if other is not label and not runs_up_or_down(other)
                     and 0 <= other.bbox[1] - y1 <= 2.5 * tall
                     and min(x1, other.bbox[2]) - max(x0, other.bbox[0]) >= 0.3 * (x1 - x0)]
            value = min(below, key=lambda other: other.bbox[1], default=None)
        for kind in kinds:
            pair = value_of(kind, value) if value is not None and not is_label(value.text) else None
            if pair:
                found.append(pair)
            if kind == "name" or (pair and value in beside):
                continue
            # 一個標題，也包括鄰居被讀錯、認不出是標籤的情況：取其下所有數字，
            # 因為讀錯一個數字就會讓規則找不到。欄中的姓名留給模型
            found += [pair for other in under(label, reading.lines) if other is not value
                      and (pair := value_of(kind, other))]
    return found


def regions_of(reading: Reading, kinds: Iterable[str]) -> list[tuple[str, Box]]:
    """讀取結果中屬於所要求種類之版面區域的（種類, 框）。"""
    kind_of = {region_type: kind for kind in kinds if kind in REGION_KINDS for region_type in REGION_KINDS[kind]}
    return [(kind_of[r.type], r.bbox) for r in reading.regions if r.type in kind_of]


def from_vision(x: float, y: float, w: float, h: float, width: int, height: int) -> Box:
    """Vision 的框（0 到 1，原點在左下）-> 以左上為原點的像素，向外取整。"""
    return (max(0, math.floor(x * width)), max(0, math.floor((1 - y - h) * height)),
            min(width, math.ceil((x + w) * width)), min(height, math.ceil((1 - y) * height)))


def vision_boxes(image: Image.Image, kinds: Sequence[str]) -> list[tuple[str, Box]]:
    """Apple Vision 在像素中找到的人臉與條碼的（種類, 框），像素不離開本機。

    寧可失敗也不少回傳：原本要去掉人臉的頁面，不能在看起來像沒有人臉的情況下輸出。條碼內容不讀取。"""
    try:  # pyobjc 在執行期建立類別、不附型別，所以這些框架是 `Any`，只留在這裡
        objc, Quartz, Vision, Foundation = (importlib.import_module(name)
                                            for name in ("objc", "Quartz", "Vision", "Foundation"))
    except ImportError as error:
        raise NoVision(f"faces and barcodes need Apple Vision (macOS with pyobjc): {error}") from error
    width, height = image.size
    makers = {"faces": Vision.VNDetectFaceRectanglesRequest, "barcodes": Vision.VNDetectBarcodesRequest}
    requests = {kind: makers[kind].alloc().init() for kind in kinds}
    with objc.autorelease_pool():
        pixels = image.convert("RGB").tobytes()
        data = Foundation.NSData.dataWithBytes_length_(pixels, len(pixels))
        picture = Quartz.CGImageCreate(
            width, height, 8, 24, width * 3, Quartz.CGColorSpaceCreateWithName(Quartz.kCGColorSpaceSRGB),
            Quartz.kCGImageAlphaNone, Quartz.CGDataProviderCreateWithCFData(data), None, False,
            Quartz.kCGRenderingIntentDefault)
        handler = Vision.VNImageRequestHandler.alloc().initWithCGImage_options_(picture, None)
        ok, error = handler.performRequests_error_(list(requests.values()), None)
        if not ok:
            raise NoVision(f"Apple Vision failed: {error}")
        found: list[tuple[str, Box]] = []
        for kind, request in requests.items():
            observations: list[Any] = list(request.results() or [])
            for observation in observations:
                box: Any = observation.boundingBox()
                found.append((kind, from_vision(float(box.origin.x), float(box.origin.y), float(box.size.width),
                                                float(box.size.height), width, height)))
    return found


def margin(kind: str, box: Box, pad: int) -> int:
    """人臉矩形只到眉毛與下巴，所以塗的範圍比 Vision 畫的寬五分之一。"""
    x0, y0, x1, y1 = box
    return max(pad, round(0.2 * max(x1 - x0, y1 - y0))) if kind == "faces" else pad


def visual_findings(image: Image.Image, reading: Reading, options: Options,
                    detect: Detector = vision_boxes) -> list[Finding]:
    """非文字內容的框。`detect` 找人臉與條碼。"""
    layout = [(kind, box, "layout") for kind, box in regions_of(reading, options.visual)]
    colour = [("red_seal", box, "color") for box in red_boxes(image)] if "red_seal" in options.visual else []
    asked = [kind for kind in VISION_KINDS if kind in options.visual]
    seen = layout + colour + [(kind, box, "vision") for kind, box in (detect(image, asked) if asked else [])]
    return [Finding(kind, grow(box, margin(kind, box, options.pad), reading.width, reading.height), source)
            for kind, box, source in seen]


SNAP = 10  # 框為納入突出墨跡最多加寬多少像素
SNAP_INK = 40  # 比框周圍的紙暗或亮這麼多的像素是墨
SNAP_RULING = 0.9  # 墨占框這個比例以上的行或列是格線，不是字的一部分


def snap(gray: Gray, finding: Finding, lines: Mask | None = None) -> Finding:
    """框在兩端加寬以納入突出的墨跡。讀取的字元框兩端會差幾個像素，留在框外的一小段筆畫在頁面上仍可讀。它沿著
    接觸框的墨跡（一像素的間隙視為相連）最多延伸 SNAP 像素，碰到格線就停：值旁邊的表格線不屬於它。已知的表格
    線（`lines`）不是要追的墨跡：否則列上有線橫過的框會沿著線加寬。"""
    height, width = gray.shape
    x0, y0, x1, y1 = finding.box
    rx0, ry0, rx1, ry1 = max(0, x0 - SNAP), max(0, y0 - SNAP), min(width, x1 + SNAP), min(height, y1 + SNAP)
    paper = float(np.median(gray[ry0:ry1, rx0:rx1]))
    inked = np.abs(gray[ry0:ry1, rx0:rx1] - paper) > SNAP_INK
    if lines is not None:
        inked &= ~lines[ry0:ry1, rx0:rx1]

    def reach(across: Mask, beside: Mask) -> int:
        """從框向外有幾條線被接觸框的墨跡覆蓋。`across` 是框加邊距範圍上的每條線，`beside` 只看框的範圍：
        連邊距都滿是墨的線是格線。"""
        taken = gap = 0
        for i, (whole, part) in enumerate(zip(across[:SNAP], beside[:SNAP])):
            if len(whole) and float(whole.mean()) >= SNAP_RULING:
                break
            if len(part) and part.any():
                taken, gap = i + 1, 0
            else:
                gap += 1
                if gap >= 2:
                    break
        return taken

    cx0, cy0, cx1, cy1 = x0 - rx0, y0 - ry0, x1 - rx0, y1 - ry0
    if x1 - x0 >= y1 - y0:  # 沿頁面橫向走的文字：左右加寬
        left = reach(inked[:, :cx0][:, ::-1].T, inked[cy0:cy1, :cx0][:, ::-1].T)
        right = reach(inked[:, cx1:].T, inked[cy0:cy1, cx1:].T)
        return Finding(finding.kind, (x0 - left, y0, x1 + right, y1), finding.source)
    top = reach(inked[:cy0][::-1], inked[:cy0, cx0:cx1][::-1])  # 上下走向的文字：上與下
    bottom = reach(inked[cy1:], inked[cy1:, cx0:cx1])
    return Finding(finding.kind, (x0, y0 - top, x1, y1 + bottom), finding.source)


SAME = 0.5  # 兩次讀取的框重疊達較小者的這個比例時，視為找到同一個東西


def together(found: Sequence[Finding], more: Sequence[Finding]) -> list[Finding]:
    """一張圖兩次讀取找到的內容合成一個清單。兩邊各一筆、同種類且大部分重疊者只列一次，框取兩者外接框。每筆只
    配對一次，配給重疊最多的那個，避免框沿著一欄值越長越大。"""
    pairs: list[tuple[int, int, int]] = []
    for at, one in enumerate(found):
        a0, b0, a1, b1 = one.box
        for n, other in enumerate(more):
            x0, y0, x1, y1 = other.box
            shared = max(0, min(x1, a1) - max(x0, a0)) * max(0, min(y1, b1) - max(y0, b0))
            smaller = min((x1 - x0) * (y1 - y0), (a1 - a0) * (b1 - b0))
            if (one.kind, one.source) == (other.kind, other.source) and shared > SAME * smaller:
                pairs.append((shared, at, n))
    out, paired, left = list(found), set[int](), dict(enumerate(more))
    for _, at, n in sorted(pairs, reverse=True):
        if at not in paired and n in left:
            (a0, b0, a1, b1), (x0, y0, x1, y1) = found[at].box, left.pop(n).box
            out[at] = Finding(found[at].kind, (min(x0, a0), min(y0, b0), max(x1, a1), max(y1, b1)), found[at].source)
            paired.add(at)
    return out + list(left.values())


def plan(image: Image.Image, reading: Reading, options: Options = Options(), detect: Detector = vision_boxes,
         lines: Rulings | None = None, told: Mapping[str, Sequence[str]] = NOTHING) -> list[Finding]:
    """本圖上要塗的所有框，來自讀取文字與非文字內容。`told` 依種類存放以規則以外方式（redaction.names）在該
    文字中找到的姓名與地址。`lines` 是圖片的表格線，未給時在此尋找。"""
    reading = replace(reading, lines=in_one_line(without_unplaced(reading.lines)))
    found = text_findings(reading, options, told=told)
    if found or has_open_label(reading, options.entities):
        lines = rulings(image) if lines is None else lines
        found = text_findings(reading, options, lines, told)
        gray: Gray = np.asarray(image.convert("L"), dtype=np.int16)
        found = [snap(gray, finding, lines.both) for finding in found]
    return found + visual_findings(image, reading, options, detect)
