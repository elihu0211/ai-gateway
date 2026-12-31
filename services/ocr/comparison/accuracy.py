"""以產生頁面時使用的確切文字為準，衡量頁面讀得多好。

兩組頁面，都是虛構的文件，各自附有印刷文字與其位置：pages/gt.json 列出字串，pages80/truth.json 列出印刷行。讀取結果即服
務回傳的內容：
{"text": ..., "lines": [{"text": ..., "polygon": [[x, y], ...]}]}。
"""
from __future__ import annotations

import collections
import difflib
import json
import unicodedata
from pathlib import Path
from typing import Any

import cv2
import numpy as np

SETS = {"pages": "gt.json", "pages80": "truth.json"}


def squash(text: str) -> str:
    return "".join(unicodedata.normalize("NFKC", text).split())


def distance_within(pattern: str, text: str) -> int:
    """在 `text` 某處找出 `pattern` 所需的最少編輯次數（Myers 位元向量）。"""
    m = len(pattern)
    peq: dict[str, int] = collections.defaultdict(int)
    for i, c in enumerate(pattern):
        peq[c] |= 1 << i
    mask, high = (1 << m) - 1, 1 << (m - 1)
    pv, mv, score = mask, 0, m
    best = m
    for c in text:
        eq = peq.get(c, 0)
        xv = eq | mv
        xh = (((eq & pv) + pv) ^ pv) | eq
        ph = mv | (~(xh | pv) & mask)
        mh = pv & xh
        score += bool(ph & high) - bool(mh & high)
        ph, mh = (ph << 1) & mask, (mh << 1) & mask
        pv = mh | (~(xv | ph) & mask)
        mv = ph & xv
        best = min(best, score)
    return best


def distance(a: str, b: str) -> int:
    row = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        last, row[0] = row[0], i
        for j, y in enumerate(b, 1):
            last, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, last + (x != y))
    return row[-1]


def variant(name: str) -> str:
    """ "pages/form0_scan.jpg" 與 "pages80/form-0-scan.jpg" 都是各自組別的掃描版。"""
    folder, file = name.split("/", 1)
    stem = file.rsplit(".", 1)[0]
    return f"{folder} {stem.replace('-', '_').rsplit('_', 1)[-1]}"


def page_files(data: Path, limit: int | None = None) -> dict[str, Path]:
    """每一頁及其名稱，例如 "pages/form0_clean.png"；`limit` 取每組的前幾頁。"""
    found: dict[str, Path] = {}
    for folder in SETS:
        files = sorted(p for p in (data / folder).iterdir() if p.suffix in (".png", ".jpg"))
        found.update({f"{folder}/{p.name}": p for p in files[:limit]})
    return found


def score_strings(truth: list[dict[str, Any]], results: dict[str, Any]) -> dict[str, dict[str, int]]:
    """pages/：完全找到的字串數，以及各字串在其頁面文字中最佳位置的錯字數。"""
    totals: dict[str, collections.Counter[str]] = collections.defaultdict(collections.Counter)
    for page in truth:
        name = "pages/" + page["file"]
        if name not in results:
            continue
        cell, text = totals[variant(name)], squash(results[name]["text"])
        for item in page["items"]:
            wanted = squash(item["text"])
            if not wanted:
                continue
            wrong = 0 if wanted in text else distance_within(wanted, text)
            cell["strings"] += 1
            cell["found"] += wrong == 0
            cell["errors"] += wrong
    return {kind: dict(cell) for kind, cell in sorted(totals.items())}


def score_rows(truth: list[dict[str, Any]], results: dict[str, Any]) -> dict[str, dict[str, int]]:
    """pages80/：讀取結果歸給重疊最多的印刷行；統計錯字數、完全讀對的行數，以及完全讀對的數字欄位數。"""
    totals: dict[str, collections.Counter[str]] = collections.defaultdict(collections.Counter)
    for page in truth:
        name = "pages80/" + page["file"]
        if name not in results:
            continue
        quads = [np.array(row["quad"], np.float32) for row in page["rows"]]
        got: list[list[dict[str, Any]]] = [[] for _ in page["rows"]]
        for line in results[name]["lines"]:
            polygon = cv2.convexHull(np.array(line["polygon"], np.float32)).reshape(-1, 2)
            shared = [cv2.intersectConvexConvex(polygon, quad)[0] for quad in quads]
            best = int(np.argmax(shared))
            if shared[best] / max(cv2.contourArea(polygon), 1.0) >= 0.25:
                got[best].append(line)
        cell = totals[variant(name)]
        for row, lines in zip(page["rows"], got):
            lines.sort(key=lambda line: float(np.mean([p[0] for p in line["polygon"]])))
            wanted, text = squash(row["text"]), squash("".join(line["text"] for line in lines))
            wrong = distance(wanted, text)
            cell["chars"] += len(wanted)
            cell["errors"] += wrong
            cell["exact"] += wrong == 0
            cell["lines"] += 1
            cell["fields"] += len(row["fields"])
            cell["fields_ok"] += sum(squash(field) in text for field in row["fields"])
    return {kind: dict(cell) for kind, cell in sorted(totals.items())}


def score(data: Path, results: dict[str, Any]) -> dict[str, dict[str, dict[str, int]]]:
    truth = {folder: json.loads((data / folder / file).read_text(encoding="utf-8")) for folder, file in SETS.items()}
    return {"strings": score_strings(truth["pages"], results), "rows": score_rows(truth["pages80"], results)}


def difference(base: dict[str, Any], other: dict[str, Any]) -> dict[str, dict[str, int]]:
    """雙方都讀過的頁面：有幾頁文字相同，以及只有其中一方有的行。"""
    totals: dict[str, collections.Counter[str]] = collections.defaultdict(collections.Counter)
    for page in sorted(set(base) & set(other)):
        a = [line["text"] for line in base[page]["lines"]]
        b = [line["text"] for line in other[page]["lines"]]
        same = sum(block.size for block in difflib.SequenceMatcher(a=a, b=b, autojunk=False).get_matching_blocks())
        cell = totals[variant(page)]
        cell["pages"] += 1
        cell["equal"] += base[page]["text"] == other[page]["text"]
        cell["lines"] += len(a)
        cell["only_base"] += len(a) - same
        cell["only_other"] += len(b) - same
    return {kind: dict(cell) for kind, cell in sorted(totals.items())}
