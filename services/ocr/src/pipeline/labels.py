"""呼叫端指名的標籤是否就是頁面上讀到的那個。"""
from __future__ import annotations

import difflib
import re
import unicodedata
from collections.abc import Callable


def bare(text: object) -> str:
    """一個標籤兩種寫法的共同部分。"""
    return re.sub(r"[\s:*/()]", "", unicodedata.normalize("NFKC", str(text))).casefold()


# 從最確定到最寬鬆，要求的標籤能對應頁面上標籤的方式；兩者皆經 bare()
def equal(asked: str, read: str) -> bool:
    return asked == read


def contained(asked: str, read: str) -> bool:
    return min(len(asked), len(read)) >= 2 and (asked in read or read in asked)


def alike(asked: str, read: str) -> bool:
    """四字中讀錯一字。"""
    matcher = difflib.SequenceMatcher(None, asked, read)
    return min(len(asked), len(read)) >= 3 and matcher.real_quick_ratio() >= 0.75 and matcher.ratio() >= 0.75


WAYS: tuple[Callable[[str, str], bool], ...] = (equal, contained, alike)
