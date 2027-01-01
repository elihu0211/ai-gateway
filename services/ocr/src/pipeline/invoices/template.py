"""載入 config/invoices.yaml：單據種類、標籤、版面比例與做法的宣告。

用 pydantic 驗證：打錯或漏掉的鍵、沒登記的做法、壞掉的規則都在載入時就報錯。
"""
from __future__ import annotations

import functools
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Annotated, Any

import yaml
from pydantic import AfterValidator, BaseModel, ConfigDict, ValidationError, model_validator

from pipeline.invoices.plugins import Plugins
from pipeline.invoices.strategies.items import ITEMS
from pipeline.invoices.strategies.names import NAMES
from pipeline.invoices.strategies.numbers import NUMBERS, SELLER_IDS

DEFAULT_PATH = Path(__file__).resolve().parents[3] / "config" / "invoices.yaml"


def _registered(plugins: Plugins[Any]) -> AfterValidator:
    def check(names: tuple[str, ...]) -> tuple[str, ...]:
        plugins.pick(names)
        return names

    return AfterValidator(check)


Numbers = Annotated[tuple[str, ...], _registered(NUMBERS)]
Names = Annotated[tuple[str, ...], _registered(NAMES)]
SellerIds = Annotated[tuple[str, ...], _registered(SELLER_IDS)]
Items = Annotated[tuple[str, ...], _registered(ITEMS)]
Labels = tuple[re.Pattern[str], ...]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Layout(_Strict):
    heading_reach: float
    row_above: float
    shop_region: float
    shop_length: tuple[int, int]
    company_length: tuple[int, int]
    stamp_reach: float
    head_length: int


class Patterns(_Strict):
    number: re.Pattern[str]
    number_letters: re.Pattern[str]
    number_digits: re.Pattern[str]
    tax_id: re.Pattern[str]
    tax_id_after_no: re.Pattern[str]
    seller_id: re.Pattern[str]
    buyer_id: re.Pattern[str]
    plain_id: re.Pattern[str]
    seller_name: re.Pattern[str]
    buyer_name: re.Pattern[str]
    company_suffix: re.Pattern[str]
    company_wrapped: re.Pattern[str]
    heading: re.Pattern[str]
    not_a_name: re.Pattern[str]
    period: re.Pattern[str]
    stamp: re.Pattern[str]
    times: re.Pattern[str]
    priced: re.Pattern[str]
    count: re.Pattern[str]
    barcode: re.Pattern[str]
    tax_suffix: re.Pattern[str]


class ItemColumns(_Strict):
    description: re.Pattern[str]
    quantity: re.Pattern[str]
    unit_price: re.Pattern[str]
    amount: re.Pattern[str]


class Amounts(_Strict):
    """金額標籤，依優先順序。"""

    total: Labels = ()
    total_fallback: Labels = ()
    net: Labels = ()
    tax: Labels = ()


class SellerName(_Strict):
    printed: Names = ()
    guess: Names = ()
    fallback: Names = ()


class Overrides(_Strict):
    """一個種類或 variant 寫得出來的設定；沒寫的不蓋掉別人。"""

    match: re.Pattern[str]
    unnamed_tax_id: str = "seller"
    number: Numbers = ()
    seller_name: SellerName = SellerName()
    amounts: Amounts = Amounts()
    seller_id_fallback: SellerIds = ()
    keep_without_total: bool = False


class Kind(Overrides):
    name: str


class Variant(Overrides):
    name: str


class Profile(_Strict):
    """一張單據適用的設定：種類，加上符合的 variants 蓋過的部分。"""

    kind: str
    unnamed_tax_id: str
    number: tuple[str, ...]
    seller_name: SellerName
    amounts: Amounts
    seller_id_fallback: tuple[str, ...]
    keep_without_total: bool


class Template(_Strict):
    hint: re.Pattern[str]
    layout: Layout
    patterns: Patterns
    item_columns: ItemColumns
    items: Items
    amounts: Amounts
    code_kind: str
    kinds: tuple[Kind, ...]
    variants: tuple[Variant, ...] = ()

    @model_validator(mode="after")
    def _code_kind_is_a_kind(self) -> Template:
        if self.code_kind not in [kind.name for kind in self.kinds]:
            raise ValueError(f"code_kind {self.code_kind} is not one of the kinds")
        return self

    @property
    def closing(self) -> Labels:
        """印到這些金額標籤，明細就結束了。"""
        return (*self.amounts.total, *self.amounts.net, *self.amounts.tax)

    def profile(self, written: Sequence[str], coded: bool) -> Profile | None:
        """`written`：這張單據各行的文字。`coded`：讀到了電子發票 QR Code。認不出種類是 None。"""
        def seen(rule: Overrides) -> bool:
            return any(rule.match.search(text) for text in written)

        if coded:
            base = next(kind for kind in self.kinds if kind.name == self.code_kind)
        else:
            base = next(filter(seen, self.kinds), None)
        if base is None:
            return None
        names, amounts = dict(SellerName()), dict(self.amounts)
        settings: dict[str, Any] = {"unnamed_tax_id": "seller", "number": (), "seller_id_fallback": (),
                                    "keep_without_total": False}
        for rule in (base, *filter(seen, self.variants)):  # 只蓋過它寫出來的鍵
            for key in rule.model_fields_set - {"name", "match", "seller_name", "amounts"}:
                settings[key] = getattr(rule, key)
            names.update({key: getattr(rule.seller_name, key) for key in rule.seller_name.model_fields_set})
            amounts.update({key: getattr(rule.amounts, key) for key in rule.amounts.model_fields_set})
        return Profile(kind=base.name, seller_name=SellerName(**names), amounts=Amounts(**amounts), **settings)


@functools.cache
def load(path: Path = DEFAULT_PATH) -> Template:
    try:
        return Template.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    except (OSError, yaml.YAMLError, ValidationError) as error:
        raise ValueError(f"cannot read {path}: {error}") from error
