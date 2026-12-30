"""Two documents on one image: character error rate of pairs of your own pages set side by side, against the same pages
read alone. The loss is what the reading order (pipeline/layout.py) and the smaller scale cost.

    uv run --project services/ocr python services/ocr/comparison/side_by_side.py labels.jsonl [more.jsonl] [--right-first]

One {"image": "page.png", "text": "full ground truth"} a line, as for evaluate.py. Every page is paired with the next one,
the last with the first, in two ways: `flush`, scaled to one height with nothing between them, and `bed`, at their own
size on a grey ground, one lower than the other and both a little askew. --right-first is for vertical writing, whose
right page is read first. Numbers only: nothing that was read is printed.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "lib"), str(ROOT / "services" / "ocr" / "src")]

from config import load_config  # noqa: E402
from evaluate import as_read  # noqa: E402
from pipeline.dual_read_engine import DualReadEngine  # noqa: E402
from trainer_ctc import character_errors, load_rgb, read_manifest  # noqa: E402

GROUND, GAP, LOWER, ASKEW = 235, 60, 150, 0.6  # of `bed`: grey level, pixels, pixels, degrees


def flush(left: np.ndarray, right: np.ndarray) -> np.ndarray:
    height = min(len(left), len(right))
    return np.hstack([cv2.resize(page, (round(page.shape[1] * height / len(page)), height), interpolation=cv2.INTER_AREA)
                      for page in (left, right)])


def bed(left: np.ndarray, right: np.ndarray) -> np.ndarray:
    ground = np.full((max(len(left), len(right) + LOWER), left.shape[1] + GAP + right.shape[1], 3), GROUND, np.uint8)
    for page, x, y, angle in ((left, 0, 0, ASKEW), (right, left.shape[1] + GAP, LOWER, -ASKEW)):
        height, width = page.shape[:2]
        turn = cv2.getRotationMatrix2D((width / 2, height / 2), angle, 1)
        ground[y:y + height, x:x + width] = cv2.warpAffine(page, turn, (width, height), flags=cv2.INTER_CUBIC,
                                                           borderValue=(GROUND,) * 3)
    return ground


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("labels", type=Path, nargs="+")
    parser.add_argument("--right-first", action="store_true")
    args = parser.parse_args()
    rows = [row for path in args.labels for row in read_manifest(path)]
    config = load_config()
    engine = DualReadEngine(config)

    def errors(image: np.ndarray, truth: str) -> int:
        return character_errors(engine.read_single(as_read(image, config))["text"], truth)

    characters = sum(len("".join(row["text"].split())) for row in rows)
    alone = sum(errors(load_rgb(row["image"]), row["text"]) for row in rows)
    print(f"alone  CER {100 * alone / max(1, characters):6.2f}%  {len(rows)} pages")
    for together in (flush, bed):
        wrong = 0
        for first, second in zip(rows, rows[1:] + rows[:1]):
            pages = [load_rgb(row["image"]) for row in (first, second)]
            wrong += errors(together(*(pages[::-1] if args.right_first else pages)), first["text"] + "\n" + second["text"])
        print(f"{together.__name__:6} CER {100 * wrong / max(1, 2 * characters):6.2f}%  {len(rows)} pairs")


if __name__ == "__main__":
    main()
