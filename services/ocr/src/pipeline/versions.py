"""某次讀取用了哪些權重：每個模型以其載入檔案的 SHA-256 開頭命名。僅用標準函式庫。

雜湊不需要發行表格且不會指錯：services/ocr/fetch.sh 下載的檔案給出那裡寫的雜湊，自有權重給出自己的。
"""
from __future__ import annotations

import hashlib
from pathlib import Path


def version_of(weights: Path) -> str | None:
    """ "sha256:" 加 12 個十六進位數字，檔案無法讀取時為 None：沒有版本勝過錯的版本。"""
    try:
        with weights.open("rb") as file:
            return "sha256:" + hashlib.file_digest(file, "sha256").hexdigest()[:12]
    except OSError:
        return None
