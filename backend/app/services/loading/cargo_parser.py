"""Universal cargo parser: one core for every cargo table.

The three layers this module insists on, because collapsing them is what broke
every booking-note import before it:

    cargo line  ->  package group  ->  physical package

A line is one product: a drawing number, a quantity, a per-unit weight.  A group
is one set of goods sharing an outer package: the carton size, the carton count,
the gross weight of the group.  A physical package is what the solving engine
actually places.  A group of one carton holding three different drawings is ONE
package with three lines -- never three packages.

The four quantities the source can state are kept apart on purpose:

    item_quantity   20 台      how many units of product
    package_count    9 件      how many outer packages
    qty_per_package  —         units per package, only when the source says so
    container_count  1         how many containers

Nothing here guesses one from another.  When the source does not say, the field
stays empty and the shipment carries an issue describing what is missing.

Deterministic only: sheet scan, header aliases, merged-cell inheritance, column
arithmetic against the footer's own declared totals.  No model, no network.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from . import weight_semantics
from .excel_engine import (
    _FACTOR, _bool, _fill_key, _fill_merged_header, _infer_unit, _load_sheets,
    _merged_cell, _norm, _number, _unit,
)
from .manifest import CargoPackage
from .customer_rules import is_p_sales

# --------------------------------------------------------------------------
# Field dictionary
# --------------------------------------------------------------------------
# Split by *business meaning*, not by header text.  The previous dictionary had
# 数量 and 箱数/件数 in one bucket, which is why 包装件数 could never survive an
# import next to 数量: one of them had to lose.

FIELD_ALIASES: dict[str, tuple[str, ...]] = {
    # --- grouping -------------------------------------------------------
    "group_no": ("no", "no.", "序号", "编号", "组号", "箱号", "包装号", "外箱号",
                 "case no", "case no.", "case", "package no", "pkg no", "box no",
                 "item no", "group no", "carton no"),
    # --- line identity --------------------------------------------------
    "cargo_code": ("产品工号", "产品编号", "货号", "商品编号", "料号", "型号",
                   "item code", "item no.", "product code", "part no", "code", "p/no"),
    # ``包装名称`` is the goods column of the four-column standard template
    # (包装名称 / 尺寸 / 数量 / 总重量).  Without an exact alias it lost to the
    # bare ``包装`` prefix and became package_type, so a customer who typed the
    # goods name in that column saw ROW3 in the report instead of what they
    # wrote.  Exact match is checked before substring, so listing it here is
    # enough and no scoring rule has to change.
    "cargo_name": ("品名", "名称", "包装名称", "货物名称", "产品名称", "商品名称",
                   "货物描述", "description", "goods", "goods description",
                   "commodity", "product", "product name", "cargo description"),
    "drawing_no": ("图号", "图纸号", "drawing", "drawing no", "drawing number"),
    "material": ("材质", "材料", "material"),
    # --- quantities -----------------------------------------------------
    # P0-5 件数与商品数量分离： ``QTY/CTNS`` 是每箱支数，``TOTAL QTY`` 才是这一行
    # 的总支数。 前者按子串命中也落在 item_quantity 上，两者置信度相同、再按靠左
    # 优先，于是真正的总数列被挤掉，整票支数变成「每箱支数之和」—— 58 支而不是
    # 732 支。 给总数列加精确别名后它以 0.98 胜过 0.72 的子串命中，且不需要改动
    # 任何单位推断规则（每箱支数一旦被单位抬成 item_quantity，就会反压总数列）。
    "item_quantity": ("数量", "货物数量", "台数", "商品数量", "qty", "quantity",
                      "pcs", "pieces", "units",
                      "总数量", "合计数量", "total qty", "totalqty", "total quantity",
                      "qty total", "grand qty"),
    "package_count": ("包装件数", "包装数量", "箱数", "外箱数", "件数", "总件数",
                      "总箱数", "ctns", "cartons", "pkgs", "pkg", "packages",
                      "package count", "no. of packages", "no of packages",
                      "packing qty", "packing quantity"),
    "qty_per_package": ("每箱数量", "数量/箱", "每件数量", "qty/ctn", "qty per case",
                        "qty per carton", "pcs/ctn", "pcs/ctn.", "pcs per case",
                        "pcs per carton", "pcs/case", "qty/case"),
    # --- weights --------------------------------------------------------
    # ``N.W`` and ``TOTAL.W`` say "a weight", never which one.  They land on
    # the line-total field because that is the reading that does not scale a
    # number; the unit column then promotes or holds them (see _upgrade_field).
    "piece_net_weight": ("净重 kg/台", "净重kg/台", "单件净重", "单台净重", "每件净重",
                         "n.w./pc", "n.w/pc", "nw/pc", "kg/pc", "kg/pcs", "kgpc", "kgpcs",
                         "net weight/pc", "net weight per pc", "per pc net weight"),
    "line_net_weight": ("净重kg", "净重 kg", "行净重", "净重合计", "净重",
                        "line n.w.", "line net weight", "net weight",
                        "total n.w.", "total net weight", "nw", "n.w", "netw",
                        "totalw", "total w.", "total weight"),
    "package_net_weight": ("净重/箱", "每箱净重", "n.w./ctn", "nw/ctn", "n.w./case",
                           "net weight/ctn", "net weight per carton"),
    "group_gross_weight": ("毛重kg", "毛重 kg", "毛重", "组毛重", "g.w.", "gross weight",
                           "gw", "total gross weight", "package g.w."),
    # A row total that says what it adds up but not what it measures:
    # ``小计重量 (kg)``.  It is a usable planning mass and it is NOT a gross
    # weight declaration, so it gets its own field instead of borrowing one of
    # the two above and inheriting a label the sheet never wrote.
    #
    # ``总重量`` belongs here for the same reason: the standard template writes a
    # per-row total under that heading without saying net or gross.  Bare ``总重``
    # is deliberately NOT listed -- two characters long, it would also swallow a
    # column that repeats the shipment total on every row, and reading a whole
    # shipment's tonnage as one carton's weight is a much worse error than
    # missing the column.
    "line_total_weight": ("小计重量", "重量小计", "行重量", "行重量合计", "小计重量kg",
                          "总重量", "总重量kg", "总重量 kg",
                          "line total weight", "row total weight", "subtotal weight"),
    "package_gross_weight": ("每箱毛重", "毛重/箱", "g.w./ctn", "gw/ctn", "g.w./case",
                             "gross weight/ctn", "gross weight per carton",
                             "g.w. per package"),
    # --- dimensions -----------------------------------------------------
    "dimensions": ("包装箱尺寸", "包装尺寸", "外包装尺寸", "箱体尺寸", "尺寸", "规格尺寸",
                   "长宽高", "dimensions", "dimension", "size", "measurement",
                   "carton size", "box size", "packing size", "l*w*h"),
    "length_mm": ("长", "长度", "length", "l(mm)", "长mm", "长cm", "carton length"),
    "width_mm": ("宽", "宽度", "width", "w(mm)", "宽mm", "宽cm", "carton width"),
    "height_mm": ("高", "高度", "height", "h(mm)", "高mm", "高cm", "carton height"),
    # --- volume ---------------------------------------------------------
    "volume_per_package": ("体积/箱", "每箱体积", "单箱体积", "体积/件",
                           "cbm/ctn", "cbm/carton", "cbm/pkg", "volume/ctn",
                           "volume per carton", "cbm per carton"),
    "volume_total": ("体积合计", "总体积", "体积m3", "体积m³", "体积", "cbm",
                     "total cbm", "total volume", "volume", "measurement"),
    # --- packaging text -------------------------------------------------
    "packing_note": ("包装说明", "包装备注", "packing note", "packing remarks",
                     "packing instruction"),
    "package_type": ("包装", "包装方式", "包装类型", "package type", "packing",
                     "pack type"),
    # --- misc -----------------------------------------------------------
    "marks": ("唛头", "marks", "mark", "shipping marks"),
    "remarks": ("备注", "说明", "remark", "remarks", "note"),
    "destination": ("目的港", "目的地", "destination", "port of discharge", "pod"),
    "trade_term": ("贸易方式", "貿易方式", "trade term", "terms"),
    "supplier": ("供应商", "厂家", "工厂", "supplier", "vendor", "factory"),
    "max_top_load_kg": ("允许顶载", "最大顶载", "顶载", "承重", "max top load",
                        "top load", "allowable top load"),
    "max_stack_layers": ("最大堆叠层数", "堆码层数", "最大层数", "max stack layers",
                         "max layers"),
    "can_rotate": ("可旋转", "允许旋转", "rotate", "rotatable"),
    "can_stack": ("可堆码", "允许堆码", "堆码", "stackable", "can stack"),
    "fragile": ("易碎", "fragile"),
}

#: Header text that names a total rather than a cargo line.
TOTAL_KEYWORD = re.compile(
    r"(合计|总计|小计|总计|总数量|总重量|总额|total|subtotal|grand\s*total|sum)", re.I)
#: A cell that is *only* a total label.  "TOTAL SEAL KIT" is a product;
#: "TOTAL:" on a footer line is arithmetic, and counting it as cargo is how a
#: shipment grew a phantom package.
_TOTAL_LABEL = re.compile(
    r"^\s*(?:total|sub\s*total|subtotal|grand\s*total|合计|总计|小计|共计)\s*[:：]?\s*$", re.I)
#: Header text that introduces the container block.
CONTAINER_KEYWORD = re.compile(r"(集装箱|货柜|柜型|箱型|container|cntr)", re.I)
#: Headers that count packing parts, not goods.  "箱子清单数量" is how many
#: brackets and boards go inside the crate; reading it as the quantity turns a
#: 22-carton shipment into 22 cartons of nothing.
_IGNORE_HEADER = re.compile(r"(清单数量|配件数量|箱重|箱体重量|package\s*weight)", re.I)

#: How much each field counts when scoring a candidate header row.
_CORE_FIELDS = {"cargo_name", "dimensions", "length_mm", "width_mm", "height_mm",
                "item_quantity", "package_count"}
_LINE_IDENTITY = ("cargo_code", "cargo_name", "drawing_no")

#: Column order used when two headers compete for one field.  A more specific
#: header (包装件数) always beats a generic one (数量) on the same field.
_LONGEST_FIRST = sorted(
    ((_norm(alias), fld) for fld, aliases in FIELD_ALIASES.items() for alias in aliases),
    key=lambda pair: len(pair[0]), reverse=True,
)

#: Header spellings seen on real customer sheets that are one or two letters off
#: a known alias, mapped to the *canonical* alias they meant.
#:
#: This is deliberately an explicit table and NOT fuzzy matching.  Short headers
#: (``SIZE``, ``QTY``, ``PKG``) are one edit away from ordinary words (``SITE``,
#: ``QTF``), so a distance-based matcher would silently accept the wrong column.
#: Every entry below was observed in a real workbook:
#:
#: * ``DECSRICTIONS`` — 锦州澳利 packing lists (4 files, 2026).  Without this the
#:   column produced no cargo_name, ``_LINE_IDENTITY`` stayed empty and the whole
#:   sheet was rejected as NO_CARGO_ROWS.
#: * the rest are transposition/omission variants of the same words.
_SPELLING_FIXES: dict[str, str] = {
    "decsrictions": "description",
    "descrictions": "description",
    "desciptions": "description",
    "descripitons": "description",
    "descprition": "description",
    "measurment": "measurement",
    "dimesion": "dimension",
    "dimmension": "dimension",
    "quantiy": "quantity",
    "quanity": "quantity",
    "wieght": "weight",
    "weigth": "weight",
    "packinglist": "packing list",
}


def _fix_spelling(text: str) -> str:
    """Correct a known misspelling; return the input untouched otherwise."""
    return _SPELLING_FIXES.get(text, text)


def _match(label: Any) -> tuple[str, float] | None:
    """Map one header cell to a field, exact match before substring.

    On a partial match the *more qualified* header wins: ``每箱毛重 kg`` must be
    read as the weight of one carton, not as the bare ``毛重 kg`` group total,
    and dropping the qualifier is what turns a per-carton weight into a group
    total that may not be divided.  Longer alias first, then the alias that
    starts leftmost -- i.e. the one that keeps the qualifier in front.
    """
    text = _norm(label)
    if not text:
        return None
    for alias, fld in _LONGEST_FIRST:
        if text == alias:
            return fld, 0.98
    best: tuple[tuple[int, int], str] | None = None
    for alias, fld in _LONGEST_FIRST:
        if len(alias) < 2:
            continue
        index = text.find(alias)
        if index < 0:
            continue
        key = (-len(alias), index)
        if best is None or key < best[0]:
            best = (key, fld)
    return (best[1], 0.72) if best else None


# --------------------------------------------------------------------------
# Units: what one column's numbers are counted in
# --------------------------------------------------------------------------
# A packing list states units in three different places, and a parser that
# reads only the first misses most of the sheets in the wild:
#
#   1. inside the header text      "净重 kg/台"                  (SampleShipper)
#   2. on a unit row under it      header "N.W" / next row "KG/PC"
#   3. in a per-row unit column    "44.5 | KG/PC | 20 | PCS"    (Demo)
#
# The unit is not decoration.  Demo merges ONE header, "QTY.PER CASE",
# across four columns; the cells underneath read 20 PCS and 1 PKG.  Headed in
# PCS it is a piece count, headed in PKG it is a package count.  Only the unit
# tells them apart -- which is why the old engine read that sheet correctly
# (it had _augment_unit_columns) and the universal core, reading headers alone,
# produced 81 empty groups with no weight.

#: Vocabulary for a pure unit cell.  Word -> (normalized, kind).
_UNIT_WORDS: dict[str, tuple[str, str]] = {}
for _word in ("kg", "kgs", "千克", "公斤", "kilogram", "kilograms"):
    _UNIT_WORDS[_word] = ("kg", "weight")
for _word in ("pcs", "pc", "piece", "pieces", "unit", "units", "set", "sets",
              "台", "个", "只", "支", "套", "把", "枚", "件数"):
    _UNIT_WORDS[_word] = ("pcs", "count")
for _word in ("pkg", "pkgs", "package", "packages", "ctn", "ctns", "carton",
              "cartons", "case", "cases", "box", "boxes", "箱", "件", "包", "托盘"):
    _UNIT_WORDS[_word] = ("pkg", "packing")
for _word in ("cbm", "m3", "m³", "立方米", "方"):
    _UNIT_WORDS[_word] = ("cbm", "volume")
for _word, _normalized in (("mm", "mm"), ("毫米", "mm"), ("cm", "cm"),
                           ("厘米", "cm"), ("in", "in"), ("inch", "in"),
                           ("英寸", "in")):
    _UNIT_WORDS[_word] = (_normalized, "length")

_UNIT_SEP = re.compile(r"\s*(?:/|per\b|每)\s*", re.I)
_UNIT_STRIP = " \t.·()（）[]【】:：,，"

#: "kg/台", "KG/PC", "KG/PKG" -- a weight with a per-what suffix.
_HEADER_WEIGHT_RATIO = re.compile(
    r"(?:kg|kgs|千克|公斤)\s*(?:/|per\s*|每)\s*"
    r"(台|件|个|只|支|套|pcs?|pieces?|箱|包|pkg|pkgs|ctns?|cartons?|cases?)", re.I)
_HEADER_WEIGHT_PLAIN = re.compile(r"(?<![a-z])(?:kg|kgs|千克|公斤)(?![a-z])", re.I)
_HEADER_VOLUME = re.compile(r"(?<![a-z])(?:cbm|m3|m³|立方米)(?![a-z])", re.I)


def _unit_token(value: Any) -> tuple[str, str, float] | None:
    """Read one cell as a pure unit token.  Numbers and prose return None.

    The length cap and the digit test matter: they are what stop a product
    code ("KG-1234") or a size ("1360*780*530") from being mistaken for a unit
    and declaring a whole column to be unit-only.
    """
    text = str(value or "").strip()
    if not text or len(text) > 14 or re.search(r"\d", text):
        return None
    parts = [part.strip(_UNIT_STRIP) for part in _UNIT_SEP.split(text.lower())]
    parts = [part for part in parts if part]
    if not parts or len(parts) > 2:
        return None
    hits = [_UNIT_WORDS.get(part) for part in parts]
    if any(hit is None for hit in hits):
        return None
    if len(hits) == 1:
        normalized, kind = hits[0]
        # A bare 件 is ambiguous between "pieces" and "packages"; it is read as
        # a package only at low confidence, so the header can still outvote it.
        ambiguous = normalized == "pkg" and len(parts[0]) <= 1
        return normalized, kind, 0.6 if ambiguous else 0.9
    first, second = hits
    if first[1] == "weight" and second[1] == "count":
        return "kg/pc", "weight", 0.95
    if first[1] == "weight" and second[1] == "packing":
        return "kg/pkg", "weight", 0.95
    return None


def _unit_from_header(text: Any) -> tuple[str, str, float] | None:
    """A unit written inside the header itself: 净重 kg/台, 毛重 kg, 体积 M3."""
    raw = str(text or "")
    if not raw:
        return None
    match = _HEADER_WEIGHT_RATIO.search(raw)
    if match:
        tail = _UNIT_WORDS.get(match.group(1).lower())
        if tail and tail[1] == "packing":
            return "kg/pkg", "weight", 0.9
        if tail and tail[1] == "count":
            return "kg/pc", "weight", 0.9
    if _HEADER_WEIGHT_PLAIN.search(raw):
        return "kg", "weight", 0.85
    if _HEADER_VOLUME.search(raw):
        return "cbm", "volume", 0.85
    return None


@dataclass
class ColumnUnit:
    """One column's unit, where the evidence sits, and how sure we are."""

    column: int
    unit_raw: str | None
    normalized_unit: str | None
    unit_kind: str | None
    method: str
    confidence: float
    source_cells: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "column": _col_letter(self.column),
            "unit_raw": self.unit_raw,
            "normalized_unit": self.normalized_unit,
            "unit_kind": self.unit_kind,
            "mapping_method": self.method,
            "confidence": round(self.confidence, 2),
            "source_cells": self.source_cells,
        }


#: A unit row sits immediately under the header; beyond three rows it is a
#: sub-header or prose, not a unit line.
_UNIT_ROW_OFFSETS = 3


def _unit_row(sheet: dict, header_row: int, width: int) -> tuple[int, dict[int, tuple[str, str, float]]] | None:
    """A row under the header whose cells are nothing but units.

    It is skipped by the cargo scan for the same reason a totals row is: it
    states what a column counts, never how many pieces are in it.
    """
    for offset in range(1, _UNIT_ROW_OFFSETS + 1):
        row = header_row + offset
        if row >= len(sheet["rows"]):
            return None
        line = sheet["rows"][row]
        cells = [(col, line[col]) for col in range(min(width, len(line)))
                 if not _is_blank(line[col])]
        if len(cells) < 2:
            continue
        tokens: dict[int, tuple[str, str, float]] = {}
        for col, value in cells:
            token = _unit_token(value)
            if token:
                tokens[col] = token
        if len(tokens) >= max(2, int(len(cells) * 0.6)):
            return row, tokens
    return None


def _data_unit_columns(sheet: dict, rows: list[int], width: int
                       ) -> dict[int, tuple[str, str, float]]:
    """Columns that hold units rather than values (``value | unit | value …``).

    The test is threefold so a text column cannot pass it: most cells must be
    pure unit tokens, the column must be tall enough to judge, and the column
    to its left must carry the numbers those units belong to.
    """
    found: dict[int, tuple[str, str, float]] = {}
    sample = rows[:16]
    if len(sample) < 3:
        return found
    for col in range(1, width):
        # Merged unit cells inherit down their block: one "PCS" covering five
        # rows states the unit for all five, which is how a sheet avoids
        # repeating the word on every line.
        values = [_cell(sheet, row, col) for row in sample]
        values = [value for value in values if not _is_blank(value)]
        if len(values) < 3:
            continue
        tokens = [token for token in (_unit_token(value) for value in values) if token]
        threshold = max(3, int(len(values) * 0.6))
        if len(tokens) < threshold:
            continue
        numeric_holders = sum(1 for row in sample
                              if _number(_cell(sheet, row, col - 1)) is not None)
        if numeric_holders < threshold:
            continue
        counts: dict[tuple[str, str, float], int] = {}
        for token in tokens:
            counts[token] = counts.get(token, 0) + 1
        found[col] = max(counts.items(), key=lambda pair: pair[1])[0]
    return found


def _column_units(sheet: dict, header_row: int, data_rows: list[int], width: int
                  ) -> tuple[dict[int, ColumnUnit], set[int], int | None]:
    """Resolve every column's unit; return (by value column, unit-only columns, unit row).

    Precedence follows how hard the evidence is: a column of repeated unit
    cells beats a unit row, which beats a unit written inside the header.
    """
    units: dict[int, ColumnUnit] = {}
    unit_only: set[int] = set()

    header_row_values = _fill_merged_header(sheet, header_row, width)
    for col in range(width):
        token = _unit_from_header(header_row_values[col])
        if token:
            units[col] = ColumnUnit(col, str(header_row_values[col] or "").strip() or None,
                                    token[0], token[1], "header_inline", token[2],
                                    [f"{_col_letter(col)}{header_row + 1}"])

    located = _unit_row(sheet, header_row, width)
    unit_row_index = located[0] if located else None
    if located:
        for col, token in located[1].items():
            units[col] = ColumnUnit(col, str(_own_value(sheet, located[0], col) or "").strip(),
                                    token[0], token[1], "unit_row", round(token[2] * 0.95, 3),
                                    [f"{_col_letter(col)}{located[0] + 1}"])

    probe = [row for row in data_rows if row != unit_row_index]
    for col, token in _data_unit_columns(sheet, probe, width).items():
        holder = col - 1
        units[holder] = ColumnUnit(
            holder, str(_own_value(sheet, probe[0], col) or "").strip(),
            token[0], token[1], "data_unit_column", token[2],
            [f"{_col_letter(col)}{row + 1}" for row in probe[:3]])
        unit_only.add(col)
        units.pop(col, None)
    return units, unit_only, unit_row_index


#: Fields whose meaning the unit can sharpen, and the sharper field it names.
_WEIGHT_FIELDS = ("piece_net_weight", "line_net_weight", "package_net_weight")


def _upgrade_field(field: str, unit: ColumnUnit | None) -> tuple[str, str, float]:
    """What a column means once its unit is known.

    ``QTY.PER CASE`` is a piece count in PCS and a package count in PKG; ``N.W``
    in KG/PC is a per-piece weight and in KG a line total.  The header names the
    quantity, the unit names its denominator.
    """
    if unit is None or not unit.normalized_unit:
        return field, "header_only", 0.0
    normalized = unit.normalized_unit
    kind = unit.unit_kind
    if field in _WEIGHT_FIELDS:
        if normalized == "kg/pc":
            return "piece_net_weight", "unit_says_per_piece", unit.confidence
        if normalized == "kg/pkg":
            return "package_net_weight", "unit_says_per_package", unit.confidence
        if normalized == "kg":
            return "line_net_weight", "unit_says_line_total", unit.confidence
    if field in ("item_quantity", "qty_per_package"):
        if kind == "packing":
            return "package_count", "unit_says_package", unit.confidence
        if kind == "count":
            return "item_quantity", "unit_says_piece", unit.confidence
    if field == "package_count" and kind == "count":
        return "item_quantity", "unit_says_piece", unit.confidence
    if field == "group_gross_weight" and normalized == "kg/pkg":
        return "package_gross_weight", "unit_says_per_package", unit.confidence
    return field, "header_only", 0.0


# --------------------------------------------------------------------------
# Standardized shapes
# --------------------------------------------------------------------------

@dataclass
class Evidence:
    """Where one standardized value came from."""

    field_name: str
    column: str | None
    header: str | None
    raw_value: Any
    source_row: int
    method: str = "alias"
    confidence: float = 0.9
    inherited_from: int | None = None

    def to_dict(self) -> dict:
        return {
            "field": self.field_name, "column": self.column, "header": self.header,
            "raw_value": self.raw_value, "source_row": self.source_row,
            "method": self.method, "confidence": self.confidence,
            "inherited_from": self.inherited_from,
        }


@dataclass
class CargoLine:
    """One product line.  Never a package."""

    source_row: int
    group_key: str | None
    cargo_name: str | None
    cargo_code: str | None
    drawing_no: str | None
    material: str | None
    item_quantity: float | None
    item_unit: str | None
    piece_net_weight_kg: float | None
    line_net_weight_kg: float | None
    raw: dict = field(default_factory=dict)
    evidence: list[Evidence] = field(default_factory=list)
    inherited_fields: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "source_row": self.source_row, "group_key": self.group_key,
            "cargo_name": self.cargo_name, "cargo_code": self.cargo_code,
            "drawing_no": self.drawing_no, "material": self.material,
            "item_quantity": self.item_quantity, "item_unit": self.item_unit,
            "piece_net_weight_kg": self.piece_net_weight_kg,
            "line_net_weight_kg": self.line_net_weight_kg,
            "raw": self.raw, "inherited_fields": self.inherited_fields,
            "evidence": [e.to_dict() for e in self.evidence],
        }


@dataclass
class PackageGroup:
    """One outer-package set: N cartons of one size, holding M product lines."""

    group_key: str
    group_label: str
    package_count: float | None
    package_unit: str
    package_count_anchor_row: int | None
    qty_per_package: float | None
    length_mm: float | None
    width_mm: float | None
    height_mm: float | None
    dimension_basis: str
    dimension_source_row: int | None
    volume_per_package_m3: float | None
    volume_basis: str
    net_weight_total_kg: float | None
    gross_weight_total_kg: float | None
    gross_weight_basis: str
    planning_mass_kg: float | None
    planning_mass_basis: str
    packing_note_raw: str | None
    package_type: str | None
    lines: list[CargoLine] = field(default_factory=list)
    evidence: list[Evidence] = field(default_factory=list)
    issues: list[dict] = field(default_factory=list)
    #: Load constraints the sheet states for this package.  ``None`` means the
    #: source said nothing, which is not the same as "not stackable": the
    #: solver treats an unknown as unknown, and the customer rules decide.
    stackable: bool | None = None
    stackable_known: bool = False
    fragile: bool = False
    can_rotate_90: bool = True
    max_top_load_kg: float | None = None
    max_stack_layers: int | None = None
    constraint_source_row: int | None = None
    #: The cell fill behind this group, when the sheet colours its rows.  The
    #: customer rules read it (``color_group_map``), so dropping it silently
    #: changes how a customer's own colour rules pack the container.
    color_group: str | None = None
    #: 件数从哪来。 ``declared`` = 表里写了；``implied_single_package`` = 表里
    #: 没有件数列，按「一行一件外包装」规划。 P0-6 未知件数：1.0 是占位、不是
    #: 声明，下游必须能区分「已知 1 件」和「件数未知」，不能把 UNKNOWN 当成已知
    #: 件数去叠层或配载。
    package_count_basis: str = "declared"
    #: 这一组来自哪张工作表。 合并多张箱单时，``package_count_anchor_row`` 只是
    #: 一个行号：两张表各自的第 18 行会被当成同一个合并件数单元格，把两张表的
    #: 货物折成「一个外包装」。 行号只有配上表名才是身份。
    source_sheet: str | None = None

    @property
    def item_quantity(self) -> float | None:
        values = [line.item_quantity for line in self.lines if line.item_quantity is not None]
        return round(sum(values), 6) if values else None

    @property
    def computed_volume_m3(self) -> float | None:
        if not (self.length_mm and self.width_mm and self.height_mm):
            return None
        return self.length_mm * self.width_mm * self.height_mm / 1e9

    def to_dict(self) -> dict:
        return {
            "group_key": self.group_key, "group_label": self.group_label,
            "package_count": self.package_count, "package_unit": self.package_unit,
            "package_count_anchor_row": self.package_count_anchor_row,
            "package_count_basis": self.package_count_basis,
            "source_sheet": self.source_sheet,
            "qty_per_package": self.qty_per_package,
            "item_quantity": self.item_quantity,
            "length_mm": self.length_mm, "width_mm": self.width_mm,
            "height_mm": self.height_mm, "dimension_basis": self.dimension_basis,
            "dimension_source_row": self.dimension_source_row,
            "volume_per_package_m3": self.volume_per_package_m3,
            "computed_volume_m3": self.computed_volume_m3,
            "volume_basis": self.volume_basis,
            "net_weight_total_kg": self.net_weight_total_kg,
            "gross_weight_total_kg": self.gross_weight_total_kg,
            "gross_weight_basis": self.gross_weight_basis,
            "planning_mass_kg": self.planning_mass_kg,
            "planning_mass_basis": self.planning_mass_basis,
            "packing_note_raw": self.packing_note_raw,
            "package_type": self.package_type,
            "lines": [line.to_dict() for line in self.lines],
            "stackable": self.stackable,
            "stackable_known": self.stackable_known,
            "fragile": self.fragile,
            "can_rotate_90": self.can_rotate_90,
            "max_top_load_kg": self.max_top_load_kg,
            "max_stack_layers": self.max_stack_layers,
            "constraint_source_row": self.constraint_source_row,
            "color_group": self.color_group,
            "source_sheet": self.source_sheet,
            "issues": self.issues,
        }


@dataclass
class Shipment:
    file_name: str
    sheet_name: str
    header_row: int
    mapping: dict
    columns: list
    groups: list[PackageGroup]
    issues: list[dict]
    declared: dict
    container: dict
    sheets: list
    status: str = "READY"
    #: Sheets beyond the primary one that contributed goods, in read order.
    #: A workbook may hold one cargo table per sheet; the adapter records them
    #: so the response can say which tables were combined.
    extra_sheets: list[str] = field(default_factory=list)
    #: The sheet's own company block, above the header.  It is how a customer
    #: profile recognises its own documents; nothing is inferred from a name
    #: that is only similar.
    company_text: str = ""
    #: ``"gross"`` when a customer profile re-labelled the single weight column,
    #: ``None`` for the default net reading.
    weight_basis: str | None = None
    weight_basis_receipt: dict = field(default_factory=dict)

    def families(self) -> list[dict]:
        """Groups folded into the outer packages they physically share.

        Two CASE numbers can sit inside one carton: Demo writes ``DLLS-1``
        and ``DLLS-2`` on two lines whose package count and size are merged
        cells spanning both rows.  The sheet is saying "one carton, two
        drawings", so the two groups are one package family.  Folding them is
        not a fix-up to reach a total -- it is reading the merge the sheet drew.
        """
        families: list[dict] = []
        index: dict[str, int] = {}
        for group in self.groups:
            # 合并多张工作表之后，行号不再唯一：两张表各自的第 18 行不是同一个
            # 合并单元格。 表名必须进键，否则跨表的两组货会被折成一个外包装。
            key = (f"anchor:{group.source_sheet or self.sheet_name}"
                   f"!{group.package_count_anchor_row}"
                   if group.package_count_anchor_row is not None
                   else f"group:{group.group_key}")
            if key in index:
                families[index[key]]["groups"].append(group)
                continue
            index[key] = len(families)
            families.append({"key": key, "count": group.package_count or 1.0,
                             "groups": [group]})
        return families

    def totals(self) -> dict:
        item_quantity = sum(group.item_quantity or 0 for group in self.groups)
        families = self.families()
        # The declared carton count is a physical count: two CASE numbers
        # sharing one count cell are one carton, so summing groups would
        # report 81 where the footer says 80.
        package_count = sum(entry["count"] for entry in families)
        nets = [group.net_weight_total_kg for group in self.groups
                if group.net_weight_total_kg is not None]
        grosses = [group.gross_weight_total_kg for group in self.groups
                   if group.gross_weight_total_kg is not None]
        # No weight anywhere stays None.  A zero would read as "weighed at
        # nothing" and would quietly pass every payload check.
        net = round(sum(nets), 3) if nets else None
        gross = round(sum(grosses), 3) if grosses else None
        volume = 0.0
        for entry in families:
            family_volume = 0.0
            for group in entry["groups"]:
                # One package family has one size; the declared per-package
                # volume wins over the arithmetic, as it always has.
                if family_volume:
                    break
                if group.volume_per_package_m3 is not None:
                    family_volume = group.volume_per_package_m3
                elif group.computed_volume_m3 is not None:
                    family_volume = group.computed_volume_m3
            volume += family_volume * entry["count"]
        return {
            "item_quantity": round(item_quantity, 6),
            "package_count": round(package_count, 6),
            "net_weight_kg": net,
            "gross_weight_kg": gross,
            "volume_m3": round(volume, 6),
            "line_count": sum(len(group.lines) for group in self.groups),
            "group_count": len(self.groups),
            # Three counts, three questions.  A shipment can have 82 goods
            # lines in 81 groups inside 80 cartons, and collapsing any two of
            # these numbers hides a real disagreement.
            "cargo_item_line_count": sum(len(group.lines) for group in self.groups),
            "package_group_count": len(self.groups),
            "physical_package_count": round(package_count, 6),
        }

    def volume_reconciliation(self) -> dict:
        """Three volume totals that must all survive, and why they differ.

        The source states a size on every goods line.  A carton holding three
        drawings therefore states its size three times, so summing the rows
        counts that carton three times.  Loading needs the physical volume --
        the carton once -- while a check against the sheet needs the row sum.
        Neither is corrected into the other.
        """
        physical = round(self.totals()["volume_m3"], 6)
        row_total = 0.0
        rows_with_size = 0
        for group in self.groups:
            size = group.volume_per_package_m3
            if size is None:
                size = group.computed_volume_m3
            if size is None:
                continue
            row_total += size * len(group.lines)
            rows_with_size += len(group.lines)

        # Which boxes the row sum counts more than once.  Two shapes do it: one
        # group holding several goods lines, and several groups sharing one
        # physical package (Demo's DLLS-1/DLLS-2).  Grouping by the count
        # anchor sees both; grouping by group alone would report one and miss
        # the other, leaving 0.2535 m³ unexplained.
        families: dict[str, list] = {}
        for group in self.groups:
            anchor = group.package_count_anchor_row or group.group_key
            families.setdefault(str(anchor), []).append(group)
        counted_twice: list[dict] = []
        for members in families.values():
            size = None
            for member in members:
                size = member.volume_per_package_m3 or member.computed_volume_m3
                if size is not None:
                    break
            if size is None:
                continue
            lines = sum(len(member.lines) for member in members)
            if lines < 2:
                continue
            counted_twice.append({
                "group_key": members[0].group_key,
                "group_keys": [member.group_key for member in members],
                "cell": _volume_cell(members) or _dimension_cell(members),
                "line_rows": [line.source_row for member in members
                              for line in member.lines],
                "line_count": lines,
                "volume_per_package_m3": size,
                "extra_m3": round(size * (lines - 1), 6),
                "reason": ("multi_line_package" if len(members) == 1
                           else "shared_package_family"),
            })
        row_total = round(row_total, 6) if rows_with_size else None
        difference = (round(row_total - physical, 6)
                      if row_total is not None else None)
        if row_total is None:
            status = "NOT_COMPARABLE"
        elif abs(difference or 0) <= max(0.0005, physical * 0.001):
            status = "AGREES"
        elif (difference or 0) > 0:
            status = "ROW_SUM_OVERCOUNTS_MULTI_LINE_PACKAGES"
        else:
            status = "PHYSICAL_EXCEEDS_ROW_SUM"
        # A third number, kept apart from the other two: what the shipment
        # itself declares (the footer's 体积合计).  It is evidence, not a total
        # to be recomputed -- when it disagrees with the physical volume, the
        # disagreement is the finding.
        physical_count = self.totals()["physical_package_count"]
        declared = self.declared.get("volume_total")
        declared_cell = (self.declared.get("volume_per_package_cell")
                         or self.declared.get("volume_total_cell"))
        if declared is None:
            declared_status = "NOT_DECLARED"
        elif abs(declared - physical) <= max(0.0005, physical * 0.001):
            declared_status = "DECLARED_AGREES_WITH_PHYSICAL"
        else:
            declared_status = "DECLARED_DIFFERS_FROM_PHYSICAL"
        return {
            "source_row_volume_total_m3": row_total,
            "physical_package_volume_total_m3": physical,
            "shipment_declared_volume_total_m3": declared,
            "shipment_declared_volume_cell": declared_cell,
            "volume_reconciliation_difference_m3": difference,
            "volume_reconciliation_status": status,
            "declared_vs_physical_status": declared_status,
            "row_overcount_m3": (round(difference, 6)
                                 if difference and difference > 0 else 0.0),
            "duplicate_row_count": int(round(rows_with_size - physical_count)),
            "counted_twice_groups": counted_twice,
            "rows_with_declared_size": rows_with_size,
            "physical_package_count": int(round(self.totals()["physical_package_count"])),
            "note": (
                "逐行体积把「一件包装含多条明细」按明细行数重复计入；"
                "物理包装体积按每个外包装只计一次；整票申报体积是表尾自己写的合计。"
                "装柜空间使用物理包装体积，与源表核对使用逐行体积，表尾合计用作证据，"
                "三者均保留、不调平。"
            ),
        }

    def to_dict(self) -> dict:
        return {
            "file_name": self.file_name, "sheet_name": self.sheet_name,
            "header_row": self.header_row, "mapping": self.mapping,
            "columns": self.columns, "status": self.status,
            "groups": [group.to_dict() for group in self.groups],
            "issues": self.issues, "declared": self.declared,
            "container": self.container, "sheets": self.sheets,
            "totals": self.totals(),
            "volume_reconciliation": self.volume_reconciliation(),
        }

    def cargo_lines(self) -> list[dict]:
        """Every goods line, flattened, with where it came from.

        The confirmation screen's first view is this list: a line is never
        hidden because it was folded into a package group.
        """
        out = []
        for group in self.groups:
            for line in group.lines:
                out.append({
                    **line.to_dict(),
                    "file_name": self.file_name,
                    "sheet_name": self.sheet_name,
                    "package_group_key": group.group_key,
                    "package_count": group.package_count,
                    "package_count_anchor_row": group.package_count_anchor_row,
                    "length_mm": group.length_mm, "width_mm": group.width_mm,
                    "height_mm": group.height_mm,
                })
        return out


# --------------------------------------------------------------------------
# Structure: which sheet, which row is the header, where does data stop
# --------------------------------------------------------------------------

def _column_candidates(sheet: dict, index: int, width: int) -> list[tuple[int, str, float, str]]:
    """Every header cell that names a field, before any competition is settled."""
    row = _fill_merged_header(sheet, index, width)
    found = []
    for col, value in enumerate(row):
        label = str(value or "").strip()
        if not label:
            continue
        if _IGNORE_HEADER.search(label):
            continue
        match = _match(value)
        if match:
            found.append((col, match[0], match[1], label))
    return found


def _assign_columns(candidates: list[tuple[int, str, float, str]],
                    units: dict[int, ColumnUnit], unit_only: set[int]
                    ) -> tuple[dict[str, int], dict[int, str], dict[str, float], dict[str, str]]:
    """One field per column, after the units have had their say.

    A field can only come from one column.  Keep the more certain header; on a
    tie keep the leftmost, which is the convention every packing list follows.
    """
    ranked = []
    for col, field, conf, label in candidates:
        if col in unit_only:
            continue
        final, method, boost = _upgrade_field(field, units.get(col))
        ranked.append((col, final, conf, label, method, boost))
    ranked.sort(key=lambda item: (-item[2], item[0]))
    mapping: dict[str, int] = {}
    labels: dict[int, str] = {}
    confidence: dict[str, float] = {}
    methods: dict[str, str] = {}
    for col, field, conf, label, method, boost in ranked:
        if field in mapping:
            continue
        mapping[field] = col
        labels[col] = label
        confidence[field] = round(min(0.99, conf + 0.02), 3) if boost else conf
        methods[field] = method
    return mapping, labels, confidence, methods


def _size_column_swap(sheet: dict, header_row: int, mapping: dict[str, int],
                      labels: dict[int, str], confidence: dict[str, float],
                      methods: dict[str, str],
                      candidates: list[tuple[int, str, float, str]],
                      unit_only: set[int]) -> tuple[dict, dict, dict, dict]:
    """A column headed 体积 can hold ``920*670*450`` rather than a number.

    Chinese packing lists often head the size expression 体积 (or 规格) and put
    the cubic metres in the next column.  Reading the triplet column as a volume
    would take 920 as 920 m³; reading it as a size is what the cell says.  The
    swap only happens when the cells actually parse as a triplet, and only if no
    other column already holds the size -- otherwise it is a real volume column
    and is left alone.
    """
    if "dimensions" in mapping:
        return mapping, labels, confidence, methods
    for field in ("volume_total", "volume_per_package"):
        col = mapping.get(field)
        if col is None or col in unit_only:
            continue
        probe = [_own_value(sheet, row, col)
                 for row in range(header_row + 1, min(header_row + 9, len(sheet["rows"])))]
        probe = [value for value in probe if not _is_blank(value)]
        if len(probe) < 2:
            continue
        sized = sum(1 for value in probe if _dimension_triplet(value))
        if sized < max(2, int(len(probe) * 0.6)):
            continue
        del mapping[field]
        mapping["dimensions"] = col
        confidence["dimensions"] = 0.9
        methods["dimensions"] = "size_triplet_in_volume_column"
        for other_col, other_field, other_conf, other_label in sorted(candidates):
            if other_col in unit_only or other_col in mapping.values():
                continue
            final, method, boost = _upgrade_field(other_field, None)
            if final != field:
                continue
            mapping[field] = other_col
            labels[other_col] = other_label
            confidence[field] = round(min(0.99, other_conf + 0.02), 3) if boost else other_conf
            methods[field] = method
            break
        break
    return mapping, labels, confidence, methods


#: Headers that say "this is the OUTER packing size", not an inner/product size.
_PACKING_SIZE_HINT = re.compile(
    r"(packing|packing\s*size|outer|export|shipping|carton|外包装|包装|外箱|箱体)", re.I)


def _triplet_ratio(sheet: dict, header_row: int, col: int) -> tuple[int, int]:
    """(cells that parse as a 3D triplet, non-blank cells) under one column."""
    values = []
    for row in range(header_row + 1, min(header_row + 12, len(sheet["rows"]))):
        value = _own_value(sheet, row, col)
        if not _is_blank(value):
            values.append(value)
    return sum(1 for v in values if _dimension_triplet(v)), len(values)


def _prefer_complete_size_column(sheet: dict, header_row: int, mapping: dict[str, int],
                                 labels: dict[int, str], confidence: dict[str, float],
                                 methods: dict[str, str],
                                 candidates: list[tuple[int, str, float, str]],
                                 unit_only: set[int]
                                 ) -> tuple[dict, dict, dict, dict, dict | None]:
    """When several columns claim to be the size, pick the one that really holds 3D.

    The real case (锦州澳利 packing lists): ``SIZE`` holds ``95×200`` — two
    numbers, no height — while ``PACKING SIZE`` holds ``205×102×15``.  Both
    headers match the ``dimensions`` alias with the same confidence, and the old
    tie-break "keep the leftmost" chose ``SIZE``.  ``_dimension_triplet`` then
    returned None for every cell, the row looked like it had no size, and the
    whole sheet was rejected as "no cargo rows" — 4 real files, hundreds of real
    lines, all silently dropped.

    The decision is made from the CELLS, not from the header text or position:
    whichever column actually parses into three dimensions wins.  Header
    semantics only break a tie between two columns that both parse, and a
    packing/outer/carton hint is preferred there.  A two-dimensional column is
    still allowed to win when it is the only one with numbers at all — the
    missing third dimension is reported downstream, never invented here.
    """
    current = mapping.get("dimensions")
    if current is None:
        return mapping, labels, confidence, methods, None
    # An explicit L/W/H split already carries the geometry; do not disturb it.
    if any(field in mapping for field in ("length_mm", "width_mm", "height_mm")):
        return mapping, labels, confidence, methods, None

    by_col = {col: label for col, _field, _conf, label in candidates}
    rivals = [col for col, field, _conf, _label in candidates
              if field == "dimensions" and col != current and col not in unit_only]
    if not rivals:
        return mapping, labels, confidence, methods, None

    cur_ok, cur_total = _triplet_ratio(sheet, header_row, current)
    best_col, best_ok, best_total = current, cur_ok, cur_total
    for col in rivals:
        ok, total = _triplet_ratio(sheet, header_row, col)
        if total == 0:
            continue
        # Compare ratios without floating point: ok/total > cur_ok/cur_total.
        better = (ok * cur_total) > (cur_ok * total)
        if not better and ok == cur_ok and ok > 0:
            # Same completeness: prefer the explicit packing/outer-size header.
            new_label = str(by_col.get(col) or "")
            cur_label = str(by_col.get(current) or labels.get(current) or "")
            better = bool(_PACKING_SIZE_HINT.search(new_label)
                          and not _PACKING_SIZE_HINT.search(cur_label))
        if better:
            best_col, best_ok, best_total = col, ok, total

    if best_col == current:
        return mapping, labels, confidence, methods, None

    ambiguity = {
        "code": "SIZE_COLUMN_AMBIGUOUS",
        "field": "dimensions",
        "chosen_column": best_col,
        "chosen_label": by_col.get(best_col),
        "replaced_column": current,
        "replaced_label": by_col.get(current) or labels.get(current),
        "chosen_triplets": f"{best_ok}/{best_total}",
        "replaced_triplets": f"{cur_ok}/{cur_total}",
        "reason": "按单元格实际可解析的三维比例择优（不按列名、不按位置）",
    }
    labels.pop(current, None)
    labels[best_col] = str(by_col.get(best_col) or "")
    mapping["dimensions"] = best_col
    confidence["dimensions"] = round(min(0.99, float(confidence.get("dimensions", 0.9)) + 0.03), 3)
    methods["dimensions"] = "size_column_preferred_complete_triplet"
    return mapping, labels, confidence, methods, ambiguity


def _probe_rows(sheet: dict, header_row: int, limit: int = 16) -> list[int]:
    rows = []
    for index in range(header_row + 1, len(sheet["rows"])):
        line = sheet["rows"][index]
        if not any(not _is_blank(value) for value in line):
            continue
        rows.append(index)
        if len(rows) >= limit:
            break
    return rows


#: 一列尺寸只能有一种单位。 逐行投票时允许的最大偏差见
#: ``_VOLUME_WITNESS_TOLERANCE``；投票通过所需的最小占比（少数行与自己的体积
#: 对不上是源表自身的矛盾，不该把整列改成两种单位）。
_SIZE_UNIT_VOTE_SHARE = 0.6
_SIZE_UNIT_PROBE_LIMIT = 240


def _size_unit_from_volume(sheet: dict, header_row: int, mapping: dict[str, int],
                           ) -> tuple[str, dict] | None:
    """Decide the size column's unit once, from the sheet's own volumes.

    逐行判断会制造同一列里 mm 与 cm 混合的灾难：一行写成 ``205×102×15`` 与它
    自己的 0.314 m³ 严丝合缝（cm），下一行写成 ``205×102×16`` 却和同一个 0.314
    差 6.5%（源表自己矛盾），于是同一列一半读成 2 m 一半读成 20 cm。 一列的
    单位是列级事实，所以这里让整列投票：多数行能对上的那个单位就是这一列的
    单位，个别对不上的行保留原值并沿用既有的 VOLUME_MISMATCH 报警。

    Returns ``(unit, evidence)`` or ``None`` when the sheet gives no volume to
    vote with -- in that case the magnitude guess stays and nothing is invented.
    """
    dim_col = mapping.get("dimensions")
    if dim_col is None:
        return None
    volume_col = mapping.get("volume_per_package")
    volume_is_total = False
    if volume_col is None:
        volume_col = mapping.get("volume_total")
        volume_is_total = volume_col is not None
    if volume_col is None:
        return None
    count_col = mapping.get("package_count")

    votes: dict[str, int] = {}
    considered = 0
    probes = 0
    for row in range(header_row + 1, len(sheet["rows"])):
        if probes >= _SIZE_UNIT_PROBE_LIMIT:
            break
        value = _own_value(sheet, row, dim_col)
        if _is_blank(value):
            continue
        triple = _dimension_triplet(value)
        if triple is None or not triple[4]:
            # 单元格自己写了单位，或根本读不出三维：不参与投票。
            continue
        declared = _number(_own_value(sheet, row, volume_col))
        if not declared or declared <= 0:
            continue
        if volume_is_total:
            count = _number(_own_value(sheet, row, count_col)) if count_col is not None else None
            if count and count > 1:
                declared = declared / count
        probes += 1
        considered += 1
        earlier = _FACTOR.get(triple[3], 1.0) or 1.0
        raw = [triple[0] / earlier, triple[1] / earlier, triple[2] / earlier]
        matched = None
        best_error = None
        for candidate in _PLAUSIBLE_LENGTH_UNITS:
            factor = _FACTOR.get(candidate, 1.0)
            implied = (raw[0] * factor) * (raw[1] * factor) * (raw[2] * factor) / 1e9
            error = abs(implied - declared) / declared
            if best_error is None or error < best_error:
                best_error, matched = error, candidate
        if matched is not None and best_error is not None \
                and best_error <= _VOLUME_WITNESS_TOLERANCE:
            votes[matched] = votes.get(matched, 0) + 1

    if not considered or not votes:
        return None
    unit, count = max(votes.items(), key=lambda item: item[1])
    share = count / considered
    if share < _SIZE_UNIT_VOTE_SHARE:
        return None
    # 猜测已经是这个单位时不必改，但仍然记录证据。
    return unit, {"considered": considered, "votes": dict(votes),
                  "share": round(share, 4), "unit": unit}


def _score_header(sheet: dict, index: int, width: int) -> dict | None:
    candidates = _column_candidates(sheet, index, width)
    if not candidates:
        return None
    units, unit_only, unit_row_index = _column_units(
        sheet, index, _probe_rows(sheet, index), width)
    mapping, labels, confidence, methods = _assign_columns(candidates, units, unit_only)
    # Before the gate: a sheet whose only size evidence sits under a 体积 header
    # must be allowed to qualify, which it cannot while the column is read as a
    # volume number.
    mapping, labels, confidence, methods = _size_column_swap(
        sheet, index, mapping, labels, confidence, methods, candidates, unit_only)
    # P0-2: several headers can name a size; the cells decide which one is real.
    mapping, labels, confidence, methods, size_ambiguity = _prefer_complete_size_column(
        sheet, index, mapping, labels, confidence, methods, candidates, unit_only)
    # P0-4: the size column's *unit* is a column-level fact.  Vote it once from
    # the sheet's own volumes instead of letting each row guess on magnitude;
    # a per-row decision splits one column into mm and cm.
    size_unit_evidence = None
    dim_col = mapping.get("dimensions")
    if dim_col is not None and dim_col not in units:
        decided = _size_unit_from_volume(sheet, index, mapping)
        if decided is not None:
            unit_name, size_unit_evidence = decided
            units[dim_col] = ColumnUnit(
                dim_col, str(labels.get(dim_col) or "").strip() or None,
                unit_name, "length", "unit_from_declared_volume_majority",
                0.95, [f"{_col_letter(dim_col)}{index + 1}"])
    if not mapping:
        return None
    if not any(fld in mapping for fld in
               ("cargo_name", "dimensions", "length_mm", "width_mm", "height_mm",
                "item_quantity", "package_count")):
        return None
    score = sum(conf + (1.0 if fld in _CORE_FIELDS else 0.2)
                for fld, conf in confidence.items())
    return {"header_row": index, "mapping": mapping, "labels": labels,
            "confidence": confidence, "methods": methods, "units": units,
            "unit_only": unit_only, "unit_row": unit_row_index,
            "size_ambiguity": size_ambiguity,
            "size_unit_evidence": size_unit_evidence,
            "score": round(score, 3)}


def _rank_headers(sheet: dict) -> list[dict]:
    width = max((len(r) for r in sheet["rows"]), default=0)
    found = []
    for index in range(min(len(sheet["rows"]), 60)):
        candidate = _score_header(sheet, index, width)
        if candidate:
            found.append(candidate)
    # A sub-header row (units, "长×宽×高") scores lower than the real header and
    # is never selected while a richer row exists.
    found.sort(key=lambda item: item["score"], reverse=True)
    return found


def _cell(sheet: dict, row: int, col: int | None) -> Any:
    if col is None:
        return None
    return _merged_cell(sheet, row, col)[0]


def _is_blank(value: Any) -> bool:
    return value is None or str(value).strip() == ""


#: A size cell written as bare numbers ("205 102 15") carries no unit, so only
#: the magnitude can guess one -- and magnitude is wrong the moment a sheet
#: writes centimetres with a three-digit number.  When the same row states its
#: own volume, that number is a witness: of the three candidate units exactly
#: one makes a*b*c reproduce it.  The window below only has to separate a
#: correct reading (off by the sheet's own printing rounding) from a wrong one
#: (off by 10^3 or 10^6), so it is deliberately loose rather than tuned.
_VOLUME_WITNESS_TOLERANCE = 0.05
#: How much better the winning unit has to be before it may overrule the guess.
_VOLUME_WITNESS_MARGIN = 100.0

_PLAUSIBLE_LENGTH_UNITS = ("mm", "cm", "m")


def _volume_witness_unit(dims: tuple, declared_m3: float
                        ) -> tuple[str, float, float] | None:
    """Which length unit makes the stated size reproduce the stated volume.

    ``dims`` is a ``_dimension_triplet`` result already multiplied into mm.  The
    raw numbers are recovered by dividing that factor back out, each candidate
    unit is applied to them, and the implied volume is compared with the
    declared one.  Returns ``(unit, implied_m3, relative_error)`` only when the
    winner is both close and clearly ahead of the runner-up; otherwise ``None``
    and the caller keeps the magnitude guess -- a tie is not evidence.
    """
    if not declared_m3 or declared_m3 <= 0:
        return None
    earlier = _FACTOR.get(dims[3], 1.0) or 1.0
    raw = [dims[0] / earlier, dims[1] / earlier, dims[2] / earlier]
    if any(value <= 0 for value in raw):
        return None
    scored: list[tuple[float, str, float]] = []
    for candidate in _PLAUSIBLE_LENGTH_UNITS:
        factor = _FACTOR.get(candidate, 1.0)
        implied = (raw[0] * factor) * (raw[1] * factor) * (raw[2] * factor) / 1e9
        scored.append((abs(implied - declared_m3) / declared_m3, candidate, implied))
    scored.sort()
    best_error, best_unit, best_implied = scored[0]
    if best_error > _VOLUME_WITNESS_TOLERANCE:
        return None
    if len(scored) > 1 and scored[1][0] < best_error * _VOLUME_WITNESS_MARGIN:
        return None
    if best_unit == dims[3]:
        return None
    return best_unit, best_implied, best_error


def _dimension_triplet(value: Any,
                       forced_unit: str | None = None
                       ) -> tuple[float, float, float, str, bool] | None:
    """Read a size cell: 1360*780*530, 1360 × 780 × 530, L=1360 W=780 H=530."""
    text = str(value or "")
    if not text:
        return None
    pattern = re.compile(
        r"(\d+(?:\.\d+)?)\s*(mm|cm|m|in|inch|毫米|厘米|米|英寸)?\s*[*xX×]\s*"
        r"(\d+(?:\.\d+)?)\s*(mm|cm|m|in|inch|毫米|厘米|米|英寸)?\s*[*xX×]\s*"
        r"(\d+(?:\.\d+)?)\s*(mm|cm|m|in|inch|毫米|厘米|米|英寸)?", re.I)
    match = pattern.search(text)
    if match:
        numbers = [float(match.group(1)), float(match.group(3)), float(match.group(5))]
        units = [u for u in (match.group(2), match.group(4), match.group(6)) if u]
        if units:
            unit, inferred = (_unit(units[0]) or "mm"), False
        elif forced_unit:
            unit, inferred = forced_unit, False
        else:
            unit, _conf, inferred = _infer_unit(numbers)
        factor = _FACTOR.get(unit, 1.0)
        return (numbers[0] * factor, numbers[1] * factor, numbers[2] * factor,
                unit, inferred)
    labelled = []
    for label in ("L", "W", "H", "长", "宽", "高"):
        hit = re.search(rf"{label}\s*[=:：]\s*(\d+(?:\.\d+)?)", text, re.I)
        if hit:
            labelled.append(float(hit.group(1)))
    if len(labelled) < 3:
        # Space-separated sizes ("1360 780 530") carry no separator at all, so
        # they are only read when the cell holds exactly three numbers.
        spaced = re.fullmatch(
            r"\s*(\d+(?:\.\d+)?)\s+(\d+(?:\.\d+)?)\s+(\d+(?:\.\d+)?)"
            r"\s*(mm|cm|m|in|inch|毫米|厘米|米|英寸)?\s*", text, re.I)
        if spaced:
            numbers = [float(spaced.group(1)), float(spaced.group(2)), float(spaced.group(3))]
            if spaced.group(4):
                unit, inferred = (_unit(spaced.group(4)) or "mm"), False
            else:
                unit, _conf, inferred = _infer_unit(numbers)
            factor = _FACTOR.get(unit, 1.0)
            return (numbers[0] * factor, numbers[1] * factor, numbers[2] * factor,
                    unit, inferred)
        return None
    unit, _conf, inferred = _infer_unit(labelled[:3])
    factor = _FACTOR.get(unit, 1.0)
    return (labelled[0] * factor, labelled[1] * factor, labelled[2] * factor,
            unit, inferred)


def _own_value(sheet: dict, row: int, col: int | None) -> Any:
    """The cell's own value, never inherited from a merged block above it.

    A merged header such as ``A3:A4`` makes row 4 answer "NO" to any question
    about column A.  That is right for reading a group's size but wrong for
    deciding whether a row is cargo at all, and treating it as cargo is how the
    size sub-header ("长×宽×高") used to become a package.
    """
    if col is None:
        return None
    values = sheet["rows"]
    if row >= len(values):
        return None
    line = values[row]
    return line[col] if col < len(line) else None


def _owns_total_label(sheet: dict, row: int) -> bool:
    """True when the row itself is a totals line, not a cargo line.

    The label has to be the whole cell.  ``TOTAL``, ``TOTAL:``, ``合计`` are
    arithmetic; ``TOTAL SEAL KIT`` is a product and stays cargo.
    """
    line = sheet["rows"][row] if row < len(sheet["rows"]) else []
    return any(not _is_blank(value) and len(str(value).strip()) <= 24
               and _TOTAL_LABEL.match(str(value).strip()) for value in line)


def _looks_like_cargo(sheet: dict, row: int, mapping: dict[str, int], header_row: int) -> bool:
    """A row belongs to the cargo table when its own cells name goods or size them.

    This is the rule that keeps the totals row, the container block, the despatch
    date and the signature out: none of them names a product and none carries a
    package size.  It is deliberately not "the row is non-empty", which is how
    five footer rows used to become cargo.
    """
    if _owns_total_label(sheet, row):
        return False
    for fld in _LINE_IDENTITY:
        value = _own_value(sheet, row, mapping.get(fld))
        if _is_blank(value):
            # A continuation row can still inherit an identity from the merged
            # block it belongs to -- but only when that block starts below the
            # header, i.e. it is cargo grouping, not a header span.
            inherited, parent = _merged_cell(sheet, row, mapping.get(fld) or -1)
            if parent is not None and parent > header_row and not _is_blank(inherited):
                return True
            continue
        return True
    # A packing list may name nothing but the package: "Packege NO | size |
    # gross" is a complete cargo table, and its rows are packages, not
    # products.  The package number is the identity there, and it only counts
    # as one when the row also states a number of its own -- a stray case
    # number in a footer does not become cargo.
    if mapping.get("group_no") is not None and not _is_blank(
            _own_value(sheet, row, mapping["group_no"])):
        for fld in ("item_quantity", "package_count", "group_gross_weight",
                    "line_net_weight", "package_net_weight"):
            if not _is_blank(_own_value(sheet, row, mapping.get(fld))):
                return True
    if _dimension_triplet(_own_value(sheet, row, mapping.get("dimensions"))):
        return True
    triple_cols = [mapping.get(fld) for fld in ("length_mm", "width_mm", "height_mm")]
    if all(col is not None for col in triple_cols) and all(
            not _is_blank(_own_value(sheet, row, col)) for col in triple_cols):
        return True
    return False


def _container_start(sheet: dict, header_row: int) -> int | None:
    """First row of the container block below the table, if the sheet has one.

    Two signals only: a cell naming a container, or a cell shaped like
    ``40f*1`` / ``2 x 40HC``.  A remark that merely mentions a container is not
    enough, because the whole point is to stop reading rows at the block.
    """
    for row in range(header_row + 1, len(sheet["rows"])):
        for value in sheet["rows"][row]:
            if _is_blank(value):
                continue
            text = str(value).strip()
            if CONTAINER_KEYWORD.search(text):
                return row
            if _CNTR_RE.search(text) or _CNTR_SINGLE.search(text):
                return row
    return None


def _cargo_rows(sheet: dict, header_row: int, mapping: dict[str, int]) -> tuple[list[int], int]:
    """Rows of the cargo table, and the row where the footer starts.

    Every row whose own cells name goods or size a package is cargo.  The footer
    is whatever follows the last such row -- one rule that handles a totals line,
    a container block, a despatch date and a signature, and still tolerates a
    note interleaved above the table.
    """
    stop = _container_start(sheet, header_row)
    limit = stop if stop is not None else len(sheet["rows"])
    rows = [index for index in range(header_row + 1, limit)
            if _looks_like_cargo(sheet, index, mapping, header_row)]
    if not rows:
        return [], header_row + 1
    footer_start = rows[-1] + 1
    if stop is not None and stop < footer_start:
        footer_start = stop
    return rows, footer_start


# --------------------------------------------------------------------------
# Reading one group of rows
# --------------------------------------------------------------------------

def _group_key(sheet: dict, row: int, mapping: dict[str, int],
               has_group_column: bool) -> str | None:
    """Explicit business key first, merged-cell block second.

    With no group column at all, a row *is* a package set -- that is the one
    case where "one row, one carton" is a fair reading, because the sheet never
    claimed otherwise.
    """
    if not has_group_column:
        return f"ROW{row + 1}"
    raw = _cell(sheet, row, mapping.get("group_no"))
    if not _is_blank(raw):
        return str(raw).strip()
    parents = [_merged_cell(sheet, row, col)[1] for col in mapping.values()
               if col is not None and _merged_cell(sheet, row, col)[1] is not None]
    if parents:
        return f"@merged:{min(parents) + 1}"
    return None


def _owns_its_count_cell(sheet: dict, row: int, count_col: int | None) -> bool:
    """Does this row state a package count of its own?

    False when the cell is blank, and false when the value is inherited from a
    merged range whose top row is a *different* row — in that case the sheet is
    saying "these rows share one count", and it must not be counted twice.
    """
    if count_col is None:
        return False
    raw = _cell(sheet, row, count_col)
    if _is_blank(raw):
        return False
    _value, top = _merged_cell(sheet, row, count_col)
    return top is None or top == row


def _first_present(sheet: dict, rows: list[int], col: int | None) -> tuple[Any, int] | tuple[None, None]:
    for row in rows:
        value = _cell(sheet, row, col)
        if not _is_blank(value):
            return value, row
    return None, None


def _build_group(sheet: dict, rows: list[int], key: str, mapping: dict[str, int],
                 labels: dict[int, str], confidence: dict[str, float],
                 index: int, units: dict[int, "ColumnUnit"] | None = None) -> PackageGroup:
    issues: list[dict] = []
    evidence: list[Evidence] = []

    # ---- line-level fields, one per Excel row --------------------------
    lines: list[CargoLine] = []
    for row in rows:
        def take(fld: str, col: int | None = None) -> Any:
            column = mapping.get(fld) if col is None else col
            return _cell(sheet, row, column)

        raw_code = take("cargo_code")
        raw_name = take("cargo_name")
        raw_drawing = take("drawing_no")
        quantity = _number(take("item_quantity"))
        piece_net = _number(take("piece_net_weight"))
        line_net = _number(take("line_net_weight"))
        line = CargoLine(
            source_row=row + 1,
            group_key=key,
            cargo_name=None if _is_blank(raw_name) else str(raw_name).strip(),
            cargo_code=None if _is_blank(raw_code) else str(raw_code).strip(),
            drawing_no=None if _is_blank(raw_drawing) else str(raw_drawing).strip(),
            material=None if _is_blank(take("material")) else str(take("material")).strip(),
            item_quantity=quantity,
            item_unit="pcs",
            piece_net_weight_kg=piece_net,
            line_net_weight_kg=line_net,
            raw={fld: _cell(sheet, row, col) for fld, col in mapping.items()},
        )
        # A line that states neither a quantity nor a weight contributes no
        # product; it may still be a legible sub-header, so skip it silently.
        #
        # BUT: keep a line that still carries identity (product name / code /
        # drawing).  A very common packing list writes "one row = one package"
        # and puts the count in a GROUP-level column (件数 / package_count) with
        # the weight as group gross (package_gross_weight).  In that shape the
        # line has no item_quantity and no line_net_weight at all — dropping it
        # erased the only cargo_name, so `_family_description` fell back to the
        # row-derived group key ("ROW2") and reports printed "第N件" instead of
        # the packing list's own package name (e.g. "1#").  Group fields are
        # read separately below from `_first_present`, so retaining the line
        # only restores identity; it does not touch count/size/weight.
        if (line.item_quantity is None and line.line_net_weight_kg is None
                and line.piece_net_weight_kg is None
                and not line.cargo_name and not line.cargo_code
                and not line.drawing_no and not line.material):
            continue
        if line.item_quantity is None and line.piece_net_weight_kg is not None and line.line_net_weight_kg:
            # Derivable only when the division is exact; otherwise leave empty.
            ratio = line.line_net_weight_kg / line.piece_net_weight_kg
            if abs(ratio - round(ratio)) < 1e-6 and round(ratio) > 0:
                line.item_quantity = float(round(ratio))
                line.inherited_fields.append("item_quantity:derived_from_weights")
        lines.append(line)

    if not lines:
        lines.append(CargoLine(row + 1, key, None, None, None, None, None, "pcs", None, None))

    # ---- group-level fields, read once ---------------------------------
    count_col = mapping.get("package_count")
    raw_count, count_row = _first_present(sheet, rows, count_col)
    package_count = _number(raw_count)
    # Where the count was written.  A merged count cell spanning two CASE
    # numbers is the sheet's own statement that both share one outer package,
    # so the anchor -- not the group key -- decides the physical package.
    count_anchor = None
    if count_row is not None and count_col is not None:
        _value, parent = _merged_cell(sheet, count_row, count_col)
        count_anchor = (parent if parent is not None else count_row) + 1
    raw_per_package, _ = _first_present(sheet, rows, mapping.get("qty_per_package"))
    qty_per_package = _number(raw_per_package)
    raw_dims, dim_row = _first_present(sheet, rows, mapping.get("dimensions"))
    # A size column the operator declared to be in cm is read as cm even when
    # the cell carries no unit of its own -- that is the whole point of the
    # correction, and the magnitude guess must not overrule it.
    forced_unit = None
    dim_column = mapping.get("dimensions")
    size_unit_method = None
    if dim_column is not None and units:
        column_unit = units.get(dim_column)
        if (column_unit is not None
                and column_unit.method in ("user_unit_override",
                                           "unit_from_declared_volume_majority")
                and column_unit.unit_kind == "length"):
            forced_unit = column_unit.normalized_unit
            size_unit_method = column_unit.method
    dims = _dimension_triplet(raw_dims, forced_unit)
    if dims is not None and size_unit_method == "unit_from_declared_volume_majority":
        # 整列按申报体积投票定下的单位：把「原文 + 单位 + 判定依据」写进证据，
        # 让人能回到单元格复核，而不是相信一个凭空出现的 cm。
        earlier = _FACTOR.get(dims[3], 1.0) or 1.0
        raw_numbers = [dims[0] / earlier, dims[1] / earlier, dims[2] / earlier]
        evidence.append(Evidence(
            field_name="length_mm", column=_col_letter(dim_column),
            header=labels.get(dim_column, -1),
            raw_value=(f"{raw_numbers[0]:g}×{raw_numbers[1]:g}×{raw_numbers[2]:g}"
                       f" 按 {forced_unit} 读（整列按申报体积投票定的单位）"),
            source_row=(dim_row if dim_row is not None else rows[0]) + 1,
            method="unit_from_declared_volume_majority", confidence=0.95))
    if dims is None:
        triple = [_number(_first_present(sheet, rows, mapping.get(fld))[0])
                  for fld in ("length_mm", "width_mm", "height_mm")]
        if all(value is not None for value in triple):
            unit, _c, _i = _infer_unit(triple)
            factor = _FACTOR.get(unit, 1.0)
            dims = (triple[0] * factor, triple[1] * factor, triple[2] * factor, unit, True)
            dim_row = rows[0]
    raw_volume, volume_row = _first_present(sheet, rows, mapping.get("volume_per_package"))
    volume_is_group_total = False
    if raw_volume is None:
        raw_volume, volume_row = _first_present(sheet, rows, mapping.get("volume_total"))
        volume_is_group_total = raw_volume is not None
    volume_per_package = _number(raw_volume)
    if volume_is_group_total and volume_per_package and package_count and package_count > 1:
        # A "CBM" column sitting next to a 件数列 states the group's total:
        # 2 cartons × 0.314 m³ = 0.628.  Read as per-package it is wrong by the
        # carton count, and it would then contradict the very geometry it is
        # supposed to witness.  The denominator comes from the count column --
        # it is never assumed to be 1.
        split = round(volume_per_package / package_count, 6)
        evidence.append(Evidence(
            field_name="volume_per_package", column=_col_letter(mapping.get("volume_total")),
            header=labels.get(mapping.get("volume_total", -1)),
            raw_value=(f"{volume_per_package:g} m³ ÷ {package_count:g} 件 = {split:g} m³/件"),
            source_row=(volume_row or rows[0]) + 1,
            method="volume_total_split_by_package_count", confidence=0.9))
        volume_per_package = split

    # P0-4 单位语义：裸数字尺寸列没有单位，只能按量级猜（205 → mm），
    # 于是一个 2.05 m 的纸箱被读成 20 cm，体积差 1000 倍直接进装柜。
    # 同一行若自己写了体积，这张表已经把答案给了：只有一种单位能让
    # a×b×c 等于它。用申报体积反算，比量级猜测硬，且可回溯。
    if dims and dims[4] and forced_unit is None and volume_per_package:
        witnessed = _volume_witness_unit(dims, volume_per_package)
        if witnessed is not None:
            unit_name, implied, error = witnessed
            earlier = _FACTOR.get(dims[3], 1.0) or 1.0
            raw_numbers = [dims[0] / earlier, dims[1] / earlier, dims[2] / earlier]
            factor = _FACTOR.get(unit_name, 1.0)
            dims = (raw_numbers[0] * factor, raw_numbers[1] * factor,
                    raw_numbers[2] * factor, unit_name, True)
            evidence.append(Evidence(
                field_name="length_mm", column=_col_letter(dim_column),
                header=labels.get(dim_column, -1),
                raw_value=(f"{raw_numbers[0]:g}×{raw_numbers[1]:g}×{raw_numbers[2]:g}"
                           f" 按 {unit_name} 读，申报体积 {volume_per_package:g} m³，"
                           f"算式 {implied:.4f} m³（偏差 {error:.3%}）"),
                source_row=(volume_row if volume_row is not None else (dim_row or rows[0])) + 1,
                method="unit_from_declared_volume", confidence=0.95))

    raw_gross, gross_row = _first_present(sheet, rows, mapping.get("group_gross_weight"))
    gross_group = _number(raw_gross)
    raw_gross_pkg, _ = _first_present(sheet, rows, mapping.get("package_gross_weight"))
    gross_per_package = _number(raw_gross_pkg)
    raw_line_total, line_total_row = _first_present(sheet, rows,
                                                    mapping.get("line_total_weight"))
    line_total = _number(raw_line_total)
    raw_note, _ = _first_present(sheet, rows, mapping.get("packing_note"))
    raw_type, _ = _first_present(sheet, rows, mapping.get("package_type"))

    # ---- load constraints ----------------------------------------------
    # 可堆码 / 允许顶载 / 最大堆码层数 are the customer's own words about how
    # this package may be handled.  They used to be read by the old importer and
    # then dropped on the way to the solver; carrying them here is what keeps
    # the verified stacking rules working once this core serves both entries.
    raw_stack, constraint_row = _first_present(sheet, rows, mapping.get("can_stack"))
    stackable = _bool(raw_stack)
    raw_fragile, fragile_row = _first_present(sheet, rows, mapping.get("fragile"))
    raw_rotate, rotate_row = _first_present(sheet, rows, mapping.get("can_rotate"))
    raw_top_load, top_load_row = _first_present(sheet, rows, mapping.get("max_top_load_kg"))
    raw_layers, layers_row = _first_present(sheet, rows, mapping.get("max_stack_layers"))
    max_layers = _number(raw_layers)
    constraint_source_row = next(
        (row + 1 for row in (constraint_row, fragile_row, rotate_row,
                             top_load_row, layers_row) if row is not None), None)
    # Colour first from the case number, then the product code, then the name --
    # the same precedence the old importer used, so a customer's colour rules
    # keep matching the rows they were written for.
    color_group = None
    for field in ("group_no", "cargo_code", "cargo_name"):
        col = mapping.get(field)
        if col is None:
            continue
        color_group = _fill_key(sheet, rows[0], col)
        if color_group:
            break

    # ---- net weight ----------------------------------------------------
    # A per-piece column and a line-total column are not two readings of one
    # number: the sheet states both, and their product has to reproduce the
    # total.  Using that arithmetic as a witness is what lets the parser say
    # "this column is per piece" without trusting the header's wording -- and
    # it is also what stops the total being multiplied by the quantity again.
    line_sum = [line.line_net_weight_kg for line in lines]
    piece_sum = [line.piece_net_weight_kg * line.item_quantity
                 for line in lines
                 if line.piece_net_weight_kg is not None and line.item_quantity is not None]
    witness_rows = 0
    witness_checked = 0
    for line in lines:
        if (line.piece_net_weight_kg is None or line.item_quantity is None
                or line.line_net_weight_kg is None):
            continue
        witness_checked += 1
        if weight_semantics.proven_line_total(
                line.piece_net_weight_kg, line.item_quantity,
                line.line_net_weight_kg) is not None:
            witness_rows += 1
    witness_confirmed = witness_checked > 0 and witness_rows == witness_checked
    if witness_checked and not witness_confirmed:
        issues.append(_issue(
            "P1", "WEIGHT_RELATION_MISMATCH",
            f"包装组 {key}：单件净重 × 数量 与行净重合计不符（{witness_rows}/{witness_checked} 行成立），"
            "重量口径需确认", rows[0] + 1, "piece_net_weight"))
    if all(value is not None for value in line_sum):
        net_total = round(sum(line_sum), 3)
        net_basis = "sum_of_line_net"
    elif len(piece_sum) == len(lines):
        net_total = round(sum(piece_sum), 3)
        net_basis = "sum_of_piece_net_times_quantity"
    else:
        net_total = None
        net_basis = "missing"

    # ---- gross weight --------------------------------------------------
    # A gross weight written once for the group (merged cell, or the same value
    # repeated) is a group total.  Summing the column would count it twice,
    # which is exactly what the old parser did: 260 became 520.
    distinct_gross = {_number(_cell(sheet, row, mapping.get("group_gross_weight")))
                      for row in rows} if mapping.get("group_gross_weight") is not None else set()
    distinct_gross.discard(None)
    if gross_per_package is not None:
        gross_total = round(gross_per_package * (package_count or 1), 3)
        gross_basis = "per_package_declared"
    elif len(distinct_gross) == 1 and gross_group is not None:
        gross_total = round(gross_group, 3)
        gross_basis = "group_total_declared"
    elif gross_group is not None:
        gross_total = round(sum(_number(_cell(sheet, row, mapping.get("group_gross_weight"))) or 0
                                for row in rows), 3)
        gross_basis = "sum_of_rows_declared"
    else:
        gross_total = None
        gross_basis = "missing"

    # ---- unlabelled total ----------------------------------------------
    # ``小计重量 (kg)`` states an amount and withholds what it measures.  It is
    # not a gross weight declaration and must not be promoted to one, but
    # ignoring it is worse than carrying it: the mass is real, and every
    # stacking, payload and balance decision needs it.  It is therefore read as
    # an unlabelled total, used for planning, and flagged for confirmation.
    unlabelled_total: float | None = None
    line_total_column = mapping.get("line_total_weight")
    if line_total_column is not None and gross_total is None and net_total is None:
        row_values = [_number(_cell(sheet, row, line_total_column)) for row in rows]
        present = [value for value in row_values if value is not None]
        if present:
            if abs((package_count or 1) - 1) < 1e-9:
                unlabelled_total = round(present[0], 3)
            elif len(set(present)) == 1:
                # One figure written for the whole group: a group total, not
                # one figure per row to be added up again.
                unlabelled_total = round(present[0], 3)
            else:
                unlabelled_total = round(sum(present), 3)
            issues.append(_issue(
                "P1", "WEIGHT_BASIS_UNCONFIRMED",
                f"包装组 {key}：重量列「{labels.get(line_total_column) or '小计重量'}」只写了小计，"
                f"未标明净重或毛重（{unlabelled_total:g} kg 合计）；已按规划质量使用，"
                "口径需确认，不得作为正式毛重结论",
                (line_total_row or rows[0]) + 1, "line_total_weight"))

    # ---- planning mass -------------------------------------------------
    per_package_mass: float | None = None
    planning_basis = "missing"
    if package_count and package_count > 0:
        if gross_per_package is not None:
            per_package_mass = gross_per_package
            planning_basis = "gross_per_package"
        elif gross_total is not None and abs(package_count - 1) < 1e-9:
            per_package_mass = gross_total
            planning_basis = "gross_group_total_single_package"
        elif gross_total is not None:
            # Do not divide a group total across cartons of unknown distribution.
            per_package_mass = None
            planning_basis = "group_gross_not_per_package"
            issues.append(_issue("P1", "GROUP_GROSS_NOT_PER_PACKAGE",
                                 f"包装组 {key} 有 {package_count:g} 件但只给了组毛重 {gross_total:g} kg，"
                                 "未按件均分，需确认每件毛重", rows[0] + 1, "group_gross_weight"))
        elif net_total is not None:
            if abs(package_count - 1) < 1e-9:
                # One carton: its net weight IS the carton's mass.  Planning
                # may use it, and the basis says so, so nobody later reads it
                # as a measured gross weight.
                per_package_mass = net_total
                planning_basis = "net_only"
            else:
                per_package_mass = None
                planning_basis = "net_only_group"
    elif gross_total is not None:
        per_package_mass = gross_total
        planning_basis = "gross_group_total"

    if gross_basis == "missing" and net_total is not None and planning_basis == "missing":
        planning_basis = "net_only"

    computed = None
    if dims:
        computed = dims[0] * dims[1] * dims[2] / 1e9
    if volume_per_package is not None:
        volume_basis = ("declared_total_split_by_count" if volume_is_group_total
                        else "declared_per_package")
        if computed and abs(volume_per_package - computed) > max(0.0005, computed * 0.03):
            issues.append(_issue("P2", "VOLUME_MISMATCH",
                                 f"申报体积/箱 {volume_per_package:g} m³ 与尺寸计算 {computed:.3f} m³ 不一致",
                                 (volume_row or rows[0]) + 1, "volume_per_package"))
    else:
        volume_basis = "computed_from_dimensions" if computed else "missing"

    if dims is None:
        issues.append(_issue("P0", "PACKAGE_SIZE_MISSING",
                             f"包装组 {key} 没有可用包装尺寸，不能进入空间计算",
                             rows[0] + 1, "dimensions"))

    # The unlabelled total is the last resort for mass, and it is applied here
    # rather than above because a sheet with no carton-count column only has a
    # count of 1 after the default is filled in -- which is precisely the sheet
    # that writes "小计重量" and nothing else.
    if per_package_mass is None and unlabelled_total is not None:
        per_package_mass = round(unlabelled_total / (package_count or 1.0), 3)
        planning_basis = "package_total_unlabelled"

    count_basis = "declared"
    if package_count is None:
        # One package per group is the only reading that does not invent a
        # number; the count itself stays unstated.
        package_count = 1.0
        count_basis = "implied_single_package"
        if mapping.get("package_count") is not None:
            # The sheet has a carton-count column and left this group's cell
            # empty: that is a real gap worth confirming.
            issues.append(_issue("P1", "PACKAGE_COUNT_MISSING",
                                 f"包装组 {key} 未声明包装件数，按 1 件处理，请确认",
                                 rows[0] + 1, "package_count"))

    # When the source states all three numbers they must agree.  A mismatch is
    # reported with both values intact; nothing is recomputed to make it fit.
    if qty_per_package is not None and package_count:
        stated = qty_per_package * package_count
        summed = sum(line.item_quantity for line in lines
                     if line.item_quantity is not None)
        if all(line.item_quantity is not None for line in lines) and abs(stated - summed) > 1e-6:
            issues.append(_issue(
                "P1", "QUANTITY_RELATION_MISMATCH",
                f"包装组 {key}：{qty_per_package:g} 件/箱 × {package_count:g} 箱 = {stated:g}，"
                f"但明细台数合计 {summed:g}，请确认", rows[0] + 1, "item_quantity"))

    for fld, row, raw in (("package_count", count_row, raw_count),
                          ("dimensions", dim_row, raw_dims),
                          ("group_gross_weight", gross_row, raw_gross),
                          ("line_total_weight", line_total_row, raw_line_total),
                          ("volume_per_package", volume_row, raw_volume),
                          ("packing_note", rows[0], raw_note)):
        if row is None:
            continue
        evidence.append(Evidence(
            field_name=fld, column=_col_letter(mapping.get(fld)),
            header=labels.get(mapping.get(fld, -1)),
            raw_value=raw, source_row=row + 1,
            method="alias", confidence=confidence.get(fld, 0.72)))

    if witness_confirmed:
        evidence.append(Evidence(
            field_name="piece_net_weight", column=_col_letter(mapping.get("piece_net_weight")),
            header=labels.get(mapping.get("piece_net_weight", -1)),
            raw_value=f"{witness_rows} 行单件净重 × 数量 = 行净重合计",
            source_row=rows[0] + 1, method="piece_times_quantity_witness",
            confidence=0.95))

    return PackageGroup(
        group_key=key,
        group_label=key,
        package_count=float(package_count) if package_count else None,
        package_unit="carton",
        package_count_anchor_row=count_anchor,
        qty_per_package=qty_per_package,
        length_mm=round(dims[0], 3) if dims else None,
        width_mm=round(dims[1], 3) if dims else None,
        height_mm=round(dims[2], 3) if dims else None,
        dimension_basis="per_package" if dims else "unknown",
        dimension_source_row=(dim_row + 1) if dim_row is not None else None,
        volume_per_package_m3=volume_per_package,
        volume_basis=volume_basis,
        net_weight_total_kg=net_total,
        gross_weight_total_kg=gross_total,
        gross_weight_basis=gross_basis,
        planning_mass_kg=per_package_mass,
        planning_mass_basis=planning_basis,
        packing_note_raw=None if _is_blank(raw_note) else str(raw_note).strip(),
        package_type=(None if _is_blank(raw_type) else str(raw_type).strip()) or "Box",
        lines=lines,
        evidence=evidence,
        issues=issues,
        stackable=stackable,
        stackable_known=stackable is not None,
        fragile=bool(_bool(raw_fragile)),
        can_rotate_90=(_bool(raw_rotate) is not False),
        max_top_load_kg=_number(raw_top_load),
        max_stack_layers=(int(round(max_layers)) if max_layers is not None else None),
        constraint_source_row=constraint_source_row,
        color_group=color_group,
        package_count_basis=count_basis,
        source_sheet=sheet.get("name"),
    )


def _col_letter(col: int | None) -> str | None:
    if col is None:
        return None
    letters = ""
    index = col + 1
    while index:
        index, rem = divmod(index - 1, 26)
        letters = chr(65 + rem) + letters
    return letters


def _issue(severity: str, code: str, message: str, row: int, fld: str | None = None) -> dict:
    return {"severity": severity, "code": code, "message": message,
            "row": row, "field": fld}


# --------------------------------------------------------------------------
# Footer declarations and container block
# --------------------------------------------------------------------------

_KG_IN_LABEL = re.compile(r"(?:kg|kgs|千克|公斤)", re.I)


def _weight_label_kind(text: str) -> str | None:
    """``N.W.(KGS)`` -> net, ``G.W.(KGS)`` -> gross.  Nothing else counts."""
    normalized = _norm(text)
    if normalized.startswith(("nw", "netweight", "净重")):
        return "net"
    if normalized.startswith(("gw", "grossweight", "毛重")):
        return "gross"
    return None


def _labelled_totals(sheet: dict, footer_start: int) -> dict:
    """Weights the footer states in words: ``N.W.(KGS):  47636.9``.

    The label must name its unit in kg -- a bare ``N.W.`` is often a column
    heading in the container block, and reading the number beside it once
    produced a net weight of 80 kg (the carton count).  The value must sit
    within three columns to the right, which is how every shipping document
    writes a labelled total.
    """
    found: dict = {}
    for row in range(footer_start, min(footer_start + 15, len(sheet["rows"]))):
        line = sheet["rows"][row]
        for col in range(min(len(line), 30)):
            value = line[col]
            if _is_blank(value):
                continue
            text = str(value).strip()
            if len(text) > 24 or not _KG_IN_LABEL.search(text):
                continue
            kind = _weight_label_kind(text)
            if kind is None or kind in found:
                continue
            for offset in range(1, 4):
                if col + offset >= len(line):
                    break
                number = _number(line[col + offset])
                if number is not None:
                    found[kind] = {"value_kg": number,
                                   "cell": f"{_col_letter(col + offset)}{row + 1}",
                                   "label": text,
                                   "label_cell": f"{_col_letter(col)}{row + 1}"}
                    break
    return found


def _declared_totals(sheet: dict, footer_start: int, mapping: dict[str, int],
                     labels: dict[int, str]) -> tuple[dict, int | None]:
    """Read the totals the sheet declares, in the sheet's own columns.

    The totals row writes into the same columns as the detail (G19, I19, J19,
    L19, M19), so the mapping already points at them.  Taking the row that fills
    the most mapped numeric columns is safer than scanning for the word 合计,
    which this file does not contain.

    Only a cell's *own* value counts.  A footer row that merely sits under a
    merged block inherits the block's numbers, so the blank spacer rows below
    the last carton used to outscore the real Total row and the shipment was
    "declared" as 4 pcs / 1 carton.  Inherited values are still read as a last
    resort, but only after every row of its own has been considered.
    """
    best: dict = {}
    best_row: int | None = None
    loose: dict = {}
    loose_row: int | None = None
    for row in range(footer_start, min(footer_start + 12, len(sheet["rows"]))):
        own, inherited = {}, {}
        for fld in ("item_quantity", "package_count", "line_net_weight",
                    "group_gross_weight", "volume_total", "volume_per_package"):
            col = mapping.get(fld)
            if col is None:
                continue
            value = _number(_own_value(sheet, row, col))
            if value is not None:
                own[fld] = value
                continue
            value = _number(_cell(sheet, row, col))
            if value is not None:
                inherited[fld] = value
        # The totals row writes a grand volume into the same column that heads
        # each box's volume ("体积/箱" in M3, the sum in M19).  Read as a total
        # here, because that is what the footer position makes it.
        if "volume_per_package" in own and "volume_total" not in own:
            own["volume_total"] = own["volume_per_package"]
        if len(own) > len(best):
            best, best_row = own, row + 1
        if len(inherited) > len(loose):
            loose, loose_row = inherited, row + 1
    if not best and loose:
        best, best_row = loose, loose_row
    # Labelled shipment totals are recorded next to the row totals, never
    # instead of them: when the two disagree, both numbers must survive.
    for kind, item in _labelled_totals(sheet, footer_start).items():
        best[f"{kind}_declared"] = item["value_kg"]
        best[f"{kind}_declared_cell"] = item["cell"]
    return best, best_row


#: Container suffixes that are actually written on shipping documents.
#:
#: The length restriction (20/40/45) alone was not enough.  A "1-3 letters"
#: suffix also accepts a *unit*: a colour cell reading ``3s # Ivory 120cm ×``
#: parses as container ``20cm`` followed by ``×``, so the row looked like the
#: container block and `_container_start` cut a 100-row cargo table down to the
#: 11 rows above the first blank gap.  White-listing the suffixes keeps 40HQ /
#: 20GP / 40F and refuses 20cm.
_CONTAINER_SUFFIX = (r"(?:GP\+|GP|HC|HQ|OT|RF|PF|TK|PK|NR|FR|RQ|DC|DV|ST|BU|PL|FT|F)")
_CNTR_TOKEN = (r"(?P<token>(?:20|40|45)\s*" + _CONTAINER_SUFFIX + r")"
               r"(?![A-Za-z])")
_CNTR_RE = re.compile(_CNTR_TOKEN + r"\s*[*xX×]\s*(?P<qty>\d+)", re.I)
_CNTR_SINGLE = re.compile(r"(?P<qty>\d+)\s*[*xX×]\s*" + _CNTR_TOKEN, re.I)
_CONTAINER_CODES = {"20gp", "40gp", "40hc", "40hq", "45hq", "45hc", "20hc"}


def _container_block(sheet: dict, footer_start: int) -> dict:
    """Find the container line, and refuse to name a type it does not state."""
    rows = sheet["rows"]
    for row in range(footer_start, len(rows)):
        cells = [str(v).strip() for v in rows[row] if not _is_blank(v)]
        joined = " ".join(cells)
        match = _CNTR_RE.search(joined) or _CNTR_SINGLE.search(joined)
        if not match:
            continue
        token = re.sub(r"\s+", "", match.group("token"))
        qty = float(match.group("qty"))
        key = token.lower()
        if key in _CONTAINER_CODES:
            status = "CONFIRMED"
            code = token.upper()
        else:
            status = "NEEDS_CONFIRMATION"
            code = None
        return {"raw": joined if len(joined) < 60 else match.group(0),
                "token": token, "container_count": qty,
                "container_type": code, "container_type_status": status,
                "source_row": row + 1}
    return {"raw": None, "token": None, "container_count": None,
            "container_type": None, "container_type_status": "NOT_FOUND",
            "source_row": None}


# --------------------------------------------------------------------------
# Verification
# --------------------------------------------------------------------------

def _volume_cell(groups) -> str | None:
    """The cell the box's volume was read from, for the audit table.

    A merged 体积/箱 cell is attached to the first row of the block; naming that
    cell is what lets an operator look at the sheet and see the same number.
    """
    for group in groups:
        for item in getattr(group, "evidence", None) or []:
            if getattr(item, "field_name", "") == "volume_per_package":
                column = getattr(item, "column", None)
                row = getattr(item, "source_row", None)
                if column and row:
                    return f"{column}{row}"
    return None


def _dimension_cell(groups) -> str | None:
    """Falls back to the size cell when the volume was computed from dimensions."""
    for group in groups:
        for item in getattr(group, "evidence", None) or []:
            if getattr(item, "field_name", "") == "dimensions":
                column = getattr(item, "column", None)
                row = getattr(item, "source_row", None)
                if column and row:
                    return f"{column}{row}"
    return None


def _verify(shipment_totals: dict, declared: dict, declared_row: int | None) -> list[dict]:
    """Compare what was parsed with what the sheet says at the bottom.

    A mismatch is reported, never silently reconciled: both numbers stay.
    """
    checks = (("item_quantity", "货物数量", 1e-6),
              ("package_count", "包装件数", 1e-6),
              ("line_net_weight", "净重合计", 0.05),
              ("group_gross_weight", "毛重合计", 0.05),
              ("volume_total", "体积合计", 0.02))
    parsed_key = {"item_quantity": "item_quantity", "package_count": "package_count",
                  "line_net_weight": "net_weight_kg",
                  "group_gross_weight": "gross_weight_kg",
                  "volume_total": "volume_m3"}
    issues = []
    for declared_field, label, tolerance in checks:
        expected = declared.get(declared_field)
        if expected is None:
            continue
        actual = shipment_totals.get(parsed_key[declared_field])
        if actual is None:
            continue
        if abs(actual - expected) > max(tolerance, abs(expected) * 1e-4):
            issues.append(_issue(
                "P1", "TOTAL_MISMATCH",
                f"{label}：解析 {actual:g} 与表尾声明 {expected:g} 不一致",
                declared_row or 0, declared_field))
    return issues


def _status(issues: list[dict]) -> str:
    severities = {issue["severity"] for issue in issues}
    if "P0" in severities:
        return "NEEDS_REVIEW"
    if "P1" in severities:
        return "NEEDS_REVIEW"
    return "READY"


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------

def _release_column(mapping: dict[str, int], index: int, keep: str) -> None:
    """Drop any other field that currently points at this column."""
    for other in [field for field, column in mapping.items()
                  if column == index and field != keep]:
        mapping.pop(other, None)


def _columns_view(sheet: dict, head: int, width: int, mapping: dict[str, int],
                  labels: dict[int, str], confidence: dict[str, float],
                  methods: dict[str, str],
                  units: dict[int, "ColumnUnit"],
                  unit_only: set[int]) -> tuple[dict, list]:
    """The per-column evidence a caller needs to *repair* a sheet.

    P0-3: a sheet can have a fully recognised header and still yield no cargo
    row (the recognised 尺寸 column holds text, or every data row sits under a
    merged cell the row detector cannot anchor).  The old early return threw
    the mapping away and answered ``mapping: {}`` — so the operator saw
    "NEEDS_MAPPING" with a blank table and no way to say "尺寸 is column F".

    Building the view here and reusing it on the success path means the failure
    answer carries the same evidence as the success answer.  Nothing is
    invented: every entry still comes from ``_assign_columns`` and the cells.
    """
    header_values = _fill_merged_header(sheet, head, width)
    semantic_by_column = {col: fld for fld, col in mapping.items()}
    mapping_view = {}
    for fld, col in sorted(mapping.items()):
        unit = units.get(col)
        mapping_view[fld] = {
            "column": _col_letter(col), "header": labels.get(col),
            "confidence": round(confidence.get(fld, 0.72), 2),
            "unit_raw": unit.unit_raw if unit else None,
            "normalized_unit": unit.normalized_unit if unit else None,
            "mapping_method": methods.get(fld, "header_only"),
        }
    columns = []
    for col in range(width):
        unit = units.get(col)
        header_text = str(header_values[col] or "").strip() or None
        columns.append({
            "column": _col_letter(col),
            "header": header_text,
            "header_raw": header_text,
            "unit_raw": unit.unit_raw if unit else None,
            "normalized_unit": unit.normalized_unit if unit else None,
            "unit_kind": unit.unit_kind if unit else None,
            "semantic_field": semantic_by_column.get(col),
            "mapping_method": ("unit_only_column" if col in unit_only
                               else methods.get(semantic_by_column.get(col, ""), None)),
            "confidence": round(unit.confidence, 2) if unit else None,
            "source_cells": list(unit.source_cells) if unit else [],
        })
    return mapping_view, columns


def _company_block(sheet: dict, header_row: int) -> str:
    """The text a sheet puts above its table: company, address, title.

    Only string cells are kept.  The block is evidence for recognising the
    issuer of the document, so nothing that looks like a number is needed and
    a numeric address line would only add noise.
    """
    parts: list[str] = []
    for row in (sheet.get("rows") or [])[:max(0, header_row)]:
        for value in row or []:
            text = str(value or "").strip()
            if text and not isinstance(value, (int, float)):
                parts.append(text)
    return " ".join(parts)[:2000]


def parse_workbook(buffer: bytes, filename: str, sheet_name: str | None = None,
                   header_row: int | None = None,
                   mapping_override: dict | None = None) -> Shipment:
    sheets = _load_sheets(buffer, filename)
    summaries = []
    ranked: list[tuple[dict, dict]] = []
    for sheet in sheets:
        candidates = _rank_headers(sheet)
        if not candidates:
            summaries.append({"name": sheet["name"], "header_row": None,
                              "data_rows": 0, "recognized_fields": [], "score": 0})
            continue
        best = candidates[0]
        ranked.append((sheet, best))
        summaries.append({
            "name": sheet["name"], "header_row": best["header_row"] + 1,
            "data_rows": len(_cargo_rows(sheet, best["header_row"], best["mapping"])[0]),
            "recognized_fields": sorted(best["mapping"]), "score": best["score"],
        })

    if not ranked:
        return Shipment(filename, "", 0, {}, [], [], [
            _issue("P0", "NO_HEADER", "没有任何工作表找到可识别的货物表头", 0)], {}, {}, summaries,
            status="NEEDS_MAPPING")

    if sheet_name:
        chosen = next((pair for pair in ranked if pair[0]["name"] == sheet_name), None)
        if chosen is None:
            return Shipment(filename, sheet_name, 0, {}, [], [], [
                _issue("P0", "SHEET_NOT_FOUND", f"工作表 {sheet_name} 不存在或不含货物表头", 0)],
                {}, {}, summaries, status="NEEDS_MAPPING")
    else:
        chosen = max(ranked, key=lambda pair: pair[1]["score"])

    sheet, candidate = chosen
    head = candidate["header_row"] if header_row is None else max(0, header_row - 1)
    width = max((len(r) for r in sheet["rows"]), default=0)
    mapping = dict(candidate["mapping"])
    labels = dict(candidate["labels"])
    confidence = dict(candidate["confidence"])
    methods = dict(candidate.get("methods") or {})
    units: dict[int, ColumnUnit] = dict(candidate.get("units") or {})
    unit_only: set[int] = set(candidate.get("unit_only") or set())

    if mapping_override:
        for fld, spec in mapping_override.items():
            # A correction may name a column, or a column plus the unit that
            # column is actually written in ("尺寸列其实是 cm").  The unit is
            # applied to the column the field points at, so the field's meaning
            # is re-decided by the same rule that decided it the first time.
            unit_text = None
            col = spec
            if isinstance(spec, dict):
                col = spec.get("column")
                unit_text = spec.get("unit")
            if fld not in FIELD_ALIASES or col is None:
                continue
            index = col if isinstance(col, int) else None
            if index is None:
                match = re.fullmatch(r"[A-Za-z]+", str(col).strip())
                if not match:
                    continue
                index = 0
                for ch in match.group(0).upper():
                    index = index * 26 + (ord(ch) - 64)
                index -= 1
            if 0 <= index < width:
                # One column, one meaning.  A correction that points a field at
                # a column which another field already occupies must release
                # the old occupant: leaving both would feed one column into two
                # contradictory fields (net weight read as both a line total
                # and a per-piece weight), and both numbers would look real.
                _release_column(mapping, index, keep=fld)
                mapping[fld] = index
                labels[index] = str(_fill_merged_header(sheet, head, width)[index] or "")
                confidence[fld] = 0.99
                methods[fld] = "user_mapping"
                if unit_text:
                    token = _unit_token(unit_text)
                    if token:
                        column_unit = ColumnUnit(
                            index, str(unit_text).strip(), token[0], token[1],
                            "user_unit_override", 1.0,
                            [f"{_col_letter(index)}{head + 1}"])
                        units[index] = column_unit
                        unit_only.discard(index)
                        final, unit_method, _ = _upgrade_field(fld, column_unit)
                        if final != fld and final in FIELD_ALIASES:
                            # "整行净重" told to be "kg/pc" is a per-piece
                            # weight, not a line total: the name follows the unit.
                            mapping.pop(fld, None)
                            _release_column(mapping, index, keep=final)
                            mapping[final] = index
                            labels[index] = str(
                                _fill_merged_header(sheet, head, width)[index] or "")
                            confidence[final] = 0.99
                            methods[final] = unit_method

    rows, footer_start = _cargo_rows(sheet, head, mapping)
    if not rows:
        # P0-3: keep the mapping.  The header was recognised well enough to
        # reach here; the operator needs to see *what* was recognised in order
        # to correct it.  Answering with an empty mapping turned a repairable
        # sheet into a dead end.
        mapping_view, columns = _columns_view(
            sheet, head, width, mapping, labels, confidence, methods, units, unit_only)
        return Shipment(filename, sheet["name"], head + 1, mapping_view, columns, [], [
            _issue("P0", "NO_CARGO_ROWS", "表头之下没有识别到货物行", head + 1)],
            {}, _container_block(sheet, head + 1), summaries, status="NEEDS_MAPPING")

    # ---- grouping ------------------------------------------------------
    order: list[str] = []
    buckets: dict[str, list[int]] = {}
    current: str | None = None
    count_col = mapping.get("package_count")
    for row in rows:
        key = _group_key(sheet, row, mapping, "group_no" in mapping)
        if key is None:
            key = current or f"ROW{row + 1}"
        # Same CASE No on two rows that *both* state their own package count:
        # these are two physical packages that happen to share a number, not
        # one package written twice.  Merging them silently drops a carton and
        # a whole row of weight — the 137 -> 134 gap on PL-示例机械-2026024.
        # When the count lives in a merged cell the rows share, the sheet has
        # said "one package for all of these" and they stay together.
        if (key in buckets and _owns_its_count_cell(sheet, row, count_col)
                and all(_owns_its_count_cell(sheet, other, count_col)
                        for other in buckets[key])):
            key = f"{key}#ROW{row + 1}"
        if key not in buckets:
            buckets[key] = []
            order.append(key)
        buckets[key].append(row)
        current = key

    groups = [_build_group(sheet, buckets[key], key, mapping, labels, confidence, index,
                           units)
              for index, key in enumerate(order)]

    declared, declared_row = _declared_totals(sheet, footer_start, mapping, labels)
    if declared_row is not None:
        # The row the requested numbers were read from.  A sheet can state its
        # totals with no label at all -- SampleShipper writes 20 / 4792 / 5450 / 9 /
        # 28.87 on one bare numeric row -- so the cell reference is the only
        # evidence that can be offered for them.
        declared["declared_row"] = declared_row
        for field in ("line_net_weight", "group_gross_weight", "item_quantity",
                      "package_count", "volume_total", "volume_per_package"):
            if field in declared and mapping.get(field) is not None:
                declared[f"{field}_cell"] = (f"{_col_letter(mapping[field])}"
                                             f"{declared_row}")
    container = _container_block(sheet, footer_start)

    mapping_view, columns = _columns_view(
        sheet, head, width, mapping, labels, confidence, methods, units, unit_only)

    issues: list[dict] = []
    for group in groups:
        issues.extend(group.issues)
    size_unit = candidate.get("size_unit_evidence")
    if size_unit:
        dim_col = mapping.get("dimensions")
        votes = "、".join(f"{unit} {count} 行"
                         for unit, count in sorted(size_unit["votes"].items(),
                                                   key=lambda item: -item[1]))
        issues.append(_issue(
            "P2", "SIZE_UNIT_FROM_VOLUME",
            f"尺寸列「{labels.get(dim_col) or ''}」没有写单位，按申报体积反算定为 "
            f"{size_unit['unit']}（{size_unit['considered']} 行可比，{votes}）；"
            f"与体积仍不符的行另行报 VOLUME_MISMATCH，不在此处调平",
            head + 1, "dimensions"))
    if container.get("container_type_status") == "NEEDS_CONFIRMATION":
        issues.append(_issue("P1", "CONTAINER_TYPE_UNCONFIRMED",
                             f"箱型原文 {container.get('token')} 不能直接对应 40GP/40HC，请确认",
                             container.get("source_row") or 0, "container_type"))
    if "package_count" not in mapping:
        # No carton-count column at all: one goods row is one outer package,
        # which is the convention a box-size list follows.  Said once for the
        # shipment rather than repeated on every row.
        issues.append(_issue(
            "P2", "PACKAGE_COUNT_IMPLIED",
            f"表中没有包装件数列，按「一行一件外包装」处理（共 {len(groups)} 件）；"
            "若有合并装箱请补充件数列",
            head + 1, "package_count"))

    provisional = Shipment(filename, sheet["name"], head + 1, mapping_view, columns,
                           groups, issues, declared, container, summaries)
    # The block above the header is where a sheet names the company that issued
    # it.  Captured verbatim so a customer profile can recognise its own
    # documents without anyone matching on file names.
    provisional.company_text = _company_block(sheet, head)
    # A count cell merged across two CASE numbers states one outer package for
    # both.  Say so out loud: folding them is the sheet's claim, not our edit.
    for entry in provisional.families():
        if len(entry["groups"]) < 2:
            continue
        keys = "、".join(group.group_key for group in entry["groups"])
        anchor = entry["groups"][0].package_count_anchor_row
        issues.append(_issue(
            "P2", "PACKAGE_COUNT_SHARED",
            f"包装组 {keys} 共用第 {anchor} 行的件数单元格（{entry['count']:g} 件），"
            "按一个外包装处理；若实际为多件，请拆分该合并单元格",
            anchor or 0, "package_count"))
    totals = provisional.totals()
    issues.extend(_verify(totals, declared, declared_row))
    provisional.issues = issues
    provisional.status = _status(issues)
    return provisional


# --------------------------------------------------------------------------
# Adapter: standardized groups -> the packages the solver eats
# --------------------------------------------------------------------------

def to_cargo_packages(shipment: Shipment) -> list[CargoPackage]:
    """One CargoPackage per physical package, carrying its group's lines.

    A group of one carton with three drawings becomes one package whose
    ``contained_items`` lists the three.  A group of three cartons becomes three
    packages of the same size; their weight is only per-package when the source
    said so -- otherwise it stays empty and the audit speaks up.

    Iteration is over *families*, not groups: two CASE numbers sharing one
    merged count cell are one carton, and expanding them separately would
    invent a package the sheet never shipped.
    """
    packages: list[CargoPackage] = []
    for entry in shipment.families():
        groups = entry["groups"]
        head = groups[0]
        count = max(int(round(entry["count"] or 1)), 1)
        net_total = sum(group.net_weight_total_kg or 0 for group in groups) or None
        gross_total = sum(group.gross_weight_total_kg or 0 for group in groups) or None
        per_package = head.planning_mass_kg
        basis = head.planning_mass_basis
        if len(groups) > 1:
            if count != 1:
                # Several drawings in several cartons: the split is unknown.
                per_package, basis = None, "group_gross_not_per_package"
            else:
                # One carton holding several drawings.  Its mass is whatever the
                # groups carry -- net on a sheet that states net, gross when a
                # customer profile has relabelled that column.
                per_package = net_total if net_total is not None else gross_total
                basis = ("net_only" if head.gross_weight_total_kg is None
                         else head.planning_mass_basis)
        lines = [line for group in groups for line in group.lines]
        # REMARKS is a per-line business fact.  A family can merge several lines
        # into one carton, so keep every distinct note in order and derive the
        # production P（双层）flag from the exact same text.  Dropping either
        # here silently disables the customer rule downstream (the simple
        # packing full-load path used to lose both).
        remarks_values: list[str] = []
        for line in lines:
            value = str((line.raw or {}).get("remarks") or "").strip()
            if value and value not in remarks_values:
                remarks_values.append(value)
        remarks = " | ".join(remarks_values) or None
        p_sales = any(is_p_sales(value) for value in remarks_values)
        family_label = "+".join(group.group_key for group in groups)
        for index in range(count):
            cargo_id = (f"{family_label}-{index + 1}" if count > 1
                        else family_label)
            packages.append(CargoPackage(
                cargo_id=cargo_id,
                description=_family_description(groups),
                package_type=head.package_type or "Box",
                quantity=1,
                package_count=1,
                package_count_basis=head.package_count_basis,
                length_mm=head.length_mm,
                width_mm=head.width_mm,
                height_mm=head.height_mm,
                gross_weight_kg=per_package if basis.startswith("gross") else None,
                declared_gross_weight_kg=head.gross_weight_total_kg,
                # The package's own gross basis, in the package-level vocabulary
                # the rest of the app reads: a weight that describes one carton
                # is ``per_package``; when the source never gave one it is
                # ``missing`` rather than silently defaulted.
                #
                # A customer-profile reading keeps its own tag.  It is a gross
                # weight because that customer's documents mean gross by that
                # column, not because the sheet wrote G.W. -- so it must not be
                # shown as a verified declaration.
                gross_weight_basis=(head.gross_weight_basis
                                    if basis.startswith("gross") and head.gross_weight_basis
                                    else ("per_package" if basis.startswith("gross")
                                          else ("net_only" if basis.startswith("net")
                                                else "missing"))),
                net_weight_kg=(net_total / count if net_total is not None else None),
                planning_mass_kg=per_package,
                planning_mass_basis=basis,
                line_net_weight_kg=net_total,
                weight_source=f"{shipment.file_name}#{shipment.sheet_name}",
                weight_estimated=basis == weight_semantics.ESTIMATED,
                can_rotate_90=head.can_rotate_90,
                stackable=bool(head.stackable),
                stackable_known=head.stackable_known,
                fragile=any(group.fragile for group in groups),
                max_top_load_kg=head.max_top_load_kg,
                max_stack_layers=head.max_stack_layers,
                remarks=remarks,
                p_sales_exact_two_layers=p_sales,
                case_id=family_label,
                color_group=head.color_group,
                # Per-unit facts of the goods inside, so a manifest row can still
                # say "20 pcs x 44.5 kg" after the line was folded into a carton.
                pieces=sum(line.item_quantity or 0 for line in lines) or None,
                piece_net_weight_kg=_uniform_piece_net(lines),
                piece_weight_kg=_uniform_piece_net(lines),
                source_refs=[{"file": shipment.file_name, "sheet": shipment.sheet_name,
                              "row": lines[0].source_row if lines else None,
                              "raw": {}}],
                source_line_id=family_label,
                contained_items=[{
                    "cargo_name": line.cargo_name, "item_code": line.cargo_code,
                    "material": line.material, "quantity": line.item_quantity,
                    "unit_weight_kg": line.piece_net_weight_kg,
                    "line_weight_kg": line.line_net_weight_kg,
                    "source_row": line.source_row,
                } for line in lines],
            ))
    return packages


def _uniform_piece_net(lines: list[CargoLine]) -> float | None:
    """The per-unit net weight, when every line in the package agrees on one."""
    values = {line.piece_net_weight_kg for line in lines
              if line.piece_net_weight_kg is not None}
    return values.pop() if len(values) == 1 else None


def _family_description(groups: list[PackageGroup]) -> str:
    names = [line.cargo_name for group in groups for line in group.lines if line.cargo_name]
    unique = list(dict.fromkeys(names))
    if not unique:
        return "+".join(group.group_key for group in groups)
    head = " + ".join(unique[:2])
    return head if len(unique) <= 2 else f"{head} 等 {len(unique)} 项"
