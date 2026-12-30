"""Paint the boxes out of an image."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from functools import reduce
from typing import TYPE_CHECKING

import numpy as np
from PIL import Image, ImageDraw, ImageOps

from redaction.inpaint import erase
from redaction.plan import FILLS, NOTHING, Finding, Options, is_fill, plan, together, vision_boxes
from redaction.rulings import protected, rulings
from redaction.shapes import Box, Detector, Mask

if TYPE_CHECKING:
    from aigw_client import Reading

    Other = tuple[Reading, Mapping[str, Sequence[str]]]  # another reading of the picture, and what was `told` of it


class SizeMismatch(ValueError):
    """The reading is of a picture of another size than this one."""


def upright(image: Image.Image) -> Image.Image:
    """The OCR service applies EXIF orientation before it reads, so its boxes are in this orientation."""
    return ImageOps.exif_transpose(image)


def paint(image: Image.Image, boxes: list[Box], fill: str = "black", keep: Mask | None = None,
          lines: Mask | None = None) -> Image.Image:
    """A new image with the boxes in solid black or the `#RRGGBB` colour of `fill`, or made to look like the paper
    around them when `fill` is "background". Built from pixels alone: no EXIF, no text chunks, no alpha channel that could hide what is
    underneath. The pixels `keep` marks, which are the table lines that cross a box, are left as they were; `lines`
    are all the table lines of the page, which the background fill leaves alone around the boxes too."""
    if not is_fill(fill):
        raise ValueError(f"fill is one of {', '.join(FILLS)}, or #RRGGBB")
    if fill == "background":
        return erase(image, boxes, keep, lines)
    clean = Image.new("RGB", image.size, "white")
    clean.paste(image.convert("RGB"))
    draw = ImageDraw.Draw(clean)
    for box in boxes:
        draw.rectangle(box, fill=fill)
    if keep is not None:
        out = np.asarray(clean).copy()
        out[keep] = np.asarray(image.convert("RGB"))[keep]
        return Image.fromarray(out)
    return clean


def _checked(image: Image.Image, reading: Reading) -> Image.Image:
    """The picture the boxes belong to. A reading of a picture of another size is refused: its boxes would paint
    the wrong place and leave the data showing."""
    image = upright(image)
    if image.size != (reading.width, reading.height):
        raise SizeMismatch(f"the reading is of a {reading.width}x{reading.height} image, this one is "
                           f"{image.width}x{image.height}")
    return image


def analyze(image: Image.Image, reading: Reading, options: Options = Options(),
            detect: Detector = vision_boxes, told: Mapping[str, Sequence[str]] = NOTHING,
            also: Sequence[Other] = ()) -> list[Finding]:
    """(image, reading of the same image) -> what would be painted, without painting it. `also` are other readings
    of that image: each is planned as it would be alone, and what two of them found is listed once."""
    for other, _ in also:
        _checked(image, other)
    image = _checked(image, reading)
    return reduce(together, [plan(image, each, options, detect, told=known)
                             for each, known in ((reading, told), *also)])


def redact(image: Image.Image, reading: Reading, options: Options = Options(),
           detect: Detector = vision_boxes, told: Mapping[str, Sequence[str]] = NOTHING,
           also: Sequence[Other] = ()) -> tuple[Image.Image, list[Finding]]:
    """(image, reading of the same image) -> (the image with the data painted over, what was found). `also` as for
    analyze()."""
    for other, _ in also:
        _checked(image, other)
    image = _checked(image, reading)
    lines = rulings(image)
    found = [plan(image, each, options, detect, lines, known) for each, known in ((reading, told), *also)]
    painted = image
    for findings in found:  # each reading as it would be alone, on the one picture: none undoes what another painted
        # a table line that crosses a box of text is the table's, and stays; it is never kept inside a seal, a
        # picture, a face or a barcode, whose strokes it could be made of
        keep = protected(lines, [finding.box for finding in findings if finding.source in ("text", "review")])
        painted = paint(painted, [finding.box for finding in findings], options.fill, keep, lines.both)
    return painted, reduce(together, found)
