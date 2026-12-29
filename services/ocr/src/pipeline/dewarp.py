"""A photographed page that bends or lies at an angle is made flat before it is read.

Apple Vision says where the document in a picture is, and only one that looks photographed is touched: all of it inside
the picture, with a border, and its outline not a rectangle square to the picture. A scan, a screenshot, a page pasted on
a background or cut off at the edges of the picture is read as it is. UVDoc then says, for a grid of places
of the flat page, where each lies in the picture. The page is remapped from that grid, and what is read on it is led
back through the same grid.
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

# what the gate asks of the document Apple Vision found
SURE = 0.9  # its confidence
EDGE = 0.01  # no corner closer to a side of the picture than this part of the width or height
FILLS = 0.8  # it covers less of the picture than this
# and one of these: a sheet shown square on, as on a screen, has neither
SKEWED = 1.5  # degrees by which one of its corners is off a right angle
UNEVEN = 1.03  # times one side is as long as the side across from it

NET = (488, 712)  # width, height UVDoc works at
GRID = "p2o.pd_op.add.41.0"  # in the published graph: (1, 2, 45, 31), x and y in -1..1 of the picture
STRIP = 512  # rows remapped at once, so that the maps of a large page are never all held
LONGEST = 32766  # cv2.remap counts in 16 bits


def document_quad(image: np.ndarray) -> tuple[float, np.ndarray] | None:
    """Apple Vision on an RGB picture: (confidence, the four corners of the document in pixels), None without one."""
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
        # Vision counts from the bottom left, in parts of the picture
        quad = np.array([(corner.x * width, (1 - corner.y) * height) for corner in corners])
        return float(document.confidence()), quad


def looks_photographed(confidence: float, quad: np.ndarray, width: int, height: int) -> bool:
    """Whether the document found is surely one, has its four corners inside the picture, leaves a border of it, and is
    seen at an angle or bent: a corner that is no right angle, or sides across from each other that differ."""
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
    """values (channels, height, width) taken at every crossing of the rows and columns, which may lie between its own:
    bilinear, as an align_corners resize takes them."""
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
    """Leads points of a flattened page back to the picture it was made from. Both have the same size, and `back` then
    undoes the quarter turn the picture was given before it was flattened."""

    grid: np.ndarray  # (2, rows, columns): x and y in -1..1 of the places the flat page's grid lies at
    width: int
    height: int
    back: np.ndarray = field(default_factory=lambda: np.eye(3))

    def pixels(self, places: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """(2, ...) in -1..1 -> x and y in pixels of the upright picture."""
        return (places[0] + 1) * ((self.width - 1) / 2), (places[1] + 1) * ((self.height - 1) / 2)

    def __call__(self, points: np.ndarray) -> np.ndarray:
        """(n, 2) on the flat page -> (n, 2) on the picture. Past the edge of the grid its last cell is carried on."""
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

    def flatten(self, image: np.ndarray) -> np.ndarray:
        """The flat page: every pixel taken from where the grid says it lies in the upright picture."""
        flat = np.empty_like(image)
        columns = np.arange(self.width) * ((self.grid.shape[2] - 1) / (self.width - 1))
        rows = np.arange(self.height) * ((self.grid.shape[1] - 1) / (self.height - 1))
        for top in range(0, self.height, STRIP):
            map_x, map_y = self.pixels(between(self.grid, rows[top:top + STRIP], columns))
            cv2.remap(image, map_x.astype(np.float32), map_y.astype(np.float32), cv2.INTER_LINEAR,
                      dst=flat[top:top + STRIP], borderMode=cv2.BORDER_REPLICATE)
        return flat


def with_grid(model: bytes) -> bytes:
    """The published UVDoc gives the flattened picture only; this adds its grid as an output. Protobuf merges a second
    `graph` field of a ModelProto into the first, and the outputs of a graph are a repeated field, so nothing has to be
    parsed and the file on disk stays as downloaded."""
    def message(number: int, content: bytes) -> bytes:  # a field of bytes, shorter than 128
        return bytes((number << 3 | 2, len(content))) + content

    # ModelProto.graph (7), GraphProto.output (12), ValueInfoProto.name (1)
    return model + message(7, message(12, message(1, GRID.encode())))


class Dewarp:
    """UVDoc on the CPU, loaded for the first page that needs it."""

    def __init__(self, model: Path, threads: int):
        self.model = model
        self.threads = threads
        self.version = version_of(model)
        self._session: Any = None

    def grid(self, image: np.ndarray) -> np.ndarray:
        """(2, 45, 31) for an upright RGB picture. It is brought to the model's size here, the way the graph itself
        would, so that the graph does not work on the whole picture."""
        if self._session is None:
            self._session = cpu_session(with_grid(self.model.read_bytes()), self.threads)
        height, width = image.shape[:2]
        rows, columns = np.linspace(0, height - 1, NET[1]), np.linspace(0, width - 1, NET[0])
        small = between(image.transpose(2, 0, 1)[::-1], rows, columns)  # the model takes BGR
        return np.asarray(self._session.run([GRID], {"image": (small / 255)[None]})[0][0])

    def flatten(self, image: np.ndarray) -> tuple[np.ndarray, Warp]:
        """An upright RGB picture -> the flat page, and the way back."""
        height, width = image.shape[:2]
        warp = Warp(self.grid(image), width, height)
        return warp.flatten(image), warp
