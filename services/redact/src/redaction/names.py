"""The names and the addresses that no rule can know, asked of Apple's on-device model.

The model is reached through the helper find_names.swift, which scripts/setup.sh compiles. It runs on this Mac and
nothing is written to disk or logged. It is not there on every Mac (an older macOS, Apple Intelligence off) and it
may refuse a text, so the answer says whether all of the text was looked at.
"""
from __future__ import annotations

import json
import subprocess
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

from redaction.detect import is_label

# under var/, which every version ignores: going back to one without this file leaves the checkout clean for update.sh
HELPER = Path(__file__).resolve().parents[4] / "var" / "find-names-native"
PIECE = 1500  # characters of one question; the model has a context of 8192 tokens, the answer included
TIMEOUT = 60  # seconds for one question
LONGEST = 40  # a "name" longer than this is a sentence the model copied
LONGEST_ADDRESS = 80
SHORTEST_ADDRESS = 5


@dataclass(frozen=True)
class Looked:
    found: tuple[str, ...]  # as the model copied them from the text; never logged
    complete: bool  # every piece of the text was answered


def pieces(text: str, size: int = PIECE) -> Iterator[str]:
    """The text in runs of whole lines of at most `size` characters; a longer line is cut."""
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
    """One character would be painted wherever it stands (王), a number is not a name, and neither is the heading
    of a form (負責人)."""
    return 2 <= len(name) <= LONGEST and any(c.isalpha() for c in name) and not is_label(name)


def usable_address(address: str) -> bool:
    """A copied sentence is not an address, and neither is the number of a document (府環字第1150012345號). Whether it
    has a number is seen on the page (plan.py), where the rest of it may stand on the next line."""
    return (SHORTEST_ADDRESS <= len(address) <= LONGEST_ADDRESS and "字第" not in address
            and any(c.isalpha() for c in address))


def without_label(address: str) -> str:
    """The model may copy the heading as well: 地址：花蓮縣..."""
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
            complete = False  # nothing of the error is kept: it may quote the page
    return Looked(tuple(found), complete)
