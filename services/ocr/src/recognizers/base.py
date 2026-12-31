"""兩個辨識器回傳的內容。不含模型，使裁定器可單獨測試。"""
from __future__ import annotations

from dataclasses import dataclass

from hanzidentifier.helpers import SHARED_CHARACTERS, SIMPLIFIED_CHARACTERS

# CC-CEDICT 只寫在簡體詞中的
_SIMPLIFIED_ONLY = frozenset(SIMPLIFIED_CHARACTERS - SHARED_CHARACTERS)


def _encodes(character: str, codec: str) -> bool:
    try:
        character.encode(codec)
        return True
    except UnicodeEncodeError:
        return False


def is_simplified(character: str) -> bool:
    """簡體字形：字典只在簡體詞中收的，或 GB 2312 有而 Big5 沒有的。單一條件不夠：Big5 有 体 與 听，字典也在繁體詞中
    寫 叶。"""
    return character in _SIMPLIFIED_ONLY or (
        "\u4e00" <= character <= "\u9fff" and not _encodes(character, "cp950") and _encodes(character, "gb2312"))


@dataclass(frozen=True)
class ReadOptions:
    """呼叫端對一頁可要求的內容。純資料：隨工作跨行程邊界。"""

    banned: str = ""  # 任何讀取器不得寫出的字元；清單由呼叫端持有（閘道沒有 locale 表）
    char_boxes: bool = False  # 另為 PP-OCRv6 讀的行中每個字元回報框
    dewarp: bool = True  # 讀取前把拍攝頁面攤平；False 照原樣讀


def simplified_indices(table: list[str]) -> list[int]:
    """CTC 表中會寫出簡體字形的類別。"""
    return [i for i, entry in enumerate(table) if len(entry) == 1 and is_simplified(entry)]


def banned_indices(table: list[str], banned: str) -> list[int]:
    """CTC 表中會寫出禁用字元的類別。多字元項目永不禁用。"""
    wanted = set(banned)
    return [i for i, entry in enumerate(table) if len(entry) == 1 and entry in wanted]


@dataclass(frozen=True)
class LineRead:
    """一行的一個讀法：文字與每個字元的 CTC softmax 機率。

    spans：每個字元沿行的位置，以占行長 0 到 1 的 (start, end) 表示，依閱讀順序；讀取器不知道時為空。
    """

    text: str = ""
    confidences: tuple[float, ...] = ()
    spans: tuple[tuple[float, float], ...] = ()

    def __post_init__(self) -> None:
        if len(self.text) != len(self.confidences):
            raise ValueError("one confidence per character is required")
        if self.spans and len(self.spans) != len(self.text):
            raise ValueError("one span per character, or none, is required")

    @property
    def confidence(self) -> float:
        """最弱的字元決定：一個錯數字毀掉一行。"""
        return min(self.confidences, default=0.0)

    def uncertain(self, below: float) -> list[int]:
        """此讀取器自身沒把握的字元位置。"""
        return [i for i, p in enumerate(self.confidences) if p < below]

    def __add__(self, other: "LineRead") -> "LineRead":
        """一行的各段首尾相接。spans 不沿用：各段長度不同。"""
        return LineRead(self.text + other.text, self.confidences + other.confidences)


def partition(centers: list[float], total: float) -> list[tuple[float, float]]:
    """在字元峰值的中點切分 [0, 1]；兩端鏡射最近的切點。

    字元的 CTC 峰值很窄，詞間空格完全沒有峰值，因此字元框延伸到與鄰字的一半。total：中心位置所用的長度單位。"""
    if not centers or total <= 0:
        return []
    if len(centers) == 1:
        return [(0.0, 1.0)]
    cuts = [(a + b) / 2 for a, b in zip(centers, centers[1:])]
    edges = [max(0.0, 2 * centers[0] - cuts[0]), *cuts, min(total, 2 * centers[-1] - cuts[-1])]
    return [(edges[i] / total, edges[i + 1] / total) for i in range(len(centers))]


def frames_to_text(best: list[int], probabilities: list[float], table: list[str]) -> LineRead:
    """貪婪 CTC：去重複與 blank（class 0）；字元保留其最佳 frame 的機率。一個字元的 frames 也給出其沿行位置。"""
    text: list[str] = []
    confidences: list[float] = []
    runs: list[list[int]] = []  # 每個寫出表項的首末 frame
    previous = 0
    for frame, (index, probability) in enumerate(zip(best, probabilities)):
        if index and index != previous:
            for character in table[index]:  # 字典項目可能含多個 code point
                text.append(character)
                confidences.append(probability)
            runs.append([frame, frame, len(table[index])])
        elif index and confidences:
            confidences[-1] = max(confidences[-1], probability)
            runs[-1][1] = frame
        previous = index
    centers = [(first + last + 1) / 2 for first, last, _ in runs]
    spans: list[tuple[float, float]] = []
    for (_, _, width), span in zip(runs, partition(centers, len(best))):
        spans.extend([span] * width)
    return LineRead("".join(text), tuple(confidences), tuple(spans))
