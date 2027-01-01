"""依模板把一頁的各行與條碼組成單據。這裡只有流程；標籤、版面比例與做法的順序在 config/invoices.yaml。"""
from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from decimal import Decimal
from typing import Any

from pipeline import checks
from pipeline.invoices.einvoice import Code, Einvoice, parse_codes
from pipeline.invoices.lines import Box, Line, Value, amount_of, doubtful, labelled, level, slope, upright
from pipeline.invoices.plugins import Page
from pipeline.invoices.strategies.items import ITEMS
from pipeline.invoices.strategies.names import NAMES, labelled_name
from pipeline.invoices.strategies.numbers import NUMBERS, SELLER_IDS
from pipeline.invoices.taxid import valid_tax_id
from pipeline.invoices.template import Template, load

Registered = Callable[[str], "dict[str, str] | None"]  # 統一編號 -> 登記名


def looks_like(lines: Sequence[Line], template: Template | None = None) -> bool:
    """這一頁是否可能有發票或收據，值得讀原始影像找條碼。"""
    hint = (template or load()).hint
    return any(hint.search(checks._written(line)) for line in lines)


# --- 組成一張單據 -----------------------------------------------------------------------------------------------------

def _number(value: Decimal | None) -> int | float | None:
    if value is None:
        return None
    return int(value) if value == value.to_integral_value() else float(value)


class _Builder:
    """欄位與它們的來源、框與覆核標記。"""

    def __init__(self, lines: Sequence[Line], shown: Sequence[Box]):
        self.lines, self.shown = lines, shown  # shown：原頁上的框，回應用的是它
        self.warnings: list[str] = []

    def warn(self, code: str, *fields: dict[str, Any] | None) -> None:
        if code not in self.warnings:
            self.warnings.append(code)
        for field in fields:
            if field:
                field["review"] = True

    def box(self, at: Sequence[int]) -> Box | None:
        if not at:
            return None
        boxes = [self.shown[i] for i in at]
        return [min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)]

    def field(self, text: Value | None, code: Any = None, code_box: Box | None = None) -> dict[str, Any] | None:
        """兩個來源併成一個欄位。條碼優先；不一致時標記。"""
        def plain(value: Any) -> Any:
            return _number(value) if isinstance(value, Decimal) else value

        if code is None:
            if text is None:
                return None
            return {"value": plain(text.value), "source": "text", "bbox": self.box(text.at),
                    "review": any(doubtful(self.lines[at]) for at in text.at)}
        same = text is not None and text.value == code
        field = {"value": plain(code), "source": "qr", "bbox": self.box(text.at) if text and same else code_box,
                 "review": False}
        if text is not None and not same:
            self.warn("qr_text_differ", field)
        return field


def _stamp_block(lines: Sequence[Line], places: Sequence[int], template: Template) -> list[int]:
    """統一發票專用章的範圍：印著「專用章」那行下方、左右與它重疊的幾行。章裡的名稱與統一編號是賣方的。"""
    for anchor in places:
        if not template.patterns.stamp.search(checks._written(lines[anchor])):
            continue
        left, top, right, bottom = lines[anchor]["bbox"]
        return [at for at in places if at != anchor and 0 <= lines[at]["bbox"][1] - top <= template.layout.stamp_reach * (bottom - top)
                and lines[at]["bbox"][0] < right and lines[at]["bbox"][2] > left]
    return []


def _date(lines: Sequence[Line], places: Sequence[int], period: re.Pattern[str]) -> Value | None:
    named = sorted(places, key=lambda at: "日期" not in checks._written(lines[at]))
    for at in named:
        days = checks.dates(period.sub(" ", checks._text(lines[at])))
        if len(days) == 1:
            year, month, day = days.pop()
            return Value(f"{year}-{month:02d}-{day:02d}", (at,))
    return None


def _one(lines: Sequence[Line], shown: Sequence[Box], places: Sequence[int], code: Einvoice | None,
         code_box: Box | None, registered: Registered | None, template: Template) -> dict[str, Any] | None:
    profile = template.profile([checks._written(lines[at]) for at in places], coded=code is not None)
    if profile is None:
        return None
    patterns = template.patterns
    page = Page(lines, places, _stamp_block(lines, places, template), template)
    total = amount_of(lines, places, profile.amounts.total)
    stand_in = total is None and bool(profile.amounts.total_fallback)
    if stand_in:
        total = amount_of(lines, places, profile.amounts.total_fallback)
    number = NUMBERS.first(profile.number, page)
    if not code and total is None and not (profile.keep_without_total and number):
        return None
    build = _Builder(lines, shown)
    outside, stamp, tax_id_value = page.outside, page.stamp, patterns.tax_id
    seller_id = (labelled(lines, outside, patterns.seller_id, tax_id_value)
                 or labelled(lines, stamp, patterns.plain_id, tax_id_value))
    buyer_id = labelled(lines, outside, patterns.buyer_id, tax_id_value)
    plain_id = labelled(lines, outside, patterns.plain_id, tax_id_value)
    # 章外沒指明哪一方的「統一編號」：統一發票上是買受人的欄位（要印有買受人才算），收據與電子發票是開立者的
    if plain_id and plain_id not in (seller_id, buyer_id):
        if profile.unnamed_tax_id == "seller":
            seller_id = seller_id or plain_id
        elif any(patterns.buyer_id.search(checks._written(lines[at])) for at in outside):
            buyer_id = buyer_id or plain_id
    seller_id = seller_id or SELLER_IDS.first(profile.seller_id_fallback, page)
    name = NAMES.first(profile.seller_name.printed, page)
    guessed = None  # 只憑版面位置認出的名稱（標誌、抬頭、字軌下方的公司行），一律請人覆核
    if name is None:
        guessed = NAMES.first(profile.seller_name.guess, page)
    name = name or guessed or NAMES.first(profile.seller_name.fallback, page)

    out: dict[str, Any] = {
        "kind": profile.kind,
        "number": build.field(number, code.number if code else None, code_box),
        "date": build.field(_date(lines, places, patterns.period), code.date if code else None, code_box),
        "seller": {"name": build.field(name),
                   "tax_id": build.field(seller_id, code.seller if code else None, code_box)},
        "buyer": {"name": build.field(labelled_name(page, patterns.buyer_name)),
                  "tax_id": build.field(buyer_id, code.buyer if code else None, code_box)},
        "net_amount": build.field(amount_of(lines, places, profile.amounts.net), code.net if code else None, code_box),
        "tax_amount": build.field(amount_of(lines, places, profile.amounts.tax)),
        "total_amount": build.field(total, code.total if code else None, code_box),
    }
    if stand_in and not code and out["total_amount"]:
        out["total_amount"]["review"] = True  # 不是印著「總計」的那一行
    if guessed and out["seller"]["name"]:
        out["seller"]["name"]["review"] = True
    for party in (out["seller"], out["buyer"]):
        found = party["tax_id"]
        if found and not valid_tax_id(found["value"]):
            build.warn("tax_id_invalid", found)

    # 登記名另放一欄，不改寫單據上印的名稱。統編要覆核就不查：錯的統編會配到別家公司
    tax_id = out["seller"]["tax_id"]
    out["seller"]["registered_name"] = registered(tax_id["value"]) \
        if registered and tax_id and not tax_id["review"] and valid_tax_id(tax_id["value"]) else None

    read = ITEMS.first(template.items, page) or []
    items = [{"description": item.description, "quantity": _number(item.quantity),
              "unit_price": _number(item.unit_price), "amount": _number(item.amount), "source": "text",
              "review": item.description is None or any(doubtful(lines[at]) for at in at_lines)}
             for item, at_lines in read]
    values = [item for item, _ in read]
    if not items and code and code.complete:
        values = list(code.items)
        items = [{"description": item.description, "quantity": _number(item.quantity),
                  "unit_price": _number(item.unit_price), "amount": _number(item.amount), "source": "qr",
                  "review": False} for item in values]
    out["items"] = items
    if code and code.listed is not None and len(items) < code.listed:
        build.warn("items_incomplete")

    amounts = {field: None if not out[field] else Decimal(str(out[field]["value"]))
               for field in ("net_amount", "tax_amount", "total_amount")}
    net, tax, whole = amounts.values()
    if net is not None and tax is not None and whole is not None and net + tax != whole:
        build.warn("amounts_do_not_add_up", out["net_amount"], out["tax_amount"], out["total_amount"])
    for item, shown_item in zip(values, items):
        count, price, subtotal = item.quantity, item.unit_price, item.amount
        if count is not None and price is not None and subtotal is not None \
                and abs(count * price - subtotal) >= 1:  # 單價常經四捨五入
            build.warn("amounts_do_not_multiply", shown_item)
    sums = [item.amount for item in values if item.amount is not None]
    if sums and len(sums) == len(values) and (whole is not None or net is not None) \
            and sum(sums, Decimal(0)) not in (whole, net):
        build.warn("amounts_do_not_add_up", out["total_amount"])
    for at in places:
        spelled = checks.capitals(checks._written(lines[at]))
        if spelled is not None and whole is not None and spelled != whole \
                and checks._is_the_total(lines, places, at):
            build.warn("amount_in_words_differs", out["total_amount"])
    out["warnings"] = build.warnings
    return out


def of_page(lines: Sequence[Line], codes: Sequence[Code] = (), turn: int = 0,
            size: tuple[int, int] = (0, 0),
            registered: Registered | None = None, template: Template | None = None) -> list[dict[str, Any]]:
    """一頁上的每張發票或收據。`turn`：頁面轉正要逆時針轉的度數；回應的框一律是原頁座標。"""
    template = template or load()
    width, height = size
    shown = [list(line["bbox"]) for line in lines]
    tilt = slope(lines, turn)  # 歪著拍的頁面：把各行扳平，同一列才對得起來
    read = [{**line, "bbox": level(upright(line["bbox"], turn, width, height), tilt)} for line in lines]
    parsed = [(einvoice, level(upright(einvoice.bbox, turn, width, height), tilt))
              for einvoice in parse_codes(codes)]
    original = [einvoice.bbox for einvoice, _ in parsed]
    sheets: dict[int, list[int]] = {}
    for at, line in enumerate(read):
        if not line.get("note") and not line.get("upward"):
            sheets.setdefault(line.get("sheet") or 1, []).append(at)
    groups: list[tuple[list[int], int | None]] = []
    for _, places in sorted(sheets.items()):
        mine = [n for n, (_, box) in enumerate(parsed) if _holds(read, places, box)]
        if len(mine) < 2:
            groups.append((places, mine[0] if mine else None))
            continue
        # 一張影像上並排的幾張發票：各行歸給水平上最近的條碼組（左方條碼的右緣大約是發票中線）
        parts: dict[int, list[int]] = {n: [] for n in mine}
        for at in places:
            middle = (read[at]["bbox"][0] + read[at]["bbox"][2]) / 2
            parts[min(mine, key=lambda n: abs(parsed[n][1][2] - middle))].append(at)
        groups += [(part, n) for n, part in parts.items()]
    used = {n for _, n in groups}
    groups += [([], n) for n in range(len(parsed)) if n not in used]  # 只有條碼讀得到
    out = []
    for places, n in groups:
        stamped = [at for at in places if read[at].get("stamp") != "text"]
        einvoice = None if n is None else parsed[n][0]
        found = _one(read, shown, stamped, einvoice, None if n is None else original[n], registered, template)
        if found:
            out.append(found)
    return out


def _holds(lines: Sequence[Line], places: Sequence[int], box: Box) -> bool:
    """條碼是否落在這張紙的文字範圍內或其正下方。"""
    if not places:
        return False
    left = min(lines[at]["bbox"][0] for at in places)
    right = max(lines[at]["bbox"][2] for at in places)
    return left - (box[2] - box[0]) <= (box[0] + box[2]) / 2 <= right + (box[2] - box[0])
