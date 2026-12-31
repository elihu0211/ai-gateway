"""表單欄位：表格中標籤旁的內容，或行中「label:」之後的內容。

不詢問任何模型。標籤與值都是辨識器讀到的行，因此每個值在頁面上有位置並保留其疑點。列無法配對的表格（如表頭下的品項清單）
不產生欄位。
"""
from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence
from typing import Any, NamedTuple

LONGEST_LABEL = 20
# 「label: value」；https://... 之類的位址沒有標籤
_LABELLED = re.compile(rf"\s*([^：:]{{1,{LONGEST_LABEL}}}?)\s*[：:](?!//)\s*(.*)", re.DOTALL)
# 同一行下一個標籤的起點；10:30 之類的時間不是
_NEXT = re.compile(r"\s+(?=[^\s：:\d]{1,12}[：:](?!//))")
_NUMBERED = re.compile(r"\d{2}")  # 標籤是詞：日期、金額或電話號碼是值


class Place(NamedTuple):
    """表格儲存格：位置、涵蓋的列與其中的行。"""
    bbox: Sequence[float]
    row: int
    rowspan: int
    lines: Sequence[dict[str, Any]]


def _text(lines: Sequence[dict[str, Any]]) -> str:
    return "".join(line.get("plain", line["text"]) for line in lines).strip()


def _written(lines: Sequence[dict[str, Any]]) -> Sequence[dict[str, Any]]:
    """去除壓在其他文字上的印章字元後的行，那些字元沒有人寫進表單。"""
    return [line for line in lines if line.get("stamp") != "text"]


def _field(key: str, value: str, lines: Sequence[dict[str, Any]], bbox: Sequence[float]) -> dict[str, Any]:
    """`bbox` 是沒有寫任何東西時值應在的位置。"""
    if lines:
        boxes = [line["bbox"] for line in lines]
        bbox = [*(min(box[at] for box in boxes) for at in (0, 1)), *(max(box[at] for box in boxes) for at in (2, 3))]
    sure = [line["confidence"] for line in lines if line.get("confidence") is not None]
    return {"key": key, "value": value, "confidence": min(sure, default=None), "bbox": [round(at) for at in bbox],
            "review": any(line.get("review", False) for line in lines)}


def _is_label(text: str) -> bool:
    return 0 < len(text) <= LONGEST_LABEL and not _NUMBERED.search(text)


def _split(text: str) -> list[tuple[str, str]]:
    """一行中每個「label: value」-> (label, value) 對；行在冒號處結束時 value 為 ""。"""
    parts: list[str] = []
    for part in _NEXT.split(text):
        if parts and not _LABELLED.match(parts[-1]):
            parts[-1] += f" {part}"  # 空格在標籤內，如「姓 名:」
        else:
            parts.append(part)
    found = [match for match in map(_LABELLED.match, parts) if match]
    return [(match[1], match[2].strip()) for match in found if _is_label(match[1])]


def labels_in(text: str) -> list[str]:
    """自帶標籤行的標籤：「label: value」。"""
    return [label for label, _ in _split(text)]


def of_table(cells: Sequence[Place]) -> list[dict[str, Any]]:
    """標籤儲存格，各配同列下一格的值。"""
    rows: dict[int, list[Place]] = {}
    for cell in cells:
        # 碰到印章的紅色標籤可能被當成印章文字：沒有其他內容的儲存格保留它
        rows.setdefault(cell.row, []).append(cell._replace(lines=_written(cell.lines) or cell.lines))
    within: list[dict[str, Any]] = []  # 標籤與值在同一格
    pairs: list[tuple[str, str, Place]] = []  # (group, label, value cell)
    groups: list[tuple[int, str]] = []  # (涵蓋的最後一列, 其標籤)
    regular = True
    for number in sorted(rows):
        row = sorted(rows[number], key=lambda cell: cell.bbox[0])
        groups = [group for group in groups if group[0] >= number]
        rest: list[Place] = []
        for at, cell in enumerate(row):
            text = _text(cell.lines)
            own = [pair for pair in _split(text) if pair[1]]
            if own:
                within += [_field(key, value, cell.lines, cell.bbox) for key, value in own]
            elif cell.rowspan > 1 and at < len(row) - 1:  # 旁邊各列的標題
                groups.append((number + cell.rowspan - 1, text))
            else:
                rest.append(cell)
        if len(rest) > 1:  # 一列中唯一的儲存格是標題或備註
            regular = regular and len(rest) % 2 == 0
            group = groups[-1][1] if groups else ""
            pairs += [(group, _text(label.lines).rstrip("：: "), value) for label, value in zip(rest[::2], rest[1::2])]
    pairs = [pair for pair in pairs if pair[1]]
    if not regular or len({pair[:2] for pair in pairs}) < len(pairs) or not all(_is_label(label) for _, label, _ in pairs):
        return within
    times = Counter(label for _, label, _ in pairs)
    return within + [_field(f"{group}／{label}" if group and times[label] > 1 else label,
                            _text(value.lines), value.lines, value.bbox) for group, label, value in pairs]


def _beside(label: dict[str, Any], lines: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """同列中標籤右側最近的行，除非它本身是標籤 -> [it] 或 []。"""
    left, top, right, bottom = label["bbox"]
    height = bottom - top
    near = [line for line in lines
            if min(bottom, line["bbox"][3]) - max(top, line["bbox"][1]) >= 0.5 * height
            and -0.5 * height <= line["bbox"][0] - right <= 3 * height and line["bbox"][0] > left]
    near = sorted(near, key=lambda line: line["bbox"][0])[:1]
    return [line for line in near if not _split(_text([line]))]


def of_lines(lines: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """表格外自帶標籤的行。"""
    fields: list[dict[str, Any]] = []
    for line in lines:
        for key, value in _split(_text([line])):
            source = [line] if value else _beside(line, _written(lines))
            fields.append(_field(key, value or _text(source), source, line["bbox"]))
    return fields
