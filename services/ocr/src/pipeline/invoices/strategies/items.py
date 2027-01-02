"""品項明細的做法。"""
from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal
from typing import Any

from pipeline import checks
from pipeline.invoices.einvoice import Item
from pipeline.invoices.lines import Line, right_of
from pipeline.invoices.plugins import Page, Plugins

Found = list[tuple[Item, tuple[int, ...]]]
ITEMS: Plugins[Found] = Plugins("items")


def _cell(lines: Sequence[Line], places: Sequence[int], row: int, column: Sequence[int]) -> int | None:
    found = [at for at in column if at in places and at != row and checks._same_row(lines[row], lines[at])]
    return min(found, key=lambda at: abs(lines[at]["bbox"][0] - lines[row]["bbox"][0])) if found else None


def _money(page: Page, text: str) -> Decimal | None:
    return checks.amount(page.template.patterns.tax_suffix.sub("", text))


@ITEMS.register("table")
def table(page: Page) -> Found:
    """有欄標題的品項表：品名、數量、單價、金額。"""
    lines, places = page.lines, page.places
    heads = {name: [at for at in places if pattern.search(checks._written(lines[at]))
                    and len(checks._written(lines[at])) <= page.template.layout.head_length]
             for name, pattern in dict(page.template.item_columns).items()}
    for amount_head in heads["amount"]:
        row = {name: next((at for at in found if at != amount_head
                           and checks._same_row(lines[at], lines[amount_head])), None)
               for name, found in heads.items() if name != "amount"}
        if row["quantity"] is None and row["unit_price"] is None:
            continue
        titles = {"amount": amount_head, **{name: at for name, at in row.items() if at is not None}}

        def middle(at: int) -> float:
            return (lines[at]["bbox"][0] + lines[at]["bbox"][2]) / 2

        def column(name: str) -> list[int]:  # 欄標題下方、且離它比離其他標題近的行
            return [at for at in checks._under(lines, places, titles[name])
                    if min(titles, key=lambda other: abs(middle(titles[other]) - middle(at))) == name]

        columns = {name: column(name) for name in titles if name != "amount"}
        ends = [lines[at]["bbox"][1] for at in places if lines[at]["bbox"][1] > lines[amount_head]["bbox"][3]
                and any(p.search(checks._written(lines[at])) for p in page.template.closing)]
        items = []
        for at in column("amount"):
            total = _money(page, checks._written(lines[at]))
            if total is None or ends and lines[at]["bbox"][1] >= min(ends) - 2:
                continue
            used = [at]
            cells: dict[str, Any] = {"description": None, "quantity": None, "unit_price": None}
            for name, below in columns.items():
                other = _cell(lines, places, at, below)
                if other is None or other in used or lines[other]["bbox"][0] >= lines[at]["bbox"][0]:
                    continue
                written = checks._written(lines[other])
                cells[name] = lines[other]["text"].strip() if name == "description" else _money(page, written)
                used.append(other)
            items.append((Item(cells["description"], cells["quantity"], cells["unit_price"], total), tuple(used)))
        if items:
            return items
    return []


@ITEMS.register("receipt")
def receipt(page: Page) -> Found:
    """沒有欄標題的明細：左邊品名，中間「單價 x 數量」，右邊金額；或金額帶課稅別，品名在同一行、左側或上一列。"""
    lines, places, patterns = page.lines, page.places, page.template.patterns
    order = sorted(places, key=lambda at: (lines[at]["bbox"][1], lines[at]["bbox"][0]))
    ends = min((lines[at]["bbox"][1] for at in places
                if any(p.search(checks._written(lines[at])) for p in page.template.closing)), default=None)
    taken: set[int] = set()
    items = []

    def left_of(at: int) -> list[int]:
        return sorted((other for other in places if other != at and other not in taken
                       and lines[other]["bbox"][2] <= lines[at]["bbox"][0] + 2
                       and checks._same_row(lines[at], lines[other])), key=lambda other: lines[other]["bbox"][0])

    def above(at: int) -> list[int]:  # 上一列的品名；條碼號與別的金額不是
        left, top, right, bottom = lines[at]["bbox"]
        found = [other for other in places if other not in taken and other != at
                 and 0 < top - lines[other]["bbox"][1] <= page.template.layout.row_above * (bottom - top) and lines[other]["bbox"][0] <= right
                 and not checks._same_row(lines[at], lines[other])
                 and not patterns.barcode.match(lines[other]["text"].strip())
                 and not patterns.priced.match(lines[other]["text"].strip())]
        return [max(found, key=lambda other: lines[other]["bbox"][1])] if found else []

    # 有「x 數量」的行先認，旁邊的金額才不會自己成為一項
    for at in sorted(order, key=lambda at: not patterns.times.match(checks._written(lines[at]))):
        if at in taken:
            continue
        times = patterns.times.match(checks._written(lines[at]))
        priced = patterns.priced.match(lines[at]["text"].strip())
        if not times and (not priced or ends is not None and lines[at]["bbox"][1] >= ends - 2):
            continue
        used = [at]
        quantity = price = total = None
        name = ""
        if times:
            price, quantity = Decimal(times[1]), Decimal(times[2])
            total = _money(page, times[3]) if times[3] else None
            if total is None:
                for other in right_of(lines, places, at)[:1]:
                    total = _money(page, checks._written(lines[other]))
                    used.append(other)
        elif priced:
            total, name = _money(page, priced["amount"]), priced["lead"].strip()
            count = patterns.count.match(name)
            if count:
                quantity, name = Decimal(count[1]), ""
        if not name:
            beside = left_of(at)
            named = beside or above(at)
            used += named
            name = "".join(lines[other]["text"].strip() for other in named)
        taken.update(used)
        items.append((Item(name or None, quantity, price, total), tuple(used)))
    return sorted(items, key=lambda found: lines[found[1][0]]["bbox"][1])
