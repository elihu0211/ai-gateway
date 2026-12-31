"""規則無法得知的姓名與地址，詢問 Apple 裝置端模型。

透過輔助程式 find_names.swift 呼叫模型，由 scripts/setup.sh 編譯。它在這台 Mac 上執行，不寫任何東西到磁碟或
紀錄。並非每台 Mac 都有（較舊的 macOS、Apple Intelligence 關閉），也可能拒絕某段文字，所以回應會說明是否
看過全部文字。
"""
from __future__ import annotations

import json
import subprocess
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

from redaction.detect import is_label

# 放在 var/ 下，每個版本都忽略它：退回沒有本檔的版本時，工作目錄對 update.sh 而言仍是乾淨的
HELPER = Path(__file__).resolve().parents[4] / "var" / "find-names-native"
PIECE = 1500  # 單次提問的字元數；模型的上下文為 8192 token（含回答）
TIMEOUT = 60  # 單次提問的秒數
LONGEST = 40  # 長度超過此值的「姓名」是模型抄下的句子
LONGEST_ADDRESS = 80
SHORTEST_ADDRESS = 5


@dataclass(frozen=True)
class Looked:
    found: tuple[str, ...]  # 模型從文字抄下的原樣；絕不記錄
    complete: bool  # 每段文字都得到回答


def pieces(text: str, size: int = PIECE) -> Iterator[str]:
    """把文字切成整行組成、每段最多 `size` 字元的區段；更長的行直接切斷。"""
    piece = ""
    for line in text.split("\n"):
        while len(line) > size:
            if piece:
                yield piece
                piece = ""
            yield line[:size]
            line = line[size:]
        if piece and len(piece) + 1 + len(line) > size:
            yield piece
            piece = ""
        piece = f"{piece}\n{line}" if piece else line
    if piece.strip():
        yield piece


def usable(name: str) -> bool:
    """單一字元會在所有出現處都被塗掉（王）；數字不是姓名，表單標題（負責人）也不是。"""
    return 2 <= len(name) <= LONGEST and any(c.isalpha() for c in name) and not is_label(name)


def usable_address(address: str) -> bool:
    """抄下的句子不是地址，公文字號（府環字第1150012345號）也不是。是否含數字要在頁面上看（plan.py），
    其餘部分可能在下一行。"""
    return (SHORTEST_ADDRESS <= len(address) <= LONGEST_ADDRESS and "字第" not in address
            and any(c.isalpha() for c in address))


def without_label(address: str) -> str:
    """模型也可能連標題一起抄：地址：花蓮縣..."""
    head, mark, rest = address.replace("：", ":", 1).partition(":")
    return rest.strip() if mark and is_label(head) else address


def find_names(text: str, helper: Path = HELPER, timeout: float = TIMEOUT) -> Looked:
    return _ask(text, [str(helper)], "names", usable, timeout)


def find_addresses(text: str, helper: Path = HELPER, timeout: float = TIMEOUT) -> Looked:
    looked = _ask(text, [str(helper), "address"], "addresses", bool, timeout)
    found = dict.fromkeys(address for address in map(without_label, looked.found) if usable_address(address))
    return Looked(tuple(found), looked.complete)


def _ask(text: str, command: list[str], key: str, wanted: Callable[[str], bool], timeout: float) -> Looked:
    found: dict[str, None] = {}
    complete = True
    for piece in pieces(text):
        try:
            done = subprocess.run(command, input=piece.encode(), capture_output=True, timeout=timeout,
                                  check=True)
            answer = json.loads(done.stdout)
            found |= {name: None for name in map(str.strip, map(str, answer[key])) if wanted(name)}
        except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
            complete = False  # 不保留錯誤的任何內容：它可能引用頁面
    return Looked(tuple(found), complete)
