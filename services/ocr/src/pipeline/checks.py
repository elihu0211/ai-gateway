"""頁面上的金額與日期彼此一致嗎？只用規則與標準函式庫，不用模型。

每個讀取器都很確定的錯誤數字在此現形：發票各行不再加得起來、中文大寫金額是另一個數，或收據與它壓著的帳單寫著不同總額。不
做任何修正。不一致之處在警告中指名，相關行標記給人，由人判斷哪一邊錯。

只比對能整體讀出的內容。不清楚的金額、日期或標籤不產生警告。一頁會寫許多彼此無關的金額（保費與保額、總額與訂金），因此只
有在標籤表明兩者相同時，才拿一個金額去比對另一個。
"""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from decimal import Decimal
from typing import Any, NamedTuple

Line = Mapping[str, Any]  # text, plain, bbox

# NT 與 $ 分開：若寫成 NT$\? 接著 \$，一行 $NT$NT... 的可能讀法會隨每多一個而加倍
_AMOUNT = re.compile(r"(?:NT|TWD|\$|新[台臺]幣)*(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?(?:元|圓)?整?")
_DATE = re.compile(r"(?<!\d)(\d{2,4})\s*(?:年|[/.-])\s*(\d{1,2})\s*(?:月|[/.-])\s*(\d{1,2})(?!\d)")
_CAPITALS = re.compile(r"[零壹貳貮參叁肆伍陸柒捌玖拾佰仟萬億]{2,}(?=[元圓])")
_DIGITS = {digit: value for value, digits in enumerate(("零", "壹", "貳貮", "參叁", "肆", "伍", "陸", "柒", "捌", "玖"))
           for digit in digits}
_UNITS = {"拾": 10, "佰": 100, "仟": 1000}

_QUANTITY, _PRICE, _SUM = re.compile("數量"), re.compile("單價"), re.compile("金額|小計")
_SUBTOTAL = re.compile("銷售額合計|未稅|小計")
_TAX = re.compile("營業稅|稅額")
_TOTAL = re.compile("總計|總額|總金額|合計|總保險費|[應實]?[收付繳]金額|應[收付繳]總額")
_PAID = re.compile("(?<!應)[收付繳]金額")
_PAID_ON = re.compile("(?:繳費|收費|繳款|收款|付款|交易|消費)日期")
# 標籤與大寫金額之間可以出現的東西：括號、幣別、大寫二字，以及阿拉伯數字寫的同一金額
_BETWEEN = r"(?:[():\d,.元圓整]|新[台臺]幣|NT|TWD|\$|中文|國字|大寫)*"
_NAMED_TOTAL = re.compile(f"(?:{_TOTAL.pattern}|^金額(?=.*大寫)|^(?=.*大寫)){_BETWEEN}$")
_NO_NAME = re.compile(_BETWEEN)
_AFTER_CAPITALS = re.compile(r"[元圓][整正]?(?:\(.*|\))?。?")


class Labelled(NamedTuple):
    label: str
    value: Decimal
    lines: tuple[int, ...]  # 讀到的位置，以行清單中的索引表示


class Finding(NamedTuple):
    code: str
    labels: tuple[str, ...]
    lines: tuple[int, ...]


def _plain(text: str) -> str:
    return "".join(unicodedata.normalize("NFKC", text).split())


def amount(text: str) -> Decimal | None:
    """ "NT$3,480元" -> 3480；不是單獨金額時回傳 None。"""
    found = _AMOUNT.fullmatch(_plain(text))
    return Decimal(found[1].replace(",", "") + (found[2] or "")) if found else None


def dates(text: str) -> set[tuple[int, int, int]]:
    """文字中的日期，一律換算為西元：115/03/18 與 2026-03-18 是同一天。兩位數年份或被截斷的年份兩者皆可能，故略過。"""
    found = set()
    for year, month, day in _DATE.findall(unicodedata.normalize("NFKC", text)):
        if len(year) == 4 and year[:2] in ("19", "20"):
            common = int(year)
        elif len(year) == 3 and year[0] == "1" or len(year) == 4 and year[:2] == "01":  # 收銀機印 0109
            common = int(year) + 1911
        else:
            continue
        if 1 <= int(month) <= 12 and 1 <= int(day) <= 31:
            found.add((common, int(month), int(day)))
    return found


def capitals(text: str) -> Decimal | None:
    """中文大寫金額：參仟肆佰貳拾柒元整 -> 3427。不是合法數字時回傳 None。"""
    found = _CAPITALS.search(_plain(text))
    if not found:
        return None
    total = section = 0
    digit: int | None = None
    for at, character in enumerate(found[0]):
        if character in _DIGITS:
            if digit:
                return None  # 連續兩個數字：中間缺了單位
            digit = _DIGITS[character]
        elif character in _UNITS:
            if digit is None and character != "拾":
                return None  # 此單位前缺數字：佰萬
            section += (1 if digit is None else digit) * _UNITS[character]
            digit = None
        else:
            if at == 0:
                return None
            section += digit or 0
            total = total + section * 10 ** 4 if character == "萬" else (total + section) * 10 ** 8
            section, digit = 0, None
    return Decimal(total + section + (digit or 0))


def _same_row(line: Line, other: Line) -> bool:
    top, bottom = line["bbox"][1], line["bbox"][3]
    shared = min(bottom, other["bbox"][3]) - max(top, other["bbox"][1])
    return shared >= 0.5 * min(bottom - top, other["bbox"][3] - other["bbox"][1])


def _text(line: Line) -> str:
    return line.get("plain", line["text"])


def _written(line: Line) -> str:
    return _plain(_text(line))


def _amounts(lines: Sequence[Line], places: Sequence[int], label: re.Pattern[str]) -> list[Labelled]:
    """帶此類標籤的金額：在同一行其後，或右側最近的行。"""
    found = []
    for at in places:
        text = _written(lines[at])
        named = label.search(text)
        if not named or len(text) > 40:  # 提到總額的句子
            continue
        value = amount(text[named.end():].lstrip(":：)）"))
        if value is not None:
            found.append(Labelled(named[0], value, (at,)))
            continue
        right = [other for other in places if lines[other]["bbox"][0] >= lines[at]["bbox"][2] - 2
                 and _same_row(lines[at], lines[other])]
        for other in sorted(right, key=lambda other: lines[other]["bbox"][0]):
            value = amount(_written(lines[other]))
            if value is not None:
                found.append(Labelled(named[0], value, (at, other)))
            elif _written(lines[other]).upper() in ("NT", "NT$", "$"):
                continue  # 幣別被找成獨立的一行
            break
    return found


def _under(lines: Sequence[Line], places: Sequence[int], head: int) -> list[int]:
    """欄標題下方的行，由上而下：跨過其中線或結束在其附近者。"""
    left, _, right, bottom = lines[head]["bbox"]
    reach = 1.5 * (right - left)
    return sorted((at for at in places if lines[at]["bbox"][1] >= bottom - 2
                   and lines[at]["bbox"][0] <= right + reach and lines[at]["bbox"][2] >= left - reach),
                  key=lambda at: lines[at]["bbox"][1])


def _names(text: str) -> bool:
    """文字是否說明金額是什麼，而非只是幣別、括號或數字。"""
    return not _NO_NAME.fullmatch(text) or "大寫" in text


def _name_beside(lines: Sequence[Line], places: Sequence[int], at: int) -> str | None:
    """左側各行中為金額命名者：最近且有說明內容的那個。"""
    beside = [other for other in places if lines[other]["bbox"][2] <= lines[at]["bbox"][0] + 2
              and _same_row(lines[at], lines[other])]
    written = (_written(lines[other]) for other in sorted(beside, key=lambda other: -lines[other]["bbox"][2]))
    return next(filter(_names, written), None)


def _is_the_total(lines: Sequence[Line], places: Sequence[int], at: int) -> bool:
    """大寫金額是否被稱為總額：依同行前方的標籤，否則依左側最近者，否則依正上方的金額或標籤。"""
    text = _written(lines[at])
    found = _CAPITALS.search(text)
    if not found or not _AFTER_CAPITALS.fullmatch(text[found.end():]):
        return False  # 陸仟元以上
    before = text[:found.start()]
    name = before if _names(before) else _name_beside(lines, places, at)
    if name is None:
        left, top, right, bottom = lines[at]["bbox"]
        above = [other for other in places if lines[other]["bbox"][0] < right and lines[other]["bbox"][2] > left
                 and -2 <= top - lines[other]["bbox"][3] <= 2 * (bottom - top)]
        if above:
            nearest = max(above, key=lambda other: lines[other]["bbox"][3])
            name = _written(lines[nearest])
            name = name if _names(name) else _name_beside(lines, places, nearest)
    return name is not None and _NAMED_TOTAL.search(name) is not None


def _items(lines: Sequence[Line], places: Sequence[int]) -> tuple[list[Finding], list[Labelled], list[int]]:
    """數量、單價、金額欄下的發票列 -> (乘不起來的列, 各列小計, 若有某列無法讀取則無, 以及金額欄下還有什麼：折扣、運
    費、稅)。"""
    heads = [[at for at in places if name.search(_written(lines[at])) and len(_written(lines[at])) <= 8]
             for name in (_QUANTITY, _PRICE, _SUM)]
    row = next(([quantity, price, total] for quantity in heads[0] for price in heads[1] for total in heads[2]
                if _same_row(lines[quantity], lines[price]) and _same_row(lines[price], lines[total])
                and lines[quantity]["bbox"][0] < lines[price]["bbox"][0] < lines[total]["bbox"][0]), None)
    if row is None:
        return [], [], []
    quantity, price, total = row
    columns = [_under(lines, places, head) for head in row]
    findings, sums, complete, used = [], [], True, set(row)
    for at in columns[0]:
        count = amount(_written(lines[at]))
        if count is None:
            continue
        beside: list[int] = []
        for column, start in ((columns[1], at), (columns[2], at)):
            near = [other for other in column if other not in (at, *beside) and _same_row(lines[start], lines[other])
                    and lines[other]["bbox"][0] >= lines[(beside or [at])[-1]]["bbox"][2] - 2
                    and amount(_written(lines[other])) is not None]
            if near:
                beside.append(min(near, key=lambda other: lines[other]["bbox"][0]))
        each, whole = (amount(_written(lines[other])) for other in beside) if len(beside) == 2 else (None, None)
        if each is None or whole is None:
            complete = False
            continue
        sums.append(Labelled(_written(lines[total]), whole, (beside[1],)))
        used.update((at, *beside))
        if abs(count * each - whole) >= 1:  # 單價常經四捨五入
            findings.append(Finding("amounts_do_not_multiply", tuple(_written(lines[head]) for head in row),
                                    (at, *beside)))
    others = [at for at in columns[2] if at not in used and any(map(str.isdigit, _written(lines[at])))]
    return findings, sums if complete else [], others


def _finding(code: str, *groups: Iterable[Labelled]) -> Finding:
    parts = [part for group in groups for part in group]
    return Finding(code, tuple(dict.fromkeys(part.label for part in parts)),
                   tuple(dict.fromkeys(at for part in parts for at in part.lines)))


def of_sheet(lines: Sequence[Line], places: Sequence[int]) -> list[Finding]:
    """單張紙上加不起來之處。"""
    findings, items, others = _items(lines, places)
    subtotals = _amounts(lines, places, _SUBTOTAL)
    taken = {part.lines for part in subtotals}
    totals = [part for part in _amounts(lines, places, _TOTAL) if part.lines not in taken]
    taxes = _amounts(lines, places, _TAX)
    stated = subtotals or totals
    values = {part.value for part in (*subtotals, *totals)}
    if items and stated and sum(part.value for part in items) not in values:
        first = min(lines[part.lines[-1]]["bbox"][1] for part in stated)
        if not any(lines[at]["bbox"][3] <= first for at in others):  # 否則總額不只由品項構成
            findings.append(_finding("amounts_do_not_add_up", items, stated))
    if len(subtotals) == 1 and len(taxes) == 1 and totals:
        if subtotals[0].value + taxes[0].value not in {part.value for part in totals}:
            findings.append(_finding("amounts_do_not_add_up", subtotals, taxes, totals))
    if totals:
        for at in places:
            spelled = capitals(_written(lines[at]))
            if spelled is not None and spelled not in values and _is_the_total(lines, places, at):
                findings.append(_finding("amount_in_words_differs", totals, [Labelled("中文大寫", spelled, (at,))]))
    return findings


def between(lines: Sequence[Line], sheets: Sequence[Sequence[int]]) -> list[Finding]:
    """同一頁各張紙說法不同之處：已付金額與日期。兩張各只有總額的收據是兩筆消費。"""
    findings = []
    totals = [_amounts(lines, places, _TOTAL) for places in sheets]
    named = [part for part in totals if part]
    for first, second in zip(named, named[1:]):
        paid = any(_PAID.search(part.label) for part in (*first, *second))
        if paid and not {part.value for part in first} & {part.value for part in second}:
            findings.append(_finding("sheet_amounts_differ", first, second))
    days = [{day for at in places for day in dates(_text(lines[at]))} for places in sheets]
    for number, places in enumerate(sheets):
        for at in places:
            label = _PAID_ON.search(_written(lines[at]))
            if not label:
                continue
            beside = [at, *sorted((other for other in places if lines[other]["bbox"][0] >= lines[at]["bbox"][2] - 2
                                   and _same_row(lines[at], lines[other])), key=lambda other: lines[other]["bbox"][0])[:1]]
            paid = {day: other for other in beside for day in dates(_text(lines[other]))}
            others = [day for other, day in enumerate(days) if other != number and day]
            if paid and others and not any(paid.keys() & day for day in others):
                findings.append(Finding("sheet_dates_differ", (label[0],), tuple(dict.fromkeys((at, *paid.values())))))
    return findings


def of_page(lines: Sequence[Line]) -> list[Finding]:
    """頁面上所有不一致之處。便條與印章不屬於某張紙的加總。"""
    sheets: dict[int, list[int]] = {}
    for at, line in enumerate(lines):
        if not line.get("note") and not line.get("upward") and line.get("stamp") != "text":
            sheets.setdefault(line.get("sheet") or 1, []).append(at)
    parts = [places for _, places in sorted(sheets.items())]
    return [finding for places in parts for finding in of_sheet(lines, places)] + between(lines, parts)
