"""解析一個 PDF 的程序。由 aigw/pdf.py 啟動，原因見該檔。

它匯入所需模組、把自己關進沙箱，之後才讀檔案：讀啟動時給的路徑，或讀標準輸入。它對每一行 JSON 回一行
JSON，頁面的像素接在宣告它的那一行之後。

    python -I -B pdfchild.py PID_OF_THE_PARENT [FILE]
"""
from __future__ import annotations

import ctypes
import importlib
import json
import os
import sys
import threading
import time
from typing import Any, BinaryIO

import pypdfium2

importlib.import_module("PIL.Image")  # 把頁面變成影像的部分：現在就載入，此時還能讀任何東西


def close_the_sandbox(file: str | None = None) -> None:
    """從這裡起，本程序能讀系統、系統字型、自己的 Python 與 `file`，這台 Mac 上的其他東西一概不行：沒有其他
    檔案、沒有網路、沒有其他程式、不能向其他程序傳話。沒有回頭路。"""
    folders = ["/System", "/usr/lib", "/usr/share", "/Library/Fonts", os.path.expanduser("~/Library/Fonts"),
               sys.prefix, sys.base_prefix]
    readable = [("subpath", folder) for folder in folders] + ([("literal", file)] if file else [])
    rules = " ".join(f"({how} {json.dumps(os.path.realpath(path), ensure_ascii=False)})" for how, path in readable)
    # process-info 必須指名拒絕，"deny default" 不會擋它：它會交出本使用者其他每個程序的環境變數，而閘道的
    # 環境變數裡有它的金鑰。沒有任何規則允許 sysctl-read
    profile = f"(version 1)(deny default)(deny process-info*)(allow file-read-metadata)(allow file-read* {rules})"
    error = ctypes.c_char_p()
    # Apple 說 sandbox_init 已棄用，卻沒有指出程式還能用什麼方式對自己做這件事
    if ctypes.CDLL(None).sandbox_init(profile.encode(), ctypes.c_uint64(0), ctypes.byref(error)):
        raise OSError(f"sandbox_init: {(error.value or b'').decode(errors='replace')}")


def _leave_with(parent: int) -> None:
    """worker 被終止的解析器也必須結束，即使正卡在一頁永遠跑不完的頁面中。"""
    while os.getppid() == parent:
        time.sleep(1)
    os._exit(1)


def _send(out: BinaryIO, answer: dict[str, Any], data: bytes = b"") -> None:
    out.write(json.dumps(answer).encode() + b"\n")
    out.write(data)
    out.flush()


def main() -> None:
    threading.Thread(target=_leave_with, args=(int(sys.argv[1]),), daemon=True).start()
    file = os.path.realpath(sys.argv[2]) if len(sys.argv) > 2 else None
    requests, answers = sys.stdin.buffer, os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)  # 函式庫印出的任何東西都不能夾進回應之間
    try:
        close_the_sandbox(file)
    except OSError as error:
        _send(answers, {"broken": str(error)})
        return
    source = file or requests.read(int(requests.readline()))
    try:
        document = pypdfium2.PdfDocument(source)
        count = len(document)
        document.init_forms()  # 少了這行，PDF 表單中已填入的欄位不會畫出來
    except Exception as error:  # 只記錯誤種類：錯誤訊息可能引用檔案內容
        _send(answers, {"refused": type(error).__name__})
        return
    _send(answers, {"count": count})
    for line in requests:
        asked = json.loads(line)
        try:
            if "scale" in asked:
                image = document[asked["page"]].render(scale=asked["scale"]).to_pil().convert("RGB")
                _send(answers, {"width": image.width, "height": image.height}, image.tobytes())
            else:
                # 不用 document[page].get_size()：它會先解開頁面的全部內容，而 1 KB 的檔案
                # 可能解開成數百 MB
                width, height = document.get_page_size(asked["page"])
                _send(answers, {"width": width, "height": height})
        except Exception as error:
            _send(answers, {"refused": type(error).__name__})


if __name__ == "__main__":
    main()
