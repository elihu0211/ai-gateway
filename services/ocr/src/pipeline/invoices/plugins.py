"""插件登記處。做法以名稱登記，模板以名稱取用；新增做法是在 strategies/ 寫一個函式並登記，不改組裝流程。"""
from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, NamedTuple

from pipeline.invoices.lines import Line

if TYPE_CHECKING:
    from pipeline.invoices.template import Template


class Page(NamedTuple):
    """做法看得到的一張單據：各行、屬於它的行、專用章範圍、模板。"""

    lines: Sequence[Line]
    places: Sequence[int]
    stamp: Sequence[int]
    template: Template

    @property
    def outside(self) -> list[int]:
        """專用章以外的行。"""
        return [at for at in self.places if at not in self.stamp]


class Plugins[Found]:
    def __init__(self, kind: str):
        self.kind = kind
        self.known: dict[str, Callable[[Page], Found]] = {}

    def register(self, name: str) -> Callable[[Callable[[Page], Found]], Callable[[Page], Found]]:
        def add(strategy: Callable[[Page], Found]) -> Callable[[Page], Found]:
            if name in self.known:
                raise ValueError(f"{self.kind} strategy {name} is registered twice")
            self.known[name] = strategy
            return strategy

        return add

    def pick(self, names: Sequence[str]) -> tuple[Callable[[Page], Found], ...]:
        unknown = [name for name in names if name not in self.known]
        if unknown:
            raise ValueError(f"unknown {self.kind} strategies: {', '.join(unknown)}")
        return tuple(self.known[name] for name in names)

    def first(self, names: Sequence[str], page: Page) -> Found | None:
        """依序嘗試，第一個有結果的為準。"""
        return next((found for strategy in self.pick(names) if (found := strategy(page))), None)
