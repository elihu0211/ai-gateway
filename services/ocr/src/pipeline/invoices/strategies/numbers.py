"""字軌號碼與統一編號的做法。"""
from __future__ import annotations

from pipeline import checks
from pipeline.invoices.lines import Value, right_of
from pipeline.invoices.plugins import Page, Plugins
from pipeline.invoices.taxid import valid_tax_id

NUMBERS: Plugins[Value | None] = Plugins("number")
SELLER_IDS: Plugins[Value | None] = Plugins("seller_id")


@NUMBERS.register("printed")
def printed_number(page: Page) -> Value | None:
    for at in page.places:
        found = page.template.patterns.number.search(checks._written(page.lines[at]))
        if found:
            return Value(found[1] + found[2], (at,))
    return None


@NUMBERS.register("split")
def split_number(page: Page) -> Value | None:
    """字軌字母與數字被找成左右兩行。"""
    patterns, lines = page.template.patterns, page.lines
    for at in page.places:
        if patterns.number_letters.fullmatch(checks._written(lines[at])):
            for other in right_of(lines, page.places, at)[:1]:
                if patterns.number_digits.fullmatch(checks._written(lines[other])):
                    return Value(checks._written(lines[at]) + checks._written(lines[other]), (at, other))
    return None


@SELLER_IDS.register("after_no")
def after_no(page: Page) -> Value | None:
    """「NO.」後面也可能是流水號，只收檢查碼相符的。"""
    pattern = page.template.patterns.tax_id_after_no
    return next((Value(found[1], (at,)) for at in page.outside
                 if (found := pattern.match(checks._written(page.lines[at]))) and valid_tax_id(found[1])), None)
