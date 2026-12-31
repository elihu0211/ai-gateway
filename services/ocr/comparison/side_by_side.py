"""一張圖上放兩份文件：把你自己的頁面兩兩並排時的字元錯誤率，與單獨讀同樣頁面相比。損失即為閱讀順序（pipeline/layout.py）與
較小比例尺的代價。

uv run --project services/ocr python services/ocr/comparison/side_by_side.py labels.jsonl [more.jsonl] [--right-first]

每行一個 {"image": "page.png", "text": "full ground truth"}，格式同 evaluate.py。每一頁與下一頁配對，最後一頁與第一頁配
對，有兩種方式：`flush` 縮放到同一高度、中間不留空隙；`bed` 保持原尺寸放在灰色底上，一高一低且都稍微歪斜。--right-first
用於直書，右頁先讀。只輸出數字：不印出任何讀到的內容。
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

GROUND, GAP, LOWER, ASKEW = 235, 60, 150, 0.6  # `bed` 的參數：灰階值、像素、像素、度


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
