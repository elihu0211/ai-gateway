"""Mistral 的 `document_annotation_format`：傳入呼叫端的 JSON Schema，輸出一個 JSON 物件。

在 Mistral 那邊，這個物件由語言模型撰寫。這裡的每個值都是頁面上讀到的欄位（document.v1 `fields`），依標籤找出：屬性的名
稱、其 `title` 或 `description`。找不到對應欄位的屬性為 null，即使 schema 要求字串亦然。凡是需要人工查看的項目，都列在
`warnings`。
"""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence
from typing import Any

from fastapi import HTTPException

from pipeline.labels import WAYS, bare, equal

OPTION = "document_annotation_format"
MAX_PROPERTIES, MAX_DEPTH, MAX_LABEL = 200, 5, 200  # 標籤會和每一個欄位比對
_KINDS = ("string", "number", "integer", "object")
_AMOUNT = re.compile(r"\d[\d,]*(?:\.\d+)?")


class Annotation:
    """這裡用到的 JSON Schema 子集，在讀頁面之前檢查。"""

    def __init__(self, given: Mapping[str, Any], option: str = OPTION):
        """`option`：schema 所在的請求欄位，供錯誤訊息使用。"""
        self.option = option
        wrapped = given.get("json_schema")
        schema = wrapped.get("schema") if isinstance(wrapped, Mapping) else None
        if given.get("type") != "json_schema" or not isinstance(schema, Mapping):
            raise self._refuse('{"type": "json_schema", "json_schema": {"name": ..., "schema": {...}}} is required')
        self.root = schema
        self.count = 0
        self.tree = self._node(schema, "", 0)
        if self.tree["kind"] != "object":
            raise self._refuse("the schema has to describe an object")

    def _refuse(self, why: str) -> HTTPException:
        return HTTPException(400, f"{self.option}: {why}")

    def _node(self, given: Any, path: str, depth: int) -> dict[str, Any]:
        """schema -> {kind, labels, enum, properties, rest}；無法由欄位填入的內容一律拒絕。"""
        self.count += 1
        if self.count > MAX_PROPERTIES or depth > MAX_DEPTH:
            raise self._refuse(f"up to {MAX_PROPERTIES} properties, nested up to {MAX_DEPTH} deep")
        schema = given
        labels = [schema.get(name) for name in ("title", "description")] if isinstance(schema, Mapping) else []
        for _ in range(MAX_DEPTH):  # SDK 輔助函式為選填值或巢狀值寫出的形式
            if not isinstance(schema, Mapping):
                break
            options = schema.get("anyOf") or schema.get("oneOf")
            if isinstance(options, list):
                options = [option for option in options if option != {"type": "null"}]
                schema = options[0] if len(options) == 1 else None
            elif isinstance(schema.get("$ref"), str):
                schema = self._definition(schema["$ref"])
            else:
                break
        where = path or "the schema"
        if not isinstance(schema, Mapping):
            raise self._refuse(f"{where}: one type is required")
        kinds = schema.get("type", "object" if "properties" in schema else "string")
        kinds = [kind for kind in (kinds if isinstance(kinds, list) else [kinds]) if kind != "null"]
        if len(kinds) != 1 or kinds[0] not in _KINDS:
            raise self._refuse(f"{where}: type has to be one of {', '.join(_KINDS)}; lists and checkboxes are not read as fields")
        node: dict[str, Any] = {"kind": kinds[0], "enum": schema.get("enum"),
                                "labels": [label[:MAX_LABEL] for label in labels if isinstance(label, str)]}
        if node["enum"] is not None and not isinstance(node["enum"], list):
            raise self._refuse(f"{where}: enum has to be a list")
        if node["kind"] == "object":
            properties, rest = schema.get("properties", {}), schema.get("additionalProperties")
            if not isinstance(properties, Mapping):
                raise self._refuse(f"{where}: properties has to be an object")
            node["properties"] = {name: self._node(part, f"{path}.{name}".lstrip("."), depth + 1)
                                  for name, part in properties.items()}
            # 沒有指名任何東西的物件，代表有什麼就要什麼
            if rest is None:
                rest = not properties
            node["rest"] = None if rest is False else self._node({} if rest is True else rest, f"{where} (others)",
                                                                 depth + 1)
            if node["rest"] and node["rest"]["kind"] == "object":
                raise self._refuse(f"{where}: additionalProperties cannot be objects")
        return node

    def _definition(self, reference: str) -> Any:
        found: Any = self.root
        for part in reference.removeprefix("#/").split("/"):
            found = found.get(part) if isinstance(found, Mapping) else None
        return found

    def fill(self, pages: Sequence[Mapping[str, Any]]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """-> (物件, 警告)"""
        fields = [{**field, "page": page["page"], "label": bare(field["key"])} for page in pages
                  for field in page["fields"]]
        filling = _Filling(fields, pages[0]["page"], _names(self.tree))
        return filling.object(self.tree, ""), filling.warnings


def _names(node: Mapping[str, Any]) -> set[str]:
    """所有被要求的標籤。"""
    found: set[str] = set()
    for name, part in node.get("properties", {}).items():
        found |= {bare(name), *map(bare, part["labels"])} | _names(part)
    return found


class _Filling:
    def __init__(self, fields: Sequence[dict[str, Any]], page: int, asked: set[str]):
        # 標籤排在上方的表格中，下一欄的標籤正好落在值應該在的位置
        self.fields = [field for field in fields if field["label"] and bare(field["value"]) not in asked]
        self.page = page
        self.used: list[dict[str, Any]] = []
        self.warnings: list[dict[str, Any]] = []

    def warn(self, code: str, path: str, field: Mapping[str, Any] | None = None, **more: Any) -> None:
        self.warnings.append({"page": field["page"] if field else self.page, "code": f"annotation_{code}",
                              "field": path, **more})

    def object(self, node: Mapping[str, Any], path: str) -> dict[str, Any]:
        out = {}
        for name, part in node["properties"].items():
            at = f"{path}.{name}".lstrip(".")
            out[name] = self.object(part, at) if part["kind"] == "object" else self.value(name, part, at)
        if node["rest"]:
            for field in [field for field in self.fields if field not in self.used]:
                if field["key"] not in out:
                    out[field["key"]] = self.convert(field, node["rest"], field["key"])
                elif field["value"]:
                    self.warn("repeated", field["key"], field)
        return out

    def value(self, name: str, node: Mapping[str, Any], path: str) -> Any:
        labels = [label for label in map(bare, (name, *node["labels"])) if label]
        for way in WAYS:
            for label in labels:
                hits = [field for field in self.fields if way(label, field["label"])]
                written = [field for field in hits if field["value"]] or hits[:1]
                if len({field["value"] for field in written}) > 1:
                    self.warn("ambiguous", path, written[0], labels=sorted({field["key"] for field in written}))
                    return None
                if written:
                    self.used += hits
                    if way is not equal:
                        self.warn("label", path, written[0], labels=[written[0]["key"]])
                    return self.convert(written[0], node, path)
        self.warn("missing", path)
        return None

    def convert(self, field: Mapping[str, Any], node: Mapping[str, Any], path: str) -> Any:
        """依要求的型別回傳欄位文字；型別不符時回傳 None 並加一則警告。"""
        text: str = field["value"]
        value: Any = text
        if node["kind"] != "string":
            value = _number(text, node["kind"] == "integer")
        if node["enum"] is not None:
            value = next((option for option in node["enum"] if option is not None and bare(option) == bare(value)), None)
        if value is None and text:
            self.warn("type", path, field)
        elif field["review"]:
            self.warn("review", path, field)
        return value


def _number(text: str, whole: bool) -> int | float | None:
    """文字（例如 "230 公斤"）中唯一的數字；有多個數字（例如日期）時回傳 None。"""
    plain = unicodedata.normalize("NFKC", text).strip()
    found = _AMOUNT.findall(plain)
    if len(found) != 1 or len(found[0]) > 15:  # 超過 15 位數時，JSON 數字會失去部分精度
        return None
    amount = float(found[0].replace(",", "")) * (-1 if plain.startswith("-") else 1)
    if amount.is_integer():
        return int(amount)
    return None if whole else amount
