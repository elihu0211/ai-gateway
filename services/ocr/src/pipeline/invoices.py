"""從發票與收據讀出固定欄位與品項。只用規則與標準函式庫，不用模型。

兩個來源：電子發票證明聯左右兩個 QR Code 的位元組（財政部《電子發票證明聯一維及二維條碼規格說明》1.9 版），與辨識出的行。
兩者都有而不一致時取條碼的值並標記覆核。沒有的值給 None，不推論。條碼原文不回傳：營業人自行使用區與加密驗證資訊不是欄位。
"""
from __future__ import annotations

import base64
import binascii
import math
import re
import statistics
from collections.abc import Callable, Mapping, Sequence
from decimal import Decimal, InvalidOperation
from typing import Any, NamedTuple

from pipeline import checks

Line = Mapping[str, Any]  # text, bbox；另可有 polygon, plain, status, contradicted, confidence, sheet, note, stamp
Box = list[int]
Registered = Callable[[str], "dict[str, str] | None"]  # 統一編號 -> 登記名

LOW_CONFIDENCE = 0.5  # 與 aigw.document 相同

# 值得去解 QR Code 的頁面。寬鬆：漏解比多花幾毫秒糟
_HINT = re.compile("發票|收據|隨機碼|賣方")
_NAMES = (("tw_einvoice", re.compile("電子發票")), ("tw_uniform_invoice", re.compile("統一發票")),
          ("receipt", re.compile("收據|收執聯")))

_HEAD = re.compile(rb"^([A-Z]{2}\d{8})(\d{7})(.{4})([0-9A-Fa-f]{8})([0-9A-Fa-f]{8})(\d{8})(\d{8})(.{24})(.*)$", re.S)

_PERIOD = re.compile(r"\d{2,4}\s*年\s*\d{1,2}\s*[-~～至]\s*\d{1,2}\s*月(?:份)?")  # 發票期別，不是日期
_STAMP = re.compile("專用章")
_NUMBER = re.compile(r"(?<![A-Z])([A-Z]{2})[-－]?(\d{8})(?!\d)")
_TAX_ID = re.compile(r"(?<!\d)(\d{8})(?!\d)")
_SELLER_ID = re.compile("賣方|營業人統(?:一編號|編)")
_BUYER_ID = re.compile("買方|買受人")
_PLAIN_ID = re.compile("統一編號|統編")
_BUYER_NAME = re.compile("(?:買受人|發票抬頭|抬頭)[:：]?")
_SELLER_NAME = re.compile("(?:營業人名稱|賣方名稱|商店名稱|店名)[:：]?")
_COMPANY = re.compile("(?:公司|商行|企業社|超商|商店|書局|藥局|診所|餐廳|[行社坊店館])$")
_NET = re.compile("銷售額合計|應稅銷售額|未稅(?:金額|合計)?|銷售額|小計")
_SLIP_NET = re.compile("銷售額合計|應稅銷售額|未稅(?:金額|合計)?|銷售額")  # 小單的「小計」是含稅的
_TAX = re.compile("營業稅額?|稅額")
_TOTALS = tuple(re.compile(p) for p in ("總計", "總金額|總額|應[收付繳]金額|實[收付]金額", "(?<!銷售額)(?<!未稅)合計"))
# 收銀機統一發票與紙本電子發票：辨識常漏掉「總計」那一行，改由下面幾個印法認總額與賣方
_SLIP = re.compile("收銀機|紙本電子發票")
_SLIP_TOTALS = tuple(re.compile(p) for p in ("小計", r"^金額(?=[:：$]|NT|\d)", "實收"))
_LETTERS = re.compile(r"[A-Z]{2}")
_DIGITS = re.compile(r"\d{8}")
_NO = re.compile(r"^NO[.:]*(\d{8})$")
_TIMES = re.compile(r"^\$?(\d+(?:\.\d+)?)[xX×*＊](\d+(?:\.\d+)?)(?:\$?(-?[\d,]+(?:\.\d+)?)(?:TX|T)?)?$")
# 收銀機明細的金額帶課稅別：「$72TX」「20T」，前面可能是品名或數量
_PRICED = re.compile(r"^(?P<lead>.*?)\s*\$?\s?(?P<amount>-?\d[\d,]*(?:\.\d+)?)\s?(?:TX|T)$")
_COUNT = re.compile(r"^[xX×*＊]\s?(\d+)$")
_BARCODE = re.compile(r"^[\d\s-]{8,}$")
_HEADING = re.compile("電子發票證明")
_NOT_A_NAME = re.compile("發票|收執|證明|清單")
_REGISTER = re.compile("收銀機")
_WRAPPED = re.compile(r"^(?:.{0,3}分公司|(?:股份)?有?限公司|公司)$")  # 公司名稱折到下一行的後半
_HEADS = {"description": re.compile("品名|品項|摘要|項目|名稱"), "quantity": re.compile("數量"),
          "unit_price": re.compile("單價"), "amount": re.compile("金額|小計")}


class Code(NamedTuple):
    """一個 QR Code：解出的位元組與它在原頁上的框。"""

    data: bytes
    bbox: Box


class Item(NamedTuple):
    description: str | None
    quantity: Decimal | None
    unit_price: Decimal | None
    amount: Decimal | None


class Einvoice(NamedTuple):
    """條碼上寫的內容。不代表發票是真的：加密驗證資訊要賣方的金鑰才能驗。"""

    number: str
    date: str | None
    net: Decimal | None
    total: Decimal | None
    buyer: str | None
    seller: str
    items: tuple[Item, ...]
    complete: bool  # 條碼記下了這張發票的全部品項
    listed: int | None  # 這張發票的品項總筆數
    bbox: Box


def looks_like(lines: Sequence[Line]) -> bool:
    """這一頁是否可能有發票或收據，值得讀原始影像找條碼。"""
    return any(_HINT.search(checks._written(line)) for line in lines)


def valid_tax_id(number: str) -> bool:
    """營利事業統一編號檢查碼（財政部財政資訊中心）：各位乘權數後十位與個位相加，總和能被 5 整除；第 7 碼是 7 時，
    該位取 1 或 0 任一符合即可。"""
    if not re.fullmatch(r"\d{8}", number):
        return False
    total = sum(sum(divmod(int(digit) * weight, 10)) for digit, weight in zip(number, (1, 2, 1, 2, 1, 2, 4, 1)))
    return total % 5 == 0 or (number[6] == "7" and (total - 9) % 5 == 0)


def _decimal(text: str) -> Decimal | None:
    try:
        value = Decimal(text.strip().replace(",", ""))
    except InvalidOperation:
        return None
    return value if value.is_finite() else None


def _iso(minguo: str) -> str | None:
    year, month, day = int(minguo[:3]) + 1911, int(minguo[3:5]), int(minguo[5:])
    return f"{year}-{month:02d}-{day:02d}" if 1 <= month <= 12 and 1 <= day <= 31 else None


def _items_of(payload: bytes, encoding: str, recorded: int) -> list[Item]:
    """品名:數量:單價 重複 `recorded` 次，其後的補充說明不讀。解不開時給空清單。"""
    try:
        if encoding == "2":  # 整段品項先編成 UTF-8 再 Base64，可從任意處切到右方條碼
            text = base64.b64decode(payload.strip(), validate=True).decode("utf-8")
        else:
            text = payload.decode("big5" if encoding == "0" else "utf-8")
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return []
    parts = text.removeprefix(":").split(":")
    items = []
    for at in range(0, 3 * recorded, 3):
        if len(parts) < at + 3:
            break
        quantity, price = _decimal(parts[at + 1]), _decimal(parts[at + 2])
        total = None if quantity is None or price is None else quantity * price
        items.append(Item(parts[at].strip() or None, quantity, price, total))
    return items


def parse_codes(codes: Sequence[Code]) -> list[Einvoice]:
    """左方條碼各是一張發票；右方條碼（以 ** 開頭）接在它右邊最近的那張後面。其他 QR Code 略過。"""
    lefts = [(code, found) for code in codes if (found := _HEAD.match(code.data))]
    rights = [code for code in codes if code.data.startswith(b"**")]
    invoices = []
    for code, found in lefts:
        number, date, _, net, total, buyer, seller, _, rest = found.groups()
        height = max(1, code.bbox[3] - code.bbox[1])
        beside = [other for other in rights if other.bbox[0] >= code.bbox[0]
                  and abs(other.bbox[1] - code.bbox[1]) < height]
        right = min(beside, key=lambda other: other.bbox[0], default=None)
        payload = rest + (right.data[2:] if right else b"")
        items: list[Item] = []
        count = None
        # :自行使用區:條碼記載筆數:總筆數:編碼:[境外電商另有銷售額與總計額]品項
        parts = payload.split(b":", 5)
        net_value, total_value = Decimal(int(net, 16)), Decimal(int(total, 16))
        if len(parts) == 6 and parts[2].strip().isdigit() and parts[3].strip().isdigit():
            recorded, count, encoding = int(parts[2]), int(parts[3]), parts[4].strip().decode("ascii", "replace")
            body = parts[5]
            if encoding == "3":  # 境外電商：整數 8 碼與小數 2 碼，皆十六進位
                foreign = body.split(b":", 2)
                if len(foreign) == 3 and all(re.fullmatch(rb"[0-9A-Fa-f]{10}", value) for value in foreign[:2]):
                    net_value, total_value = (Decimal(int(v[:8], 16)) + Decimal(int(v[8:], 16)) / 100
                                              for v in foreign[:2])
                    body = foreign[2]
                encoding = "1"
            if encoding in ("0", "1", "2"):
                items = _items_of(body, encoding, recorded)
        invoices.append(Einvoice(
            number.decode(), _iso(date.decode()), net_value or None, total_value or None,
            None if buyer == b"00000000" else buyer.decode(), seller.decode(),
            tuple(items), count is not None and len(items) == count, count, list(code.bbox)))
    return invoices


# --- 頁面上的行 -------------------------------------------------------------------------------------------------------

def _doubtful(line: Line) -> bool:
    confidence = line.get("confidence")
    return (line.get("status") == "review" or "contradicted" in line or line.get("stamp") == "over"
            or bool(line.get("cut_off")) or confidence is not None and confidence < LOW_CONFIDENCE)


class Value(NamedTuple):
    value: Any
    at: tuple[int, ...]  # 讀到它的行


def _right_of(lines: Sequence[Line], places: Sequence[int], at: int) -> list[int]:
    found = [other for other in places if other != at and lines[other]["bbox"][0] >= lines[at]["bbox"][2] - 2
             and checks._same_row(lines[at], lines[other])]
    return sorted(found, key=lambda other: lines[other]["bbox"][0])


def _labelled(lines: Sequence[Line], places: Sequence[int], label: re.Pattern[str],
              value: re.Pattern[str]) -> Value | None:
    """標籤後面的值：同一行其後，或右側最近的一行。"""
    for at in places:
        text = checks._written(lines[at])
        named = label.search(text)
        if not named:
            continue
        found = value.search(text, named.end())
        if found:
            return Value(found[1] if found.groups() else found[0], (at,))
        for other in _right_of(lines, places, at)[:1]:
            found = value.search(checks._written(lines[other]))
            if found:
                return Value(found[1] if found.groups() else found[0], (at, other))
    return None


def _first(lines: Sequence[Line], places: Sequence[int], pattern: re.Pattern[str]) -> tuple[re.Match[str], int] | None:
    for at in places:
        found = pattern.search(checks._written(lines[at]))
        if found:
            return found, at
    return None


def _track_number(lines: Sequence[Line], places: Sequence[int], slip: bool) -> Value | None:
    """字軌號碼。小單的字軌字母與數字常被找成左右兩行。"""
    found = _first(lines, places, _NUMBER)
    if found:
        return Value(found[0][1] + found[0][2], (found[1],))
    for at in places if slip else ():
        if _LETTERS.fullmatch(checks._written(lines[at])):
            for other in _right_of(lines, places, at)[:1]:
                if _DIGITS.fullmatch(checks._written(lines[other])):
                    return Value(checks._written(lines[at]) + checks._written(lines[other]), (at, other))
    return None


def _date(lines: Sequence[Line], places: Sequence[int]) -> Value | None:
    named = sorted(places, key=lambda at: "日期" not in checks._written(lines[at]))
    for at in named:
        days = checks.dates(_PERIOD.sub(" ", checks._text(lines[at])))
        if len(days) == 1:
            year, month, day = days.pop()
            return Value(f"{year}-{month:02d}-{day:02d}", (at,))
    return None


def _amount(lines: Sequence[Line], places: Sequence[int], *labels: re.Pattern[str]) -> Value | None:
    """依標籤的優先順序找金額；同一標籤有幾個不同的值時不猜。"""
    for label in labels:
        found = checks._amounts(lines, places, label)
        if found:
            last = found[-1]
            return Value(last.value, last.lines) if len({part.value for part in found}) == 1 else None
    return None


def _name(lines: Sequence[Line], places: Sequence[int], label: re.Pattern[str]) -> Value | None:
    return _labelled(lines, places, label, re.compile(r"[^:：].+"))


def _shop(lines: Sequence[Line], places: Sequence[int]) -> Value | None:
    """收據與電子發票的抬頭：上半部第一個像商號的行。"""
    bottom = max((lines[at]["bbox"][3] for at in places), default=0)
    for at in sorted(places, key=lambda at: lines[at]["bbox"][1]):
        text = checks._written(lines[at])
        if lines[at]["bbox"][1] > bottom / 2:
            break
        if 2 <= len(text) <= 30 and _COMPANY.search(text) and not _BUYER_NAME.search(text):
            return Value(lines[at].get("plain", lines[at]["text"]).strip(), (at,))
    return None


def _wrapped(lines: Sequence[Line], places: Sequence[int], at: int, step: int) -> tuple[str, tuple[int, ...]]:
    """折成兩行的公司名稱。step 1：`at` 是前半；-1：`at` 是後半。"""
    ordered = sorted(places, key=lambda other: lines[other]["bbox"][1])
    other = ordered.index(at) + step
    pair = [at]
    if 0 <= other < len(ordered):
        tail = ordered[other] if step > 0 else at
        if _WRAPPED.match(checks._written(lines[tail])):
            pair = sorted([at, ordered[other]], key=lambda one: lines[one]["bbox"][1])
    return "".join(lines[one].get("plain", lines[one]["text"]).strip() for one in pair), tuple(pair)


def _above_heading(lines: Sequence[Line], places: Sequence[int]) -> Value | None:
    """電子發票證明聯最上面是營業人的名稱或標誌：取緊貼在標題上方的那一行。"""
    headings = [at for at in places if _HEADING.search(checks._written(lines[at]))]
    if not headings:
        return None
    # 只認最上面那一個：頁尾的「退貨憑電子發票證明聯正本辦理」上方是門市代號，不是營業人
    anchor = min(headings, key=lambda at: lines[at]["bbox"][1])
    top = lines[anchor]["bbox"][1]
    height = lines[anchor]["bbox"][3] - top
    over = {at: name for at in places if 0 < top - lines[at]["bbox"][1] <= 3 * height
            and (name := _readable(lines[at]))}
    if not over:
        return None
    nearest = max(over, key=lambda at: lines[at]["bbox"][1])
    if over[nearest] != lines[nearest].get("plain", lines[nearest]["text"]).strip():
        return Value(over[nearest], (nearest,))
    return Value(*_wrapped(lines, places, nearest, -1))


def _readable(line: Line) -> str | None:
    """這一行可當名稱的文字。仲裁選中的讀法只剩一個字時（圖形標誌常這樣），改用另一個辨識器讀到的。"""
    other = (reading["text"] for reading in line.get("readings", {}).values())
    for text in (line.get("plain", line["text"]), *other):
        text = text.strip()
        if len(text) >= 2 and not re.fullmatch(r"[\d\W]+", text) and not _NOT_A_NAME.search(text):
            return text
    return None


def _company(lines: Sequence[Line], places: Sequence[int]) -> Value | None:
    """收銀機統一發票把營業人印在字軌號碼下方。"""
    bottom = max((lines[at]["bbox"][3] for at in places), default=0)
    for at in sorted(places, key=lambda at: lines[at]["bbox"][1]):
        text = checks._written(lines[at])
        if lines[at]["bbox"][1] > bottom / 2:
            break
        if 4 <= len(text) <= 30 and text.endswith("公司") and not _BUYER_NAME.search(text):
            return Value(*_wrapped(lines, places, at, 1))
    return None


def _stamp_block(lines: Sequence[Line], places: Sequence[int]) -> list[int]:
    """統一發票專用章的範圍：印著「專用章」那行下方、左右與它重疊的幾行。章裡的名稱與統一編號是賣方的。"""
    for anchor in places:
        if not _STAMP.search(checks._written(lines[anchor])):
            continue
        left, top, right, bottom = lines[anchor]["bbox"]
        return [at for at in places if at != anchor and 0 <= lines[at]["bbox"][1] - top <= 8 * (bottom - top)
                and lines[at]["bbox"][0] < right and lines[at]["bbox"][2] > left]
    return []


def _named(lines: Sequence[Line], places: Sequence[int]) -> Value | None:
    for at in places:
        if _COMPANY.search(checks._written(lines[at])):
            return Value(lines[at].get("plain", lines[at]["text"]).strip(), (at,))
    return None


def _cell(lines: Sequence[Line], places: Sequence[int], row: int, column: Sequence[int]) -> int | None:
    found = [at for at in column if at in places and at != row and checks._same_row(lines[row], lines[at])]
    return min(found, key=lambda at: abs(lines[at]["bbox"][0] - lines[row]["bbox"][0])) if found else None


def _money(text: str) -> Decimal | None:
    return checks.amount(re.sub(r"(?:TX|T)$", "", text))


def _table_items(lines: Sequence[Line], places: Sequence[int]) -> list[tuple[Item, tuple[int, ...]]]:
    """有欄標題的品項表：品名、數量、單價、金額。"""
    heads = {name: [at for at in places if pattern.search(checks._written(lines[at]))
                    and len(checks._written(lines[at])) <= 8] for name, pattern in _HEADS.items()}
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
                and any(p.search(checks._written(lines[at])) for p in (*_TOTALS, _NET, _TAX))]
        items = []
        for at in column("amount"):
            total = _money(checks._written(lines[at]))
            if total is None or ends and lines[at]["bbox"][1] >= min(ends) - 2:
                continue
            used = [at]
            cells: dict[str, Any] = {"description": None, "quantity": None, "unit_price": None}
            for name, below in columns.items():
                other = _cell(lines, places, at, below)
                if other is None or other in used or lines[other]["bbox"][0] >= lines[at]["bbox"][0]:
                    continue
                written = checks._written(lines[other])
                cells[name] = lines[other]["text"].strip() if name == "description" else _money(written)
                used.append(other)
            items.append((Item(cells["description"], cells["quantity"], cells["unit_price"], total), tuple(used)))
        if items:
            return items
    return []


def _receipt_items(lines: Sequence[Line], places: Sequence[int]) -> list[tuple[Item, tuple[int, ...]]]:
    """沒有欄標題的明細：左邊品名，中間「單價 x 數量」，右邊金額；或金額帶課稅別，品名在同一行、左側或上一列。"""
    order = sorted(places, key=lambda at: (lines[at]["bbox"][1], lines[at]["bbox"][0]))
    ends = min((lines[at]["bbox"][1] for at in places
                if any(p.search(checks._written(lines[at])) for p in (*_TOTALS, _NET, _TAX))), default=None)
    taken: set[int] = set()
    items = []

    def left_of(at: int) -> list[int]:
        return sorted((other for other in places if other != at and other not in taken
                       and lines[other]["bbox"][2] <= lines[at]["bbox"][0] + 2
                       and checks._same_row(lines[at], lines[other])), key=lambda other: lines[other]["bbox"][0])

    def above(at: int) -> list[int]:  # 上一列的品名；條碼號與別的金額不是
        left, top, right, bottom = lines[at]["bbox"]
        found = [other for other in places if other not in taken and other != at
                 and 0 < top - lines[other]["bbox"][1] <= 2.5 * (bottom - top) and lines[other]["bbox"][0] <= right
                 and not checks._same_row(lines[at], lines[other])
                 and not _BARCODE.match(lines[other]["text"].strip())
                 and not _PRICED.match(lines[other]["text"].strip())]
        return [max(found, key=lambda other: lines[other]["bbox"][1])] if found else []

    # 有「x 數量」的行先認，旁邊的金額才不會自己成為一項
    for at in sorted(order, key=lambda at: not _TIMES.match(checks._written(lines[at]))):
        if at in taken:
            continue
        times = _TIMES.match(checks._written(lines[at]))
        priced = _PRICED.match(lines[at]["text"].strip())
        if not times and (not priced or ends is not None and lines[at]["bbox"][1] >= ends - 2):
            continue
        used = [at]
        quantity = price = total = None
        name = ""
        if times:
            price, quantity = Decimal(times[1]), Decimal(times[2])
            total = _money(times[3]) if times[3] else None
            if total is None:
                for other in _right_of(lines, places, at)[:1]:
                    total = _money(checks._written(lines[other]))
                    used.append(other)
        elif priced:
            total, name = _money(priced["amount"]), priced["lead"].strip()
            count = _COUNT.match(name)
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
                    "review": any(_doubtful(self.lines[at]) for at in text.at)}
        same = text is not None and text.value == code
        field = {"value": plain(code), "source": "qr", "bbox": self.box(text.at) if text and same else code_box,
                 "review": False}
        if text is not None and not same:
            self.warn("qr_text_differ", field)
        return field


def _one(lines: Sequence[Line], shown: Sequence[Box], places: Sequence[int], code: Einvoice | None,
         code_box: Box | None, registered: Registered | None) -> dict[str, Any] | None:
    written = [checks._written(lines[at]) for at in places]
    kind = next((name for name, pattern in _NAMES if any(pattern.search(text) for text in written)), None)
    slip = any(_SLIP.search(text) for text in written)
    total = _amount(lines, places, *_TOTALS)
    stand_in = slip and total is None
    if stand_in:
        total = _amount(lines, places, *_SLIP_TOTALS)
    number = _track_number(lines, places, slip)
    if code:
        kind = "tw_einvoice"
    elif kind is None or total is None and not (slip and number):
        return None
    build = _Builder(lines, shown)
    bare = {"tw_uniform_invoice": True}.get(kind, False)

    stamp = _stamp_block(lines, places)
    outside = [at for at in places if at not in stamp]
    seller_id = _labelled(lines, outside, _SELLER_ID, _TAX_ID) or _labelled(lines, stamp, _PLAIN_ID, _TAX_ID)
    buyer_id = _labelled(lines, outside, _BUYER_ID, _TAX_ID)
    plain_id = _labelled(lines, outside, _PLAIN_ID, _TAX_ID)
    # 章外沒指明哪一方的「統一編號」：統一發票上是買受人的欄位（要印有買受人才算），收據與電子發票是開立者的
    if plain_id and plain_id not in (seller_id, buyer_id):
        if not bare:
            seller_id = seller_id or plain_id
        elif any(_BUYER_ID.search(checks._written(lines[at])) for at in outside):
            buyer_id = buyer_id or plain_id
    if slip and seller_id is None:  # 「NO.」後面也可能是流水號，只收檢查碼相符的
        seller_id = next((Value(found[1], (at,)) for at in outside
                          if (found := _NO.match(checks._written(lines[at]))) and valid_tax_id(found[1])), None)
    name = _name(lines, places, _SELLER_NAME) or _named(lines, stamp)
    guessed = None  # 只憑版面位置認出的名稱（標誌、抬頭、字軌下方的公司行），一律請人覆核
    if name is None and any(_REGISTER.search(text) for text in written):
        guessed = _company(lines, places)
    elif name is None and kind == "tw_einvoice":
        guessed = _above_heading(lines, places)
    name = name or guessed
    if name is None and not bare:
        name = _shop(lines, places)

    out: dict[str, Any] = {
        "kind": kind,
        "number": build.field(number, code.number if code else None, code_box),
        "date": build.field(_date(lines, places), code.date if code else None, code_box),
        "seller": {"name": build.field(name),
                   "tax_id": build.field(seller_id, code.seller if code else None, code_box)},
        "buyer": {"name": build.field(_name(lines, places, _BUYER_NAME)),
                  "tax_id": build.field(buyer_id, code.buyer if code else None, code_box)},
        "net_amount": build.field(_amount(lines, places, _SLIP_NET if slip else _NET), code.net if code else None, code_box),
        "tax_amount": build.field(_amount(lines, places, _TAX)),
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

    read = _table_items(lines, places) or _receipt_items(lines, places)
    items = [{"description": item.description, "quantity": _number(item.quantity),
              "unit_price": _number(item.unit_price), "amount": _number(item.amount), "source": "text",
              "review": item.description is None or any(_doubtful(lines[at]) for at in at_lines)}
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


def _upright(box: Sequence[int], turn: int, width: int, height: int) -> Box:
    """原頁上的框 -> 逆時針轉 `turn` 度、文字正立的頁面上的框。"""
    x0, y0, x1, y1 = box
    if turn == 90:
        return [y0, width - x1, y1, width - x0]
    if turn == 180:
        return [width - x1, height - y1, width - x0, height - y0]
    if turn == 270:
        return [height - y1, x0, height - y0, x1]
    return [x0, y0, x1, y1]


def _slope(lines: Sequence[Line], turn: int) -> float:
    """頁面轉正後，一行字每往右一點往下多少：長行的長邊斜率取中位數。"""
    slopes = []
    for line in lines:
        polygon = line.get("polygon")
        if not polygon:
            continue
        points = [_upright([x, y, x, y], turn, 0, 0)[:2] for x, y in polygon]
        edges = [(b[0] - a[0], b[1] - a[1]) for a, b in zip(points, points[1:] + points[:1])]
        across, down = max(edges, key=lambda edge: abs(edge[0]))
        height = min(math.hypot(*edge) for edge in edges)
        if abs(across) > 3 * height and abs(down) < abs(across) / 4:
            slopes.append(down / across)
    return statistics.median(slopes) if slopes else 0.0


def _level(box: Box, slope: float) -> Box:
    drop = round(slope * (box[0] + box[2]) / 2)
    return [box[0], box[1] - drop, box[2], box[3] - drop]


def of_page(lines: Sequence[Line], codes: Sequence[Code] = (), turn: int = 0,
            size: tuple[int, int] = (0, 0),
            registered: Registered | None = None) -> list[dict[str, Any]]:
    """一頁上的每張發票或收據。`turn`：頁面轉正要逆時針轉的度數；回應的框一律是原頁座標。"""
    width, height = size
    shown = [list(line["bbox"]) for line in lines]
    slope = _slope(lines, turn)  # 歪著拍的頁面：把各行扳平，同一列才對得起來
    read = [{**line, "bbox": _level(_upright(line["bbox"], turn, width, height), slope)} for line in lines]
    parsed = [(einvoice, _level(_upright(einvoice.bbox, turn, width, height), slope))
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
        found = _one(read, shown, stamped, einvoice, None if n is None else original[n], registered)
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
