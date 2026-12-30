"""Takes a page through the stages, and keeps the matrix back to the original image and the time of each stage.

To add a stage: write a class with a `name` and `run(ctx, options)` in stages/, and put it in STAGES. It returns `ctx`
as it came where the page does not need it, and otherwise `ctx.updated(...)` with the matrix of what it moved. Its pixel
loops belong in services/ocr/native.
"""
from __future__ import annotations

import time
from collections.abc import Sequence
from dataclasses import replace
from typing import Protocol

import numpy as np

from config import Preprocess
from pipeline.preprocess.context import PageContext, PreparedPage
from pipeline.preprocess.stages.borders import BorderTrimStage
from pipeline.preprocess.stages.geometry import DeskewStage, _scale, quarter_turn
from pipeline.preprocess.stages.lighting import IlluminationStage


class Stage(Protocol):
    name: str

    def run(self, ctx: PageContext, options: Preprocess) -> PageContext: ...


DESKEW = DeskewStage()
STAGES: tuple[Stage, ...] = (BorderTrimStage(), IlluminationStage(), DESKEW)


def _scaled(ctx: PageContext, factor: float) -> PageContext:
    if factor == 1.0:
        return ctx
    height, width = ctx.image.shape[:2]
    image = _scale(ctx.image, factor)
    return replace(ctx, image=image,
                   matrix=np.diag([image.shape[1] / width, image.shape[0] / height, 1.0]) @ ctx.matrix)


def _through(ctx: PageContext, options: Preprocess, stages: Sequence[Stage]) -> PageContext:
    for stage in stages:
        started = time.perf_counter()
        ctx = stage.run(ctx, options).with_timing(stage.name, (time.perf_counter() - started) * 1000)
    return ctx


def _page(ctx: PageContext, base: PageContext | None) -> PreparedPage:
    return PreparedPage(image=ctx.image, to_original=np.linalg.inv(ctx.matrix), angle=ctx.angle, applied=ctx.applied,
                        timings_ms=ctx.timings_ms, base=base)


def prepare(image: np.ndarray, options: Preprocess, turn: int = 0, enlarge: float = 1.0, angle: float | None = None, *,
            _base: PageContext | None = None, stages: Sequence[Stage] = STAGES) -> PreparedPage:
    """RGB uint8 page -> the page as it is read. `_base` is the `base` of an earlier look at the same page: only its size
    and its angle are done again."""
    if _base is not None:
        grown = max(1.0, min(enlarge, options.max_side / max(_base.image.shape[:2])))
        ctx = _scaled(replace(_base, requested_angle=angle), grown)
        return _page(_through(ctx, options, [DESKEW]), _base)

    matrix = quarter_turn(turn, image.shape[1], image.shape[0])
    if turn:
        image = np.ascontiguousarray(np.rot90(image, turn // 90))
    longest, shortest = max(image.shape[:2]), min(image.shape[:2])
    factor = 1.0
    if longest > options.max_side:
        factor = options.max_side / longest
    elif shortest < options.min_side:
        factor = min(options.min_side / shortest, options.max_side / longest)
    if enlarge > 1.0:
        factor = max(factor, min(factor * enlarge, options.max_side / longest))
    ctx = _scaled(PageContext(image=image, matrix=matrix, requested_angle=angle), factor)

    # a second look starts from here, so nothing may come after the page is turned
    first_look = enlarge <= 1.0 and angle is None and bool(stages) and stages[-1] is DESKEW
    ctx = _through(ctx, options, stages[:-1])
    base = replace(ctx, timings_ms=()) if first_look else None
    return _page(_through(ctx, options, stages[-1:]), base)
