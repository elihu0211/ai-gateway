"""電子發票 QR Code 的解析。位元組格式由財政部規格固定。"""
from __future__ import annotations

import base64
import binascii
import re
from collections.abc import Sequence
from decimal import Decimal, InvalidOperation
from typing import NamedTuple

Box = list[int]

_HEAD = re.compile(rb"^([A-Z]{2}\d{8})(\d{7})(.{4})([0-9A-Fa-f]{8})([0-9A-Fa-f]{8})(\d{8})(\d{8})(.{24})(.*)$", re.S)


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
