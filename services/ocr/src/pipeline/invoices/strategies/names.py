"""賣方名稱的做法：紙上指明的（labelled、stamp），與只憑版面位置認的（above_heading、company、shop）。"""
from __future__ import annotations

import re

from pipeline import checks
from pipeline.invoices.lines import Line, Value, labelled, printed
from pipeline.invoices.plugins import Page, Plugins

NAMES: Plugins[Value | None] = Plugins("seller_name")
_ANY = re.compile(r"[^:：].+")


def labelled_name(page: Page, label: re.Pattern[str]) -> Value | None:
    return labelled(page.lines, page.places, label, _ANY)


@NAMES.register("labelled")
def seller_label(page: Page) -> Value | None:
    return labelled_name(page, page.template.patterns.seller_name)


@NAMES.register("stamp")
def in_the_stamp(page: Page) -> Value | None:
    suffix = page.template.patterns.company_suffix
    return next((Value(printed(page.lines[at]), (at,)) for at in page.stamp
                 if suffix.search(checks._written(page.lines[at]))), None)


def _top(page: Page, length: tuple[int, int]):
    """頁面上方、長度合理的行，由上而下。"""
    low, high = length
    bottom = max((page.lines[at]["bbox"][3] for at in page.places), default=0)
    for at in sorted(page.places, key=lambda at: page.lines[at]["bbox"][1]):
        if page.lines[at]["bbox"][1] > bottom * page.template.layout.shop_region:
            return
        text = checks._written(page.lines[at])
        if low <= len(text) <= high and not page.template.patterns.buyer_name.search(text):
            yield at, text


@NAMES.register("shop")
def shop(page: Page) -> Value | None:
    """收據與電子發票的抬頭：上半部第一個像商號的行。"""
    suffix = page.template.patterns.company_suffix
    return next((Value(printed(page.lines[at]), (at,)) for at, text in _top(page, page.template.layout.shop_length)
                 if suffix.search(text)), None)


def _wrapped(page: Page, at: int, step: int) -> Value:
    """折成兩行的公司名稱。step 1：`at` 是前半；-1：`at` 是後半。"""
    lines = page.lines
    ordered = sorted(page.places, key=lambda other: lines[other]["bbox"][1])
    other = ordered.index(at) + step
    pair = [at]
    if 0 <= other < len(ordered):
        tail = ordered[other] if step > 0 else at
        if page.template.patterns.company_wrapped.match(checks._written(lines[tail])):
            pair = sorted([at, ordered[other]], key=lambda one: lines[one]["bbox"][1])
    return Value("".join(printed(lines[one]) for one in pair), tuple(pair))


@NAMES.register("company")
def company(page: Page) -> Value | None:
    """收銀機統一發票把營業人印在字軌號碼下方。"""
    return next((_wrapped(page, at, 1) for at, text in _top(page, page.template.layout.company_length)
                 if text.endswith("公司")), None)


def _readable(page: Page, line: Line) -> str | None:
    """這一行可當名稱的文字。仲裁選中的讀法只剩一個字時（圖形標誌常這樣），改用另一個辨識器讀到的。"""
    other = (reading["text"] for reading in line.get("readings", {}).values())
    for text in (line.get("plain", line["text"]), *other):
        text = text.strip()
        if len(text) >= 2 and not re.fullmatch(r"[\d\W]+", text) \
                and not page.template.patterns.not_a_name.search(text):
            return text
    return None


@NAMES.register("above_heading")
def above_heading(page: Page) -> Value | None:
    """電子發票證明聯最上面是營業人的名稱或標誌：取緊貼在標題上方的那一行。"""
    lines = page.lines
    headings = [at for at in page.places if page.template.patterns.heading.search(checks._written(lines[at]))]
    if not headings:
        return None
    # 只認最上面那一個：頁尾的「退貨憑電子發票證明聯正本辦理」上方是門市代號，不是營業人
    anchor = min(headings, key=lambda at: lines[at]["bbox"][1])
    top = lines[anchor]["bbox"][1]
    reach = page.template.layout.heading_reach * (lines[anchor]["bbox"][3] - top)
    over = {at: name for at in page.places if 0 < top - lines[at]["bbox"][1] <= reach
            and (name := _readable(page, lines[at]))}
    if not over:
        return None
    nearest = max(over, key=lambda at: lines[at]["bbox"][1])
    if over[nearest] != printed(lines[nearest]):
        return Value(over[nearest], (nearest,))
    return _wrapped(page, nearest, -1)
