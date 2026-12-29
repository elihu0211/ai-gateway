"""Which way up the page is: 0, 90, 180 or 270 degrees (PP-LCNet classifier, CPU).

Without this a page scanned sideways or upside down reads as noise, for the line readers and for the full
model alike.

The classifier knows pages whose lines run along their sides. Of one that lies aslant, as in a photograph, it is
often unsure, and sometimes sure that an upright page stands on its head, so such a page is set level for it first.
It is also sure and wrong about some pages that lie straight, a list of like lines among them: before a page is
turned, the line reader has its say on which way the lines read.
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

PAGE_ANGLES = (0, 90, 180, 270)  # counterclockwise turns that bring the page upright
# fewer text boxes than this is not a page: on a lone line or column the classifier is often sure and wrong
PAGE_LINES = 3
# text boxes nearer to one another than this many text heights belong to the same block
BLOCK_GAP = 3.0
# a block of text that covers less of the page than this is a slip on a sheet, not a page of print
SLIP_SHARE = 0.25
# a tilted page is reduced to this many pixels a side before it is set level: the canvas that holds it is up to twice
# as large as the page, and the classifier reads 224 pixels a side of it
LEVELLED_SIDE = 2048
# before a page is turned, this many of its lines are read both ways, the longest for their height first
LINES_READ = 12
# the classifier is overruled where the lines read the opposite way with at least this much confidence on the average
# of their characters, and with this much more than the way it said: what it takes of a tall line to be read as one that
# runs up the page. On synthetic pages the opposite way never read better where the classifier was right, and led by
# 0.33 or more where it was wrong by a half turn
READS, LEAD = 0.75, 0.25


def largest_block(lines: list[np.ndarray]) -> list[np.ndarray]:
    """The most text boxes that lie together. A box's shorter side is its text height, so this holds on a sideways
    page too."""
    corners = np.array([[*line.min(0), *line.max(0)] for line in lines])
    low, high = corners[:, :2], corners[:, 2:]
    reach = BLOCK_GAP * float(np.median((high - low).min(1)))
    near = ((low[:, None] - reach <= high[None]) & (low[None] - reach <= high[:, None])).all(2)
    blocks, left = [], set(range(len(lines)))
    while left:
        block = [left.pop()]
        for index in block:  # grows while it is walked
            found = [other for other in left if near[index, other]]
            left.difference_update(found)
            block.extend(found)
        blocks.append(sorted(block))
    return [lines[index] for index in max(blocks, key=len)]


def level(image: np.ndarray, lines: list[np.ndarray]) -> tuple[np.ndarray, list[np.ndarray]]:
    """The page with its lines along its sides, and those lines on it; both as they are where they run so already.
    Only the tilt is taken out: which of the four ways up the page stands is still open. A page that is turned for this
    may come back smaller, to be judged and not to be read."""
    angle = slant(lines)
    if len(lines) < PAGE_LINES or abs(angle) < SLANTED:
        return image, lines
    scale = min(1.0, LEVELLED_SIDE / max(image.shape[:2]))
    if scale < 1:
        image = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    turned, matrix = rotated(image, angle)
    return turned, [(line * scale @ matrix[:2, :2].T + matrix[:2, 2]).astype(np.float32) for line in lines]


def stretch(line: np.ndarray) -> float:
    """How many times as long as it is high a text box is."""
    one, other = np.linalg.norm(line[1] - line[0]), np.linalg.norm(line[3] - line[0])
    return float(max(one, other) / max(1.0, min(one, other)))


class Orientation:
    def __init__(self, folder: Path, threads: int, detector: Callable[[np.ndarray], list],
                 reader: Callable[[list[np.ndarray]], list[LineRead]], confidence: float = 0.8):
        self.version = version_of(folder / "inference.onnx")
        self.session = cpu_session(folder / "inference.onnx", threads)
        self.detector, self.reader, self.confidence = detector, reader, confidence

    def scores(self, image: np.ndarray) -> np.ndarray:
        """How likely each of PAGE_ANGLES is. The classifier sees a square from the middle of the image."""
        height, width = image.shape[:2]
        scale = 256 / min(height, width)
        small = cv2.resize(image, (max(224, round(width * scale)), max(224, round(height * scale))),
                           interpolation=cv2.INTER_AREA)
        top, left = (small.shape[0] - 224) // 2, (small.shape[1] - 224) // 2
        pixels = (small[top:top + 224, left:left + 224].astype(np.float32) / 255 - MEAN) / STD
        return infer(self.session, {self.session.get_inputs()[0].name: pixels.transpose(2, 0, 1)[None]})[0][0]

    def scores_of(self, image: np.ndarray, lines: list[np.ndarray]) -> np.ndarray:
        """`scores` of the part of the page that holds these text boxes."""
        points = np.concatenate(lines)
        left, top = np.maximum(points.min(0), 0).astype(int)
        right, bottom = np.ceil(points.max(0)).astype(int)
        return self.scores(image[top:bottom + 1, left:right + 1])

    def scores_of_slip(self, image: np.ndarray, lines: list[np.ndarray]) -> np.ndarray | None:
        """`scores_of` the largest block of text where it is a slip on a larger sheet and the classifier is sure of it;
        None otherwise. A page number or a seal far from the slip is not part of the block."""
        if len(lines) < PAGE_LINES:
            return None
        block = largest_block(lines)
        width, height = np.ptp(np.concatenate(block), axis=0)
        if len(block) < PAGE_LINES or width * height >= SLIP_SHARE * image.shape[0] * image.shape[1]:
            return None
        scores = self.scores_of(image, block)
        return scores if scores.max() >= self.confidence else None

    def reads_the_other_way(self, image: np.ndarray, lines: list[np.ndarray], turn: int) -> bool:
        """Whether the lines of the page read clearly better the opposite way from `turn` degrees."""
        crops = [crop_line(image, line) for line in sorted(lines, key=stretch, reverse=True)[:LINES_READ]]
        sure = []
        for quarters in (turn // 90, turn // 90 + 2):
            turned = [np.rot90(crop, quarters) for crop in crops]
            # as for any reading of a column, a tall line is read on its side
            reads = self.reader([np.ascontiguousarray(np.rot90(crop) if is_vertical(crop) else crop) for crop in turned])
            sure.append(float(np.mean([np.mean(read.confidences) if read.confidences else 0.0 for read in reads])))
        return sure[1] >= READS and sure[1] - sure[0] >= LEAD

    def page_turn(self, image: np.ndarray) -> int:
        """Degrees to turn an RGB page counterclockwise so that it stands upright; 0 when unsure.

        A tilted page is judged by its text as it looks set level (`level`); the turn is for the page as given. Where the
        lines read clearly better the opposite way, that is the turn.

        The classifier sees the middle of what it is given. On a large sheet with a small slip on it that is mostly
        empty paper, and it can be unsure or, worse, sure and wrong: what it says about the slip itself counts first.
        Otherwise it is asked about the whole page, and when it cannot tell, about the part of the page that has
        text."""
        found = self.detector(image)
        page, lines = level(image, found)
        scores = self.scores_of_slip(page, lines)
        if scores is None and page is not image:
            # the canvas of a page set level has its corners drawn out from its edges, and the classifier is sure of
            # wrong things about it: only the text is asked about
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
