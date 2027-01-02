"""營利事業統一編號檢查碼。"""
from __future__ import annotations

import re


def valid_tax_id(number: str) -> bool:
    """營利事業統一編號檢查碼（財政部財政資訊中心）：各位乘權數後十位與個位相加，總和能被 5 整除；第 7 碼是 7 時，
    該位取 1 或 0 任一符合即可。"""
    if not re.fullmatch(r"\d{8}", number):
        return False
    total = sum(sum(divmod(int(digit) * weight, 10)) for digit, weight in zip(number, (1, 2, 1, 2, 1, 2, 4, 1)))
    return total % 5 == 0 or (number[6] == "7" and (total - 9) % 5 == 0)
