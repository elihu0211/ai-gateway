"""Where the personal data is on a page: boxes for what the text says and for what is not text.

Pure functions over a reading (see aigw_client.Reading) and pixels. Nothing here touches the network.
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
from redaction.layout import in_one_line, next_line, runs_up_or_down, same_row, size_of
from redaction.rulings import Rulings, fence, rulings
from redaction.shapes import Box, Detector, Gray, Mask

NOTHING: Mapping[str, Sequence[str]] = {}

if TYPE_CHECKING:  # the reading is the OCR client's; this package only needs its shape
    from aigw_client import Line, Reading

# `visual` kind -> the layout regions it paints. `image` is every picture the layout model finds, a logo and a
# photo alike. The layout model has no class for a signature.
REGION_KINDS = {"seal": {"seal"}, "image": {"image", "header_image", "footer_image"}}
COLOR_KINDS = ("red_seal",)  # found by colour alone: the patches of red ink that are large enough to be a stamp
VISION_KINDS = ("faces", "barcodes")  # found by Apple Vision, in the process that paints
VISUAL = (*REGION_KINDS, *COLOR_KINDS, *VISION_KINDS)


FILLS = ("black", "background")  # solid black, or made to look like the paper around it
COLOUR = re.compile(r"#[0-9a-fA-F]{6}")  # or one solid colour of the caller's own


def is_fill(value: str) -> bool:
    return value in FILLS or COLOUR.fullmatch(value) is not None


class NoVision(RuntimeError):
    """Faces or barcodes were asked for and Apple Vision could not look."""


@dataclass(frozen=True)
class Options:
    entities: tuple[str, ...] = ENTITIES  # kinds of text to look for; () looks for none
    visual: tuple[str, ...] = ()  # what to paint besides text, see VISUAL
    mask_review: bool = False  # paint every line a hybrid-ocr reading left marked for review
    pad: int = 4  # pixels added around every box
    slack: float = 0.2  # a hit is also widened along its text by this share of the height of its characters
    fill: str = "black"  # how a box is erased: one of FILLS, or #RRGGBB


@dataclass(frozen=True)
class Finding:
    """One box that is painted. It never carries the data itself."""
    kind: str  # an entity (tw_id, phone, ...), a visual kind (seal, image, red_seal, faces, barcodes) or "review"
    box: Box  # as painted
    source: str  # text | layout | color | vision | review


def grow(box: Box, pad: int, width: int, height: int, pad_y: int | None = None) -> Box:
    """The box widened by `pad` pixels on every side, or by `pad` across and `pad_y` up and down; kept in the image."""
    x0, y0, x1, y1 = box
    pad_y = pad if pad_y is None else pad_y
    return max(0, x0 - pad), max(0, y0 - pad_y), min(width, x1 + pad), min(height, y1 + pad_y)


def named_hits(text: str, names: Sequence[str], others: Sequence[Hit]) -> list[Hit]:
    """Every place in `text` where one of `names` stands, except where a rule found a name already. A name in Latin
    letters is not looked for inside a longer word: Ann is not in Annual."""
    norm, origin = normalise(text)
    taken = [(h.start, h.end) for h in others if h.kind == "name"]
    out: list[Hit] = []
    for name in sorted(names, key=len, reverse=True):  # the longest first, so 王小明 is one hit and not 小明 too
        pattern = re.escape(normalise(name)[0])
        for match in re.finditer(rf"(?<![A-Za-z]){pattern}(?![A-Za-z])" if name.isascii() else pattern, norm):
            start, end = origin[match.start()], origin[match.end() - 1] + 1
            if not any(start < b and a < end for a, b in taken):
                taken.append((start, end))
                out.append(Hit("name", start, end))
    return out


COUNT = r"(?:\d+|[〇零一二三四五六七八九十百]+)"
NUMBERED = re.compile(rf"\d|{COUNT}號")  # what tells an address from the name of a place
# how an address that the end of a line cuts goes on, and how it began: 花蓮縣秀林鄉富世村1 / 2號
GOES_ON = re.compile(rf"(?:{COUNT}?(?:之{COUNT})?[段巷弄鄰號樓室])*(?:(?<=[號樓])之{COUNT})?")
BEGAN = re.compile(r"[\u4e00-\u9fff]{2}[縣市][\u4e00-\u9fff]{0,12}$")


def address_hits(lines: Sequence[str], addresses: Sequence[str]) -> dict[int, list[Hit]]:
    """Index of a line -> where one of `addresses` stands on it. An address may run on over the end of a line, and
    then it is a hit on each; the model often copies only the part on one of them, so the other part is looked for
    here. A place without a number is left: many people are there. Spaces are passed over, and 臺 is 台: the model does not always copy them as they are."""

    def plain(text: str) -> tuple[str, list[int]]:
        kept = [(char, at) for char, at in zip(*normalise(text)) if not char.isspace()]
        return "".join(char for char, _ in kept).replace("臺", "台"), [at for _, at in kept]

    whole = ""
    ends = {0}  # where a line begins and the one before it ends
    places: list[tuple[int, int]] = []  # of every character of `whole`: its line, and where it is in it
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
        for i in [*sorted(held), len(text) + 1]:  # the last is past the end, and closes the last run
            if run and text[run[-1] + 1:i].strip() or i > len(text):
                out.setdefault(index, []).append(Hit("address", run[0], run[-1] + 1))
                run = []
            run.append(i)
    return out


RUNNING = 15  # a line at least this many times as wide as it is high is one of running text


def broken_hits(lines: Sequence[Line], entities: Collection[str]) -> dict[int, list[Hit]]:
    """Index of a line -> the part on it of a value that is broken over the end of a line: nx / zstvf46@example.com.
    Names are left out: how many characters one has is not known, and the next line would lose its first. So is a value
    that is whole where its line ends, 11樓之4 above 115年: what stands under it is something else."""
    out: dict[int, list[Hit]] = {}
    at = {id(line): index for index, line in enumerate(lines)}
    kinds = [kind for kind in entities if kind != "name"]
    for index, line in enumerate(lines):
        if not kinds or runs_up_or_down(line) or (after := next_line(line, lines)) is None or is_label(line.text):
            continue
        text = line.text.rstrip()
        lead = len(after.text) - len(after.text.lstrip())
        rest = after.text[lead:]
        # two numbers one under the other, as on a receipt, are not one number: only a line of running text breaks one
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
    """`hits` with those of `more`; two of one kind that overlap are one, over what either covers."""
    out = list(hits)
    for hit in more:
        over = [h for h in out if h.kind == hit.kind and h.start < hit.end and hit.start < h.end]
        out = [h for h in out if h not in over]
        out.append(Hit(hit.kind, min(h.start for h in [hit, *over]), max(h.end for h in [hit, *over])))
    return out


def placed(start: int, end: int, other: str, text: str) -> Span:
    """Where characters `start` to `end` of `other`, another reading of a line, stand in `text`. The whole of `text`
    when most of them have nothing to stand on there: what was read differently cannot be placed closer."""
    opcodes = difflib.SequenceMatcher(None, other, text, autojunk=False).get_opcodes()

    def at(position: int, closing: bool) -> int:
        for tag, i1, i2, j1, j2 in opcodes:
            if i1 <= position < i2:
                return j1 + position - i1 + closing if tag == "equal" else j2 if closing else j1
        return len(text)

    first, last = at(start, False), at(end - 1, True)
    return (first, last) if 5 * (last - first) >= 4 * (end - start) else (0, len(text))


def alternative_hits(line: Line, entities: Collection[str]) -> list[Hit]:
    """What the rules find in the other readings of a line, placed on its text. Where the two readers disagree, the
    one that was not chosen may be the one that has the number right."""
    return [Hit(hit.kind, *placed(hit.start, hit.end, other, line.text))
            for other in line.alternatives for hit in find(other, entities)]


def text_findings(reading: Reading, options: Options, lines: Rulings | None = None,
                  told: Mapping[str, Sequence[str]] = NOTHING) -> list[Finding]:
    """The boxes of the personal data the text of the reading holds.

    A line with no character boxes is painted whole, because a hit somewhere in it cannot be placed closer; a
    line still marked for review is painted whole when `mask_review` is set, because its text may be wrong
    exactly where the data is.

    Character boxes come from the peaks of the recogniser's output, so their ends are a few pixels off: along the
    text a hit is widened by `pad` or by `slack` times the height of its characters, whichever is more; across it
    by `pad`, so that a neighbouring line is not cut. Which way the text runs is read from the character boxes
    themselves, because a page photographed on its side has horizontal lines that run up the image.

    The margin that is added stops at a ruling of a table (`lines`, see redaction.rulings): it is there so that a
    stroke is not cut short, and it would otherwise be painted over the line and over the cell on its other side."""
    width, height, pad = reading.width, reading.height, options.pad

    def held(core: Box, grown: Box) -> Box:
        return grown if lines is None else fence(core, grown, lines)

    def place(line: Line, hit: Hit) -> Finding:
        if line.chars is None:  # a hit somewhere in the line cannot be placed closer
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
    cells = cell_values(reading, options)  # values in cells of their own, away from their labels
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
    """The whole of a line that is a number, though not one the rule for `kind` knows, because a digit of it was
    misread or missed: beside the label of the number it is that number all the same."""
    if kind == "name" or not re.fullmatch(r"[^\u3040-\u9fff]{6,30}", text) or sum(map(str.isdigit, text)) < 4:
        return None
    return Hit(kind, 0, len(text))


def under(heading: Line, lines: Sequence[Line]) -> list[Line]:
    """The lines of the column under a heading, one row after another, down to the next label or to a gap."""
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
    """(line, hit) for each value that a form keeps in a cell of its own: the line is only 姓名： and the name is
    the line to its right on the same row. When that neighbour is another label, as in a row of column headings,
    the value is the line right below the label, if there is one, and for a number all of the column. A line that is
    itself a label is never a value, and a label with nothing beside it or under it takes nothing: the next field is
    not its value."""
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
        if value is not None and is_label(value.text):  # a row of headings: the values are under them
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
            # a heading, also one whose neighbour was misread and is not known for a label: all the numbers under it,
            # because a misread digit hides one from the rules. Names in a column are left to the model
            found += [pair for other in under(label, reading.lines) if other is not value
                      and (pair := value_of(kind, other))]
    return found


def regions_of(reading: Reading, kinds: Iterable[str]) -> list[tuple[str, Box]]:
    """(kind, box) of the layout regions in the reading that belong to the asked kinds."""
    kind_of = {region_type: kind for kind in kinds if kind in REGION_KINDS for region_type in REGION_KINDS[kind]}
    return [(kind_of[r.type], r.bbox) for r in reading.regions if r.type in kind_of]


def from_vision(x: float, y: float, w: float, h: float, width: int, height: int) -> Box:
    """A Vision box (0 to 1, origin at the bottom left) -> pixels from the top left, rounded outwards."""
    return (max(0, math.floor(x * width)), max(0, math.floor((1 - y - h) * height)),
            min(width, math.ceil((x + w) * width)), min(height, math.ceil((1 - y) * height)))


def vision_boxes(image: Image.Image, kinds: Sequence[str]) -> list[tuple[str, Box]]:
    """(kind, box) of the faces and barcodes Apple Vision finds in the pixels, which stay on this machine.

    It fails rather than return less: a page meant to lose its faces must not come out looking as if it had
    none. A barcode's payload is not read."""
    try:  # pyobjc builds its classes at run time and ships no types, so the frameworks are `Any` and stay in here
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
    """A face rectangle stops at the brow and the chin, so a face is painted a fifth wider than Vision drew it."""
    x0, y0, x1, y1 = box
    return max(pad, round(0.2 * max(x1 - x0, y1 - y0))) if kind == "faces" else pad


def visual_findings(image: Image.Image, reading: Reading, options: Options,
                    detect: Detector = vision_boxes) -> list[Finding]:
    """The boxes of what is not text. `detect` looks for faces and barcodes."""
    layout = [(kind, box, "layout") for kind, box in regions_of(reading, options.visual)]
    colour = [("red_seal", box, "color") for box in red_boxes(image)] if "red_seal" in options.visual else []
    asked = [kind for kind in VISION_KINDS if kind in options.visual]
    seen = layout + colour + [(kind, box, "vision") for kind, box in (detect(image, asked) if asked else [])]
    return [Finding(kind, grow(box, margin(kind, box, options.pad), reading.width, reading.height), source)
            for kind, box, source in seen]


SNAP = 10  # the most a box is widened to take in ink that sticks out of it, in pixels
SNAP_INK = 40  # a pixel this much darker or lighter than the paper around the box is ink
SNAP_RULING = 0.9  # a column or row that is ink over this share of the box is a ruled line, not part of a character


def snap(gray: Gray, finding: Finding, lines: Mask | None = None) -> Finding:
    """The box widened at its ends to take in the ink that sticks out of it. The character boxes of a reading end a
    few pixels off, and a sliver of a stroke left outside the box would stay readable on the page. It follows ink
    that touches the box (a gap of one pixel is bridged) up to SNAP pixels, and stops at a ruled line: the line of
    a table next to a value is not part of it. Table lines that are known (`lines`) are not ink to follow: a box whose
    rows have a line across them would otherwise be widened along it."""
    height, width = gray.shape
    x0, y0, x1, y1 = finding.box
    rx0, ry0, rx1, ry1 = max(0, x0 - SNAP), max(0, y0 - SNAP), min(width, x1 + SNAP), min(height, y1 + SNAP)
    paper = float(np.median(gray[ry0:ry1, rx0:rx1]))
    inked = np.abs(gray[ry0:ry1, rx0:rx1] - paper) > SNAP_INK
    if lines is not None:
        inked &= ~lines[ry0:ry1, rx0:rx1]

    def reach(across: Mask, beside: Mask) -> int:
        """How many lines outwards from the box are covered by ink that touches it. `across` holds each line over the
        box and its margin, `beside` over the box alone: a line that is ink all across the margin as well is a ruling."""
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
    if x1 - x0 >= y1 - y0:  # text that runs along the page: widen at the left and the right
        left = reach(inked[:, :cx0][:, ::-1].T, inked[cy0:cy1, :cx0][:, ::-1].T)
        right = reach(inked[:, cx1:].T, inked[cy0:cy1, cx1:].T)
        return Finding(finding.kind, (x0 - left, y0, x1 + right, y1), finding.source)
    top = reach(inked[:cy0][::-1], inked[:cy0, cx0:cx1][::-1])  # text that runs up or down: top and bottom
    bottom = reach(inked[cy1:], inked[cy1:, cx0:cx1])
    return Finding(finding.kind, (x0, y0 - top, x1, y1 + bottom), finding.source)


SAME = 0.5  # two readings found the same thing where their boxes share this much of the smaller one


def together(found: Sequence[Finding], more: Sequence[Finding]) -> list[Finding]:
    """One list of what two readings of a picture found. A finding of each, of one kind and mostly on one another, is
    listed once, with the box round both. Each is paired once, with the one it shares most with, so that a box does
    not grow along a column of values."""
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
    """Every box to paint on this picture, from the text of the reading and from what is not text. `told` holds, by
    kind, the names and addresses found in that text by other means than the rules (redaction.names). `lines` are the
    table lines of the picture, found here if they are not given."""
    reading = replace(reading, lines=in_one_line(reading.lines))
    found = text_findings(reading, options, told=told)
    if found or has_open_label(reading, options.entities):
        lines = rulings(image) if lines is None else lines
        found = text_findings(reading, options, lines, told)
        gray: Gray = np.asarray(image.convert("L"), dtype=np.int16)
        found = [snap(gray, finding, lines.both) for finding in found]
    return found + visual_findings(image, reading, options, detect)
