"""一行文字中的個資：什麼看起來像個資、在哪裡，以該文字的字元範圍表示。

什麼算個資不在這裡。它在 rules.toml，以及 REDACT_RULES_FILE 指定的檔案（附加在其上）。本模組是引擎：匯入時讀
一次那些規則，並為每一條建立尋找器。電話號碼由 libphonenumber（`phonenumbers` 套件）尋找，卡號檢查用
python-stdnum 的。
"""
from __future__ import annotations

import os
import re
import tomllib
import unicodedata
from collections.abc import Callable, Collection, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import phonenumbers
from stdnum import luhn as stdnum_luhn

RULES_FILE = Path(__file__).with_name("rules.toml")
EXTRA_RULES_ENV = "REDACT_RULES_FILE"

Span = tuple[int, int]
Table = dict[str, Any]  # TOML 檔的一個 table


class RuleError(ValueError):
    """無法使用的規則檔。訊息指出哪個檔案、哪條規則，絕不引用文件內容。"""


@dataclass(frozen=True)
class Hit:
    kind: str
    start: int  # 該行文字的字元索引，結尾不含
    end: int


@dataclass(frozen=True)
class Check:
    """找到的值必須通過的檢查：`fn(value, **options)`，選項由規則提供。"""
    fn: Callable[..., bool]
    options: tuple[str, ...] = ()


@dataclass(frozen=True)
class Rule:
    kind: str
    spans: Callable[[str], Iterator[Span]]  # 此規則在正規化後的行中找到的段落
    words: str | None = None  # 有標籤的規則：它的各標籤，合成一個正規表示式
    label: re.Pattern[str] | None = None  # 整行只是標籤
    value: re.Pattern[str] | None = None  # 以及整行只是值
    begun: re.Pattern[str] | None = None  # `cell = true`：標籤，加上後面最多幾個字元
    checked: bool = False  # 它找到的值已通過檢查碼


@dataclass(frozen=True)
class Ruleset:
    rules: tuple[Rule, ...]
    checks: dict[str, Check]
    entities: tuple[str, ...]  # 呼叫端可要求的種類，依規則嘗試的順序
    any_label: re.Pattern[str]  # 所有標籤與其他欄位名稱：由這些組成的行是標題

    def find(self, text: str, entities: Collection[str] | None = None) -> list[Hit]:
        """`text` 中看起來像所要求種類個資的每一段，以 `text` 的字元範圍表示。"""
        wanted = self.entities if entities is None else entities
        norm, origin = normalise(text)
        hits: dict[Span, Hit] = {}  # 兩條規則命中同一段算一次
        for rule in self.rules:
            if rule.kind not in wanted:
                continue
            for start, end in rule.spans(norm):
                span = (origin[start], origin[end - 1] + 1)
                hits.setdefault(span, Hit(rule.kind, *span))
        return sorted(hits.values(), key=lambda h: h.start)

    def label_kinds(self, text: str, entities: Collection[str] | None = None) -> list[str]:
        """當這一行只是標籤時，它是哪些種類的標籤：姓名： 或 護照號碼。"""
        wanted = self.entities if entities is None else entities
        norm, _ = normalise(text)
        kinds = (r.kind for r in self.rules if r.label is not None and r.kind in wanted and r.label.fullmatch(norm))
        return list(dict.fromkeys(kinds))

    def open_kinds(self, text: str, entities: Collection[str] | None = None) -> dict[str, int]:
        """不論讀到什麼都要在這一行旁邊抹掉編號的種類，以及標籤在 `text` 中的結束位置：該行是標籤，或標籤加上
        幾個還不成編號的字元。"""
        wanted = self.entities if entities is None else entities
        norm, origin = normalise(text)
        out: dict[str, int] = {}
        for rule in self.rules:
            if rule.kind in wanted and rule.begun is not None and (match := rule.begun.fullmatch(norm)):
                out.setdefault(rule.kind, origin[match.end(1) - 1] + 1)
        return out

    def is_checked(self, kind: str, text: str) -> bool:
        """這一行是否含有此種類且檢查碼成立的編號，亦即它已完整讀出。"""
        norm, _ = normalise(text)
        return any(True for rule in self.rules if rule.kind == kind and rule.checked for _ in rule.spans(norm))

    def is_label(self, text: str) -> bool:
        """這一行是否為任何種類的標籤，以免被當成另一個標籤的值。"""
        norm, _ = normalise(text)
        return bool(self.any_label.fullmatch(norm))

    def value_span(self, kind: str, text: str) -> Span | None:
        """整行都是此種類的值時，`text` 的字元範圍：姓名如 王小明。"""
        norm, origin = normalise(text)
        for rule in self.rules:
            if rule.kind == kind and rule.value is not None and (match := rule.value.fullmatch(norm)):
                return origin[match.start(1)], origin[match.end(1) - 1] + 1
        return None


def normalise(text: str) -> tuple[str, list[int]]:
    """逐字元做 NFKC，使全形 ＡＢＣ 能比對到，且每個正規化字元仍知道它來自原文的哪個字元。"""
    out: list[str] = []
    origin: list[int] = []
    for i, char in enumerate(text):
        for n in unicodedata.normalize("NFKC", char):
            out.append(n)
            origin.append(i)
    return "".join(out), origin


# ---- 讀取規則 ----

def _need(table: Mapping[str, Any], key: str, kind: type[Any], where: str) -> Any:
    """`key` 的值，必須存在且為此型別。TOML 檔中的任何內容在經過這裡之前都是 `Any`。"""
    if key not in table:
        raise RuleError(f"{where}: `{key}` is missing")
    value = table[key]
    if not isinstance(value, kind):
        raise RuleError(f"{where}: `{key}` must be {kind.__name__}")
    return value


def _only(table: Mapping[str, Any], allowed: set[str], where: str) -> None:
    unknown = sorted(set(table) - allowed)
    if unknown:
        raise RuleError(f"{where}: unknown key {', '.join(unknown)}; available: {', '.join(sorted(allowed))}")


def _strings(table: Table, key: str, where: str, *, one: bool = False) -> list[str]:
    values: list[Any] = _need(table, key, list, where)
    if not values or not all(isinstance(v, str) and v for v in values):
        raise RuleError(f"{where}: `{key}` must be a list of strings, and not empty")
    strings = [str(v) for v in values]
    if one and not all(len(v) == 1 for v in strings):
        raise RuleError(f"{where}: every item of `{key}` must be one character")
    return strings


def _regex(pattern: str, where: str, flags: int = 0) -> re.Pattern[str]:
    try:
        return re.compile(pattern, flags)
    except re.error as error:
        raise RuleError(f"{where}: not a regular expression ({error})") from None


def _alt(words: list[str]) -> str:
    return "(?:" + "|".join(re.escape(w) for w in words) + ")"


def _luhn(value: str) -> bool:
    return stdnum_luhn.is_valid(re.sub(r"\D", "", value))


def _weighted_check(table: Table, where: str) -> Check:
    """一個字母加數字，加權值總和為 `modulus` 的倍數：臺灣身分證字號。"""
    _only(table, {"letters", "first_value", "letter_weights", "weights", "modulus", "misread"}, where)
    letters = _need(table, "letters", str, where)
    first = _need(table, "first_value", int, where)
    letter_weights = _need(table, "letter_weights", list, where)
    weights = _need(table, "weights", list, where)
    modulus = _need(table, "modulus", int, where)
    if not letters or len(set(letters)) != len(letters):
        raise RuleError(f"{where}: `letters` must be letters that are all different")
    if len(letter_weights) != 2 or not all(isinstance(w, int) for w in letter_weights):
        raise RuleError(f"{where}: `letter_weights` is two whole numbers, for the tens and the units of a letter")
    if not weights or not all(isinstance(w, int) for w in weights) or modulus < 2:
        raise RuleError(f"{where}: `weights` must be whole numbers and `modulus` at least 2")
    if first < 0 or first + len(letters) > 100:
        raise RuleError(f"{where}: `first_value` and `letters` must give values from 0 to 99")
    values = {letter: first + i for i, letter in enumerate(letters)}
    looks: dict[str, Any] = _need(table, "misread", dict, where) if "misread" in table else {}
    if not all(isinstance(read, str) and read and set(read) <= set(values) for read in looks.values()):
        raise RuleError(f"{where}: `misread` gives for a character the letters it was read for")
    tens_weight, units_weight = letter_weights

    def check(value: str, second: str = "12") -> bool:
        value = value.upper()
        if len(value) != 1 + len(weights) or value[1] not in second:
            return False
        if not value[2:].isascii() or not value[2:].isdigit():
            return False
        # 舊式居留證號的第二個字元是字母，以其代表值的個位計算
        digits = [values[value[1]] % 10 if value[1] in values else int(value[1]), *map(int, value[2:])]
        rest = sum(d * w for d, w in zip(digits, weights))
        for letter in looks.get(value[0], value[0]):
            if letter in values:
                tens, units = divmod(values[letter], 10)
                if (tens * tens_weight + units * units_weight + rest) % modulus == 0:
                    return True
        return False

    return Check(check, ("second",))


def _pattern_rule(table: Table, where: str, checks: dict[str, Check]) -> Rule:
    named = table.get("check")
    if named is not None and named not in checks:
        raise RuleError(f"{where}: unknown check {named!r}; available: {', '.join(sorted(checks))}")
    check = checks[named] if named is not None else None
    _only(table, {"kind", "detector", "pattern", "check", *(check.options if check else ())}, where)
    pattern = _regex(_need(table, "pattern", str, where), where)
    if pattern.groups > 1:
        raise RuleError(f"{where}: `pattern` has {pattern.groups} groups; use at most one, the part to erase")
    options = {key: table[key] for key in (check.options if check else ()) if key in table}

    def spans(norm: str) -> Iterator[Span]:
        for match in pattern.finditer(norm):
            start, end = match.span(1) if pattern.groups else match.span()
            if check is None or check.fn(norm[start:end], **options):
                yield start, end

    return Rule(table["kind"], spans, checked=check is not None)


def _phone_rule(table: Table, where: str) -> Rule:
    _only(table, {"kind", "detector", "region", "leniency"}, where)
    region = _need(table, "region", str, where)
    if region not in phonenumbers.SUPPORTED_REGIONS:
        raise RuleError(f"{where}: unknown region {region!r}; it is a two-letter code such as TW")
    name = _need(table, "leniency", str, where)
    levels = sorted(n for n in vars(phonenumbers.Leniency) if n.isupper())
    if name not in levels:
        raise RuleError(f"{where}: unknown leniency {name!r}; available: {', '.join(levels)}")
    leniency = getattr(phonenumbers.Leniency, name)

    def spans(norm: str) -> Iterator[Span]:
        for match in phonenumbers.PhoneNumberMatcher(norm, region, leniency=leniency):
            yield match.start, match.end

    return Rule(table["kind"], spans)


def _english(words: list[str], where: str) -> str:
    """雙語表單上可跟在標籤後的內容，以正規表示式表示：Passport No.，或 (ID No.)。詞在後面沒有字母或數字時才
    結束，所以編號的首字母絕不會被當成詞。"""
    word = "|".join(f"(?:{word})" for word in words)
    return _regex(rf"(?:[\s/(]*(?i:{word})(?![A-Za-z0-9])\.?)*\s*\)?", where).pattern


def _labelled_rule(table: Table, where: str, separators: str, english: str) -> Rule:
    _only(table, {"kind", "detector", "labels", "value", "cell"}, where)
    labels = "|".join(f"(?:{label})" for label in _strings(table, "labels", where))
    labels = f"(?:{labels})(?:{english})"
    value = _need(table, "value", str, where)
    gap = rf"[\s{re.escape(separators)}]*"
    found = _regex(rf"(?:{labels}){gap}({value})", where)
    only = _regex(rf"\s*({value})\s*", where)
    # 由標籤與不可能是其值的文字組成的行就是標籤，即使有字讀錯：健保卡號 NIII Card
    words = r"[A-Za-z][A-Za-z ./()]*" if not only.fullmatch("ABCDEFGH") and not only.fullmatch("王小明") else ""
    label = _regex(rf"\s*(?:{labels})\s*(?:{words})?\s*[{re.escape(separators)}]?\s*", where)
    cell = table.get("cell", False)
    if not isinstance(cell, bool):
        raise RuleError(f"{where}: `cell` must be true or false")
    begun = _regex(rf"\s*((?:{labels})){gap}[A-Za-z0-9 -]{{0,5}}\s*", where) if cell else None

    def spans(norm: str) -> Iterator[Span]:
        for match in found.finditer(norm):
            yield match.span(1)

    return Rule(table["kind"], spans, labels, label, only, begun)


def _address_rule(table: Table, where: str) -> Rule:
    words = {"han", "numerals", "neighbourhood", "section", "lane", "alley", "number", "floor", "room", "floor_latin",
             "number_joiners", "floor_joiner"}
    lists = {"cities", "city_suffixes", "district_suffixes", "village_suffixes", "roads"}
    _only(table, {"kind", "detector", "variants", "not_before_road"} | words | lists, where)
    text = {key: _need(table, key, str, where) for key in words}
    cities = _strings(table, "cities", where)
    swap: dict[str, str] = {}
    pairs: list[Any] = _need(table, "variants", list, where)
    for pair in pairs:
        members: list[Any] = cast("list[Any]", pair) if isinstance(pair, list) else []
        if not members or not all(isinstance(c, str) and len(c) == 1 for c in members):
            raise RuleError(f"{where}: `variants` is a list of lists of one-character strings")
        group = "[" + "".join(re.escape(str(c)) for c in members) + "]"
        swap |= {str(c): group for c in members}
    cities = ["".join(swap.get(c, re.escape(c)) for c in name) for name in cities]
    city = "(?:" + "|".join(cities) + ")" + _alt(_strings(table, "city_suffixes", where))
    district = _alt(_strings(table, "district_suffixes", where))
    village = _alt(_strings(table, "village_suffixes", where))
    road = _alt(_strings(table, "roads", where))
    not_before = "".join(re.escape(c) for c in _strings(table, "not_before_road", where, one=True))
    han, num = f"[{text['han']}]", f"(?:\\d+|[{text['numerals']}]+)"
    hood = re.escape(text["neighbourhood"])
    joined = f"(?:[{re.escape(text['number_joiners'])}]{num})?"
    pattern = _regex(
        rf"(?:{city})?(?:{han}{{1,3}}?{district})?(?:{han}{{1,3}}{village}(?:\d{{1,3}}{hood})?)?"
        rf"{han}{{1,4}}?(?<![{not_before}]){road}"
        rf"(?:{num}{re.escape(text['section'])})?(?:{num}{re.escape(text['lane'])})?"
        rf"(?:{num}{re.escape(text['alley'])})?{num}{joined}{re.escape(text['number'])}"
        rf"(?:{num}{re.escape(text['floor'])}(?:{re.escape(text['floor_joiner'])}{num})?|\d+[{re.escape(text['floor_latin'])}])?"
        rf"(?:{num}{re.escape(text['room'])})?", where)

    def spans(norm: str) -> Iterator[Span]:
        for match in pattern.finditer(norm):
            yield match.span()

    return Rule(table["kind"], spans)


def _read(path: Path) -> Table:
    try:
        with path.open("rb") as handle:
            data = tomllib.load(handle)
    except OSError as error:
        raise RuleError(f"{path}: cannot be read ({error.strerror or error})") from None
    except tomllib.TOMLDecodeError as error:
        raise RuleError(f"{path}: not valid TOML ({error})") from None
    _only(data, {"fields", "checksum", "rule"}, str(path))
    return data


def load(extra: str | os.PathLike[str] | None = None) -> Ruleset:
    """rules.toml 的規則，之後是 `extra` 檔案的規則（有的話）。"""
    sources = [(RULES_FILE, _read(RULES_FILE))] + ([(Path(extra), _read(Path(extra)))] if extra else [])
    checks: dict[str, Check] = {"luhn": Check(_luhn)}
    names: list[str] = []
    separators = english = ""
    for path, data in sources:
        where = f"{path.name} [fields]"
        fields = data.get("fields", {})
        _only(fields, {"separators", "names", "english"} if path == RULES_FILE else {"names"}, where)
        names += _strings(fields, "names", where) if "names" in fields else []
        if path == RULES_FILE:
            separators = _need(fields, "separators", str, where)
            if not separators:
                raise RuleError(f"{where}: `separators` is empty")
            english = _english(_strings(fields, "english", where), where)
        for name, table in data.get("checksum", {}).items():
            if name in checks:
                raise RuleError(f"{path.name} [checksum.{name}]: there is a check of this name already")
            checks[name] = _weighted_check(table, f"{path.name} [checksum.{name}]")
    rules: list[Rule] = []
    for path, data in sources:
        for number, table in enumerate(data.get("rule", []), start=1):
            where = f"{path.name} rule {number}"
            kind = _need(table, "kind", str, where)
            if not re.fullmatch(r"[a-z][a-z0-9_]*", kind):
                raise RuleError(f"{where}: `kind` is lower-case letters, digits and _, starting with a letter")
            where = f"{where} ({kind})"
            detector = _need(table, "detector", str, where)
            if detector == "pattern":
                rules.append(_pattern_rule(table, where, checks))
            elif detector == "phonenumbers":
                rules.append(_phone_rule(table, where))
            elif detector == "labelled":
                rules.append(_labelled_rule(table, where, separators, english))
            elif detector == "address":
                rules.append(_address_rule(table, where))
            else:
                raise RuleError(f"{where}: unknown detector {detector!r}; available: pattern, phonenumbers, "
                                f"labelled, address")
    heading = "|".join(f"(?:{word})" for word in [*(r.words for r in rules if r.words), *names])
    any_label = _regex(rf"\s*(?:{heading})(?:{english})\s*[{re.escape(separators)}]?\s*", str(RULES_FILE), re.IGNORECASE)
    return Ruleset(tuple(rules), checks, tuple(dict.fromkeys(r.kind for r in rules)), any_label)


RULES = load(os.environ.get(EXTRA_RULES_ENV) or None)

# 呼叫端可要求的種類，依規則嘗試的順序
ENTITIES = RULES.entities


def find(text: str, entities: Collection[str] = ENTITIES) -> list[Hit]:
    return RULES.find(text, entities)


def label_kinds(text: str, entities: Collection[str] = ENTITIES) -> list[str]:
    return RULES.label_kinds(text, entities)


def open_kinds(text: str, entities: Collection[str] = ENTITIES) -> dict[str, int]:
    return RULES.open_kinds(text, entities)


def is_checked(kind: str, text: str) -> bool:
    return RULES.is_checked(kind, text)


def is_label(text: str) -> bool:
    return RULES.is_label(text)


def value_span(kind: str, text: str) -> Span | None:
    return RULES.value_span(kind, text)


def valid_tw_id(value: str, second: str = "12") -> bool:
    """A123456789：rules.toml 中身分證字號的檢查；新式居留證號用 second="89"。"""
    return RULES.checks["tw_id"].fn(value, second=second)


def luhn(digits: str) -> bool:
    return RULES.checks["luhn"].fn(digits)
