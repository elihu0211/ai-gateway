"""第 4 階段：逐字元對齊兩個讀法並裁定，或交給人。

不猜測：兩個 CTC 讀取器不同且沒有明顯勝方時，兩個讀法都寫成 ⟦A|B⟧。第三個讀法（僅針對這些行的完整模型 decoder）在與讀取
器 A（PP-OCRv6）讀到的一致時裁定該行；否則該行維持兩個讀取器的原狀，標記給人看。
"""
from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from recognizers.base import LineRead, is_simplified

if TYPE_CHECKING:  # 僅用於型別註記：本模組只需標準函式庫
    from config import Arbiter

AGREED, RESOLVED, REVIEW = "agreed", "resolved", "review"


@dataclass(frozen=True)
class Difference:
    """讀取器意見不同的一段。"""

    a: str
    b: str
    a_confidence: float | None  # None：此讀取器在這裡沒有字元
    b_confidence: float | None
    chosen: str
    needs_review: bool


@dataclass(frozen=True)
class Verdict:
    text: str  # 最佳讀法，不含標記
    marked: str  # 在需要人查看處標 ⟦A|B⟧
    status: str  # agreed | resolved | review
    confidence: float  # `text` 中最弱的字元
    agreement: float  # 對齊位置中相符的比例
    differences: tuple[Difference, ...]


def load_common_characters(path: Path) -> frozenset[str]:
    return frozenset("".join(path.read_text(encoding="utf-8").split()))


def normal(character: str) -> str:
    """全形與半形視為同一讀法。"""
    return unicodedata.normalize("NFKC", character)


def simplified(text: str) -> int:
    """文字中含多少簡體字形。"""
    return sum(map(is_simplified, text))


def for_decoder(line: dict) -> bool:
    """這一行值得第三次讀取嗎？只限以中文為主的爭議行：decoder 是生成文字，在代碼與數字上會混淆 O 與 0 並漏字，因此那些保留
    標記給人看。"""
    body = "".join(line["text"].split())
    return line["status"] == REVIEW and 2 * sum("\u4e00" <= c <= "\u9fff" for c in body) >= len(body) > 0


def align(a: str, b: str) -> list[tuple[int | None, int | None]]:
    """字元層級的 Levenshtein 對齊，以位置對表示；None 為缺口。"""
    left, right = [normal(c) for c in a], [normal(c) for c in b]
    cost = [[i + j if i == 0 or j == 0 else 0 for j in range(len(right) + 1)] for i in range(len(left) + 1)]
    for i in range(1, len(left) + 1):
        for j in range(1, len(right) + 1):
            cost[i][j] = min(cost[i - 1][j] + 1, cost[i][j - 1] + 1, cost[i - 1][j - 1] + (left[i - 1] != right[j - 1]))
    pairs: list[tuple[int | None, int | None]] = []
    i, j = len(left), len(right)
    while i or j:
        if i and j and cost[i][j] == cost[i - 1][j - 1] + (left[i - 1] != right[j - 1]):
            i, j = i - 1, j - 1
            pairs.append((i, j))
        elif i and cost[i][j] == cost[i - 1][j] + 1:
            i -= 1
            pairs.append((i, None))
        else:
            j -= 1
            pairs.append((None, j))
    return pairs[::-1]


def confirms(third: str, first: str) -> bool:
    """decoder 的讀法能否讓爭議行裁定給 PP-OCRv6 的讀法？

    它說的其他任何內容都不算數。在真實頁面上量測（docs/zh-TW/ocr-evaluation.md），它用讀取器 B 或兩者混合裁定的行，出錯
    率是用 PP-OCRv6 裁定者的三倍；而它自己生成的文字，比兩個 CTC 讀取器留下的結果離頁面更遠。"""
    def plain(text: str) -> str:
        return "".join(normal(text).split())

    return bool(plain(third)) and plain(third) == plain(first) and not simplified(first)


def apply_third_readings(result: dict, readings: list[str], banned: str = "", traditional_only: bool = False) -> dict:
    """把第三個讀取器的文字併入 for_decoder() 的行，順序依 first_pass() 給出裁切圖的順序。

    banned：呼叫端不要的字元；traditional_only：也不要任何簡體字形。decoder 生成文字而無法限制在清單內，因此含有這類字元
    的讀法不予回報。"""
    disputed = [line for line in result["lines"] if for_decoder(line)]
    for line, reading in zip(disputed, readings):
        first = line["readings"]["pp_ocrv6"]["text"]
        rejected = ("banned_chars" if any(character in banned for character in reading) else
                    "simplified" if traditional_only and simplified(reading) else None)
        if not rejected and confirms(reading, first):
            line.update(text=first, marked=first, status=RESOLVED)
        line["readings"]["sikadeer_decoder"] = {"text": "", "rejected": rejected} if rejected else {"text": reading}
    return finalise(result)


def covered(line: dict) -> bool:
    """行是否有一部分可能被遮住，例如在印章下，或在壓著它的紙張或便條下。"""
    return line.get("stamp") == "over" or bool(line.get("cut_off"))


def finalise(result: dict) -> dict:
    """由各行得出頁面文字與待複核數。被東西蓋住的行，不論讀取器怎麼讀，都交由人檢查。"""
    for line in result["lines"]:
        if covered(line):
            line["status"] = REVIEW
    result["text"] = "\n".join(line["marked"] for line in result["lines"])
    result["review"] = sum(line["status"] == REVIEW for line in result["lines"])
    return result


class Arbitrator:
    def __init__(self, options: Arbiter, common: frozenset[str]):
        self.options, self.common = options, common

    def score(self, text: str, confidence: float) -> float:
        """CTC 信心值，加上常用繁體字的加分；簡體字形扣分。"""
        han = [c for c in text if "\u4e00" <= c <= "\u9fff"]
        share = sum(c in self.common for c in han) / len(han) if han else 1.0
        return confidence + self.options.dictionary_weight * share - (1.0 if simplified(text) else 0.0)

    def resolve(self, a: str, b: str, a_confidence: float | None, b_confidence: float | None) -> Difference:
        if a_confidence is None or b_confidence is None:
            # 只有一個讀取器看到東西：沒有可比對的對象，因此由人決定
            return Difference(a, b, a_confidence, b_confidence, a or b, True)
        first, second = self.score(a, a_confidence), self.score(b, b_confidence)
        chosen, confidence = (a, a_confidence) if first > second else (b, b_confidence)
        clear = abs(first - second) >= self.options.margin and confidence >= self.options.accept_confidence
        return Difference(a, b, a_confidence, b_confidence, chosen, not clear)

    def __call__(self, a: LineRead, b: LineRead) -> Verdict:
        text: list[str] = []
        marked: list[str] = []
        weakest: list[float] = []
        differences: list[Difference] = []
        matches = 0
        pending: list[tuple[int | None, int | None]] = []
        pairs = align(a.text, b.text)

        def flush() -> None:
            if not pending:
                return
            left = [i for i, _ in pending if i is not None]
            right = [j for _, j in pending if j is not None]
            x, y = "".join(a.text[i] for i in left), "".join(b.text[j] for j in right)
            pending.clear()
            if not x.strip() and not y.strip():  # 空格差異不算分歧
                text.append(max(x, y, key=len))
                marked.append(max(x, y, key=len))
                return
            difference = self.resolve(x, y, min((a.confidences[i] for i in left), default=None),
                                      min((b.confidences[j] for j in right), default=None))
            differences.append(difference)
            text.append(difference.chosen)
            marked.append(f"⟦{x}|{y}⟧" if difference.needs_review else difference.chosen)
            chosen_is_a = difference.chosen == x
            confidence = difference.a_confidence if chosen_is_a else difference.b_confidence
            weakest.append(confidence or 0.0)

        for i, j in pairs:
            if i is not None and j is not None and normal(a.text[i]) == normal(b.text[j]):
                flush()
                matches += 1
                text.append(b.text[j])  # 讀取器 B 寫全形標點，如台灣的紙本文件
                marked.append(b.text[j])
                weakest.append(max(a.confidences[i], b.confidences[j]))
            else:
                pending.append((i, j))
        flush()
        status = AGREED if not differences else REVIEW if any(d.needs_review for d in differences) else RESOLVED
        return Verdict("".join(text), "".join(marked), status, min(weakest, default=0.0),
                       matches / len(pairs) if pairs else 0.0, tuple(differences))
