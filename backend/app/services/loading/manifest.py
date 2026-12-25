"""Read a cargo workbook into normalized cargo-line records.

The reader is deliberately header-driven rather than fixed-column: it locates
the header row, maps columns by label aliases (Chinese and English), and keeps a
source locator (sheet / row / column) for every value. Lengths are normalized
to millimetres and masses to kilograms; the original value and unit are
preserved alongside the normalized value.

Important distinction
---------------------
A spreadsheet *line* is not the same thing as a physical *package*:

* ``quantity``       -- how many cargo units (SKU pieces) the line describes;
* ``package_count``  -- how many physical cartons / cases / pallets the line has.

One record is produced per source line.  ``expand_packages`` turns those lines
into one record per physical package for the solver, without ever merging
adjacent Excel rows into one crate.  ``gross_weight_kg`` is normalised to the
weight of **one** package; the declared cell value is retained in
``declared_gross_weight_kg`` with ``gross_weight_basis`` explaining whether the
source column was per-package or a line total.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field, replace
from io import BytesIO

from openpyxl import load_workbook

from . import weight_semantics as wsem

# ---------------------------------------------------------------- headers
# Label aliases -> canonical column key.  Matching is done on normalised
# (lowercased, punctuation/space-stripped) header text, with a trailing unit
# suffix removed as a fallback ("毛重(KGS)" -> "毛重kgs" -> "毛重").
_HEADER_ALIASES: dict[str, tuple[str, ...]] = {
    "ref": ("编号", "序号", "行号", "item no", "item", "no", "ref", "款号", "货号",
            "marks", "mark", "唛头", "packege no", "package no", "packageno"),
    "description": ("品名", "名称", "货物名称", "货物描述", "描述", "description", "goods",
                    "goods description", "commodity", "cargo description", "name",
                    "product", "产品名称", "商品名称"),
    "item_code": ("品番", "型号", "item code", "item no", "part no", "model no"),
    "material": ("材质", "材料", "material"),
    "unit_weight": ("单重", "单件重量", "unit weight", "weight per unit"),
    "package_type": ("包装", "包装方式", "包装类型", "包装形式", "package", "packing",
                     "package type", "pack type", "ctn type"),
    "quantity": ("数量", "数量(件)", "数量pcs", "qty", "quantity", "pcs", "pieces",
                 "数量pcs", "总数量", "total qty", "total quantity"),
    "package_count": ("件数", "箱数", "数量件", "箱数ctns", "ctns", "cartons", "packages",
                      "no of cartons", "no. of cartons", "package count",
                      "no. of packages", "总件数", "总箱数", "total cartons",
                      "total packages"),
    # Combined dimension cell, e.g. "1065 x 740 x 510 mm".
    "dimensions": ("尺寸", "包装尺寸", "外箱尺寸", "规格", "规格尺寸", "dimensions",
                   "dimension", "size", "measurement", "carton size", "box size"),
    "length": ("长", "长l", "长度", "length", "l", "len", "长(mm)", "l(mm)"),
    "width": ("宽", "宽w", "宽度", "width", "w", "宽(mm)", "w(mm)"),
    "height": ("高", "高h", "高度", "height", "h", "ht", "高(mm)", "h(mm)"),
    # Specific weight columns come before the generic one so a header such as
    # "单件毛重" can never be mistaken for a line total.
    "gross_weight_per_package": ("单件毛重", "每件毛重", "单箱毛重", "每箱毛重",
                                 "unit gross weight", "gross weight per package",
                                 "g.w. per package", "per carton gross weight"),
    "gross_weight_total": ("总毛重", "毛重合计", "合计毛重", "重量小计", "总重量", "重量合计",
                           "total gross weight", "total g.w.", "total weight",
                           "line gross weight"),
    "gross_weight": ("毛重", "毛重kg", "gross weight", "g.w.", "gw", "gross",
                     "g.w", "gross wt", "gross weight kg"),
    "net_weight": ("净重", "净重kg", "net weight", "n.w.", "nw", "net", "n.w",
                   "net weight kg", "每箱净重", "单箱净重"),
    # "QTY.PER CASE" is pieces per carton, which is NOT the line quantity.  A
    # packing list that declares N.W. per piece needs this factor to reach the
    # weight of one carton, so it must be read even though it is not a quantity.
    "pieces_per_case": ("qty.per case", "qty per case", "pcs/ctn", "pcs per ctn",
                        "pcs per carton", "pieces per case", "pieces per carton",
                        "每箱数量", "每箱件数", "每箱pcs", "装箱数"),
    # A weight column headed neither net nor gross ("TOTAL.W").  The label alone
    # proves nothing, so the value is kept unclassified here and only accepted as
    # a *net* line total when per-piece net x pieces reproduces it.
    "declared_line_weight": ("total.w", "total w", "totalw", "行重量", "行合计重量"),
    "volume": ("体积", "体积m3", "体积m³", "总体积", "volume", "cbm",
               "立方", "立方米", "measurement cbm"),
    "stackable": ("可堆码", "允许堆码", "堆码", "stackable", "can stack",
                  "stacking allowed"),
    "max_top_load": ("允许顶载", "最大顶载", "顶载", "承重", "顶面承重",
                     "max top load", "top load", "max load on top",
                     "allowable top load"),
    "max_stack_layers": ("最大堆码层数", "堆码层数", "最大层数", "max stack layers",
                         "max layers", "maximum stacking layers"),
    "fragile": ("易碎", "fragile"),
    "rotate": ("可旋转", "可倒置", "rotatable", "can rotate"),
}

# Unit tokens found in headers or values.
_LEN_UNIT = {
    "mm": ("mm", "毫米", "m/m"),
    "cm": ("cm", "厘米", "c/m"),
    "m": ("m", "米", "meter", "metre"),
    "in": ("in", "inch", "inches", "英寸"),
}
_MASS_UNIT = {
    "kg": ("kg", "kgs", "千克", "公斤"),
    "t": ("t", "tonne", "ton", "吨", "tons"),
    "lb": ("lb", "lbs", "pound", "pounds", "磅"),
}

# Rows that are totals/notes and must not become packages.
_SUMMARY_PATTERNS = re.compile(
    r"(合计|总计|total|grand total|小计|subtotal|备注|note|remark|summary)",
    re.IGNORECASE,
)

# Suffixes stripped from a header when no exact alias matches.
_UNIT_SUFFIX_RE = re.compile(
    r"(?:mm|cm|m|in|inch|inches|kgs|kg|t|ton|tons|lb|lbs|pcs|ctns|"
    r"毫米|厘米|英寸|米|千克|公斤|吨)$",
    re.IGNORECASE,
)

_CORE_KEYS = {
    "description", "length", "width", "height", "dimensions", "quantity",
    "package_count", "gross_weight", "gross_weight_per_package",
    "gross_weight_total",
}


def _norm_header(value: str) -> str:
    return re.sub(r"[\s:：()（）\[\]【】./\\]", "", str(value or "").strip().lower())


# Aliases normalized once, so header punctuation (e.g. "长(mm)") still matches.
_NORM_ALIASES: dict[str, set[str]] = {
    key: {_norm_header(a) for a in aliases}
    for key, aliases in _HEADER_ALIASES.items()
}


def _match_header(norm: str) -> str | None:
    if not norm:
        return None
    for key, aliases in _NORM_ALIASES.items():
        if norm in aliases:
            return key
    # Fallback: strip one trailing unit token ("毛重kgs" -> "毛重").
    stripped = _UNIT_SUFFIX_RE.sub("", norm).strip()
    if stripped and stripped != norm:
        for key, aliases in _NORM_ALIASES.items():
            if stripped in aliases:
                return key
    return None


def _detect_unit(header: str) -> str | None:
    """Return ``len:<unit>`` or ``mass:<unit>`` for a header / value string."""
    h = str(header or "").lower()
    if not h:
        return None
    # Longest tokens first so "mm" is never consumed as "m" and "in" is never
    # matched inside an ordinary word.
    if re.search(r"(mm|毫米|m/m)", h):
        return "len:mm"
    if re.search(r"(cm|厘米|c/m)", h):
        return "len:cm"
    if re.search(r"(inch|inches|英寸)", h) or re.search(r"(?<![a-z])in(?![a-z])", h):
        return "len:in"
    if re.search(r"(?<![a-z])m(?![a-z])", h) or "米" in h:
        return "len:m"
    for unit in ("kg", "t", "lb"):
        for token in _MASS_UNIT[unit]:
            if re.search(rf"(?<![a-z]){re.escape(token)}(?![a-z])", h):
                return f"mass:{unit}"
    return None


@dataclass
class CellValue:
    raw: str | None
    column_letter: str | None
    header: str | None
    formula: str | None = None
    cached_missing: bool = False

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class CargoRow:
    sheet: str
    row_index: int  # 0-based
    cells: dict[str, CellValue] = field(default_factory=dict)
    is_summary: bool = False

    def to_dict(self) -> dict:
        return {
            "sheet": self.sheet,
            "row_index": self.row_index,
            "is_summary": self.is_summary,
            "cells": {k: v.to_dict() for k, v in self.cells.items()},
        }


@dataclass
class CargoPackage:
    """One cargo *line* (pre-expansion) or one physical package (post-expansion).

    ``gross_weight_kg`` is always the weight of **one** physical package.  For a
    line record with ``package_count`` > 1, the line total is
    ``gross_weight_kg * package_count``.
    """

    cargo_id: str
    description: str | None
    package_type: str | None
    quantity: float | None
    package_count: float
    length_mm: float | None
    width_mm: float | None
    height_mm: float | None
    gross_weight_kg: float | None
    net_weight_kg: float | None
    can_rotate_90: bool = True
    #: Stable identity of *this physical package*: ``file#sheet#row#piece``.
    #: ``case_id`` is the customer's own label and may repeat across rows, and
    #: ``cargo_id`` is the display name; only this field may be used to key
    #: per-package state (rule results, colour, placement lookup), because two
    #: rows carrying one CASE label are two packages, not one.
    physical_package_id: str | None = None
    #: P（双层）attached to this package: a stack-shape condition, not a category.
    p_sales_exact_two_layers: bool = False
    stackable: bool = False
    fragile: bool = False
    length_unit: str = "mm"
    weight_unit: str = "kg"
    source_refs: list[dict] = field(default_factory=list)
    confidence: str = "source"
    #: 件数从哪来。 ``declared`` = 箱单写了；``implied_single_package`` = 箱单
    #: 没有件数列，按「一行一件外包装」规划。 P0-6：1.0 是占位不是声明，凡是
    #: 需要「这件货到底有几箱」的判断（堆层、整柜配载、按箱计价）都必须先看这里。
    package_count_basis: str = "declared"
    manual_override: bool = False
    #: Fields the user explicitly corrected; kept for audit / UI display.
    override_fields: list[str] = field(default_factory=list)
    #: The line this physical package came from (same as cargo_id on a line).
    source_line_id: str | None = None
    #: Whether the source explicitly stated stackability (blank is unknown).
    stackable_known: bool = False
    max_top_load_kg: float | None = None
    max_stack_layers: int | None = None
    #: Customer layer rules resolved onto this package.  ``max_stack_layers`` is
    #: kept for the existing solvers; these two carry the floor and the exact
    #: count, which used to stop at ``rule_constraints`` and never reach a
    #: solver or a validator.
    min_stack_layers: int | None = None
    exact_stack_layers: int | None = None
    #: Value exactly as declared in the workbook and how it was interpreted.
    declared_gross_weight_kg: float | None = None
    gross_weight_basis: str = "per_package"  # per_package | line_total | net_only | missing
    net_weight_basis: str | None = None
    weight_note: str | None = None
    #: For a merged package group: the individual cargo lines packed inside it.
    #: Each item keeps its own name, unit weight, line weight and source row so
    #: the group weight can be re-summed and audited.
    contained_items: list[dict] = field(default_factory=list)
    #: Optional packaging/colour grouping metadata added by the adaptive rule
    #: layer. Data only; the existing solver contract is unchanged.
    case_id: str | None = None
    color_group: str | None = None
    rule_constraints: dict = field(default_factory=dict)
    remarks: str | None = None
    supplier: str | None = None
    pieces: float | None = None
    piece_weight_kg: float | None = None
    #: Per-piece net weight exactly as the source declared it (``N.W / KG/PC``).
    piece_net_weight_kg: float | None = None
    #: Net weight of the whole line (piece net x pieces), when it is known.
    line_net_weight_kg: float | None = None
    #: The mass this package is planned with, and what that mass actually is.
    #: ``gross_weight_kg`` stays ``None`` when the source never declared gross;
    #: the package still has a planning mass, so balance and CG stay real.
    planning_mass_kg: float | None = None
    planning_mass_basis: str = "missing"
    #: Where the weight came from, e.g. ``PL.xlsx#Sheet!C8``.
    weight_source: str | None = None
    weight_estimated: bool = False
    #: Unified line-weight provenance (Phase A/B).  Additive and optional: the
    #: solver keeps using gross/net/planning_mass exactly as before; these
    #: fields only carry the CASE-level content/gross evidence so the Manifest
    #: never loses the original source.  No numeric weight is overwritten.
    case_content_weight_kg: float | None = None
    case_content_semantics: str | None = None
    case_content_calc: str | None = None
    case_gross_semantics: str | None = None
    case_gross_estimation_method: str | None = None
    case_gross_evidence: str | None = None
    line_weight_fact_refs: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


# ---------------------------------------------------------------- parsing
def _parse_number(value) -> tuple[float | None, str | None]:
    """Extract a number and an optional trailing unit from a cell value."""
    if value is None:
        return None, None
    text = str(value).strip()
    if not text:
        return None, None
    text = text.replace("，", ",")
    match = re.search(r"[-+]?\d{1,3}(?:,\d{3})+(?:\.\d+)?|[-+]?\d+(?:\.\d+)?", text)
    if not match:
        return None, None
    number = float(match.group(0).replace(",", ""))
    unit = text[match.end():].strip().lower()
    unit = re.sub(r"^[^a-z\u4e00-\u9fff]+|[^a-z\u4e00-\u9fff]+$", "", unit)
    return number, unit or None


def _convert_length(value: float, unit: str | None, header_unit: str | None) -> tuple[float, str]:
    unit = (unit or header_unit or "mm").lower()
    factors = {"mm": 1.0, "cm": 10.0, "m": 1000.0, "in": 25.4}
    factor = factors.get(unit, 1.0)
    return value * factor, unit


def _convert_mass(value: float, unit: str | None, header_unit: str | None) -> tuple[float, str]:
    """Legacy mass conversion, kept byte-for-byte in behaviour.

    The factor table now lives once in ``weight_semantics``; the strict
    normaliser used by the unified weight layer rejects unknown units, while
    this legacy wrapper keeps the historical "unknown means kg" fallback so
    existing solver inputs do not change.
    """
    converted, legacy_unit, _method = wsem.normalise_mass(
        value, unit, header_unit, allow_unknown_as_kg=True)
    return converted, legacy_unit


def _parse_dimension_triplet(value, default_unit: str = "mm") -> tuple[float, float, float, str] | None:
    """Parse a combined dimension cell such as ``1065 x 740 x 510 mm``."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    nums = re.findall(r"\d+(?:\.\d+)?", text.replace(",", ""))
    if len(nums) < 3:
        return None
    detected = _detect_unit(text)
    unit = detected.split(":", 1)[1] if detected and detected.startswith("len:") else default_unit
    values = [float(n) for n in nums[:3]]
    factors = {"mm": 1.0, "cm": 10.0, "m": 1000.0, "in": 25.4}
    factor = factors.get(unit, 1.0)
    return values[0] * factor, values[1] * factor, values[2] * factor, unit


def _looks_like_dimension_triplet(value) -> bool:
    """True when a cell contains a 3-number L*W*H-style string.

    Some customer templates label the dimension column as ``体积`` while the
    adjacent ``体积（m³）`` column is the real CBM value.  Header text alone is
    ambiguous; the cell value is the reliable signal.
    """
    if value is None:
        return False
    text = str(value).strip()
    return bool(re.search(
        r"\d+(?:\.\d+)?\s*(?:mm|cm|m|in|inch)?\s*[*xX×]\s*"
        r"\d+(?:\.\d+)?\s*(?:mm|cm|m|in|inch)?\s*[*xX×]\s*\d+",
        text,
        re.IGNORECASE,
    ))


def _parse_bool(value) -> tuple[bool, bool]:
    """Return ``(value, known)``.  Blank or unrecognised text is unknown."""
    if value is None:
        return False, False
    text = str(value).strip().lower()
    if not text:
        return False, False
    # Chinese multi-character tokens first; single Latin letters need word
    # boundaries or "can" would match the "n" = no token.
    false_tokens = ("否", "不可", "不允许", "不能", "禁止", "not allowed", "false")
    true_tokens = ("是", "允许", "可以", "能", "✓")
    if any(token in text for token in false_tokens):
        return False, True
    if any(token in text for token in true_tokens):
        return True, True
    if re.fullmatch(r"0(?:\.0+)?", text) or re.fullmatch(r"(?:no|n|x|×)", text):
        return False, True
    if re.fullmatch(r"1(?:\.0+)?", text) or re.fullmatch(r"(?:yes|y|true)", text):
        return True, True
    # A bare "可" is common in Chinese spreadsheets; "不可" was handled above.
    if "可" in text:
        return True, True
    return False, False


def _parse_int(value) -> int | None:
    number, _unit = _parse_number(value)
    if number is None:
        return None
    return int(round(number))


def _is_summary_row(values: list, col_map: dict[int, str]) -> bool:
    """A total/notes row has summary text, or total-only numeric cells."""
    texts = [str(c.value).strip() for c in values if c.value is not None and str(c.value).strip()]
    if not texts:
        return False
    label_hit = any(_SUMMARY_PATTERNS.search(t) for t in texts)
    dims_present = False
    desc_present = False
    total_values = 0
    for col_idx, key in col_map.items():
        if col_idx >= len(values):
            continue
        raw = values[col_idx].value
        if raw is None or not str(raw).strip():
            continue
        if key in ("length", "width", "height", "dimensions"):
            dims_present = True
        elif key == "description":
            desc_present = True
        elif key in ("gross_weight", "gross_weight_total", "package_count",
                     "measurement", "volume"):
            total_values += 1
    if label_hit:
        return not dims_present
    # A 发货单/总表 row often prints only numbers (e.g. G39/K39/M39) without
    # the word 合计.  Two or more total-capable values and no description is
    # the conservative signature; a normal item row has a description.
    return not dims_present and not desc_present and total_values >= 2


def _header_layout(rows: list[tuple]) -> tuple[int, dict[int, str], dict[int, str]] | None:
    """Find the header row, returning (index, column->key, column->header text)."""
    best: tuple[int, int, dict[int, str]] | None = None
    for idx in range(min(len(rows), 30)):
        row = rows[idx]
        mapping: dict[int, str] = {}
        for col_idx, cell in enumerate(row):
            key = _match_header(_norm_header(cell.value))
            if key:
                mapping[col_idx] = key
        if len(mapping) < 2:
            continue
        if not any(k in _CORE_KEYS for k in mapping.values()):
            continue
        score = len(mapping) + (3 if any(k in ("length", "width", "height", "dimensions")
                                         for k in mapping.values()) else 0)
        if best is None or score > best[1]:
            best = (idx, score, mapping)
    if best is None:
        return None
    idx, _score, mapping = best
    # A merged two-row header often puts "品名" on one row and "长/宽/高" on the
    # next.  Fill any unmatched column from the immediately preceding row.
    labels: dict[int, str] = {}
    for col_idx in range(len(rows[idx])):
        label = str(rows[idx][col_idx].value or "").strip()
        key = mapping.get(col_idx)
        if not key and idx > 0 and col_idx < len(rows[idx - 1]):
            prev = str(rows[idx - 1][col_idx].value or "").strip()
            if _match_header(_norm_header(prev)):
                label = prev
                key = _match_header(_norm_header(prev))
                mapping[col_idx] = key
        if key:
            labels[col_idx] = label
    return idx, mapping, labels


def _adjust_ambiguous_dimension_columns(iter_rows: list, header_idx: int,
                                       col_map: dict[int, str],
                                       labels: dict[int, str]) -> dict[int, str]:
    """Resolve ``体积`` columns by looking at their values.

    In the sample box-size list, column C is headed ``体积`` but holds
    ``920*670*450``; column D is headed ``体积（m³）`` and holds the numeric
    CBM.  The generic alias matcher maps both to ``volume`` and the second one
    wins.  Treat value-shaped L*W*H cells as dimensions instead.
    """
    adjusted = dict(col_map)
    for col_idx, key in list(adjusted.items()):
        if key not in ("volume", "dimensions"):
            continue
        label = labels.get(col_idx, "")
        if key == "volume" and re.search(r"m³|m3|cbm", label, re.IGNORECASE):
            continue
        sample = [
            row[col_idx].value for row in iter_rows[header_idx + 1:header_idx + 40]
            if col_idx < len(row)
        ]
        if any(_looks_like_dimension_triplet(value) for value in sample):
            adjusted[col_idx] = "dimensions"
    return adjusted


def _shipping_note_loading_map(header_row: list, col_map: dict[int, str],
                               labels: dict[int, str]) -> dict[int, str]:
    """Correct the one-column header drift in a 发货单 worksheet.

    The source prints ``名称`` above the sequence column while the actual name
    is in B; the generic alias matcher would therefore use A as the description
    and map ``数量件`` as quantity.  ``包装尺寸`` is the stable anchor: the
    columns to its left/right are known for this layout.
    """
    dims_col = next((col for col, key in col_map.items() if key == "dimensions"), None)
    if dims_col is None or dims_col < 9:
        return col_map
    base = dims_col - 9
    count_col = base + 10
    if count_col >= len(header_row):
        return col_map
    dims_label = labels.get(dims_col, "")
    count_label = labels.get(count_col, "")
    if "包装尺寸" not in dims_label or "数量件" not in count_label:
        return col_map
    corrected = {
        base: "ref",
        base + 1: "description",
        base + 2: "item_code",
        base + 3: "material",
        base + 4: "quantity",
        base + 5: "unit_weight",
        base + 6: "gross_weight_total",
        base + 9: "dimensions",
        base + 10: "package_count",
        base + 11: "package_type",
    }
    return {col: key for col, key in corrected.items() if 0 <= col < len(header_row)}


def read_cargo_rows(buffer: bytes) -> list[CargoRow]:
    """Read every sheet, locate header rows, and return CargoRow records."""
    wb_values = load_workbook(BytesIO(buffer), data_only=True, read_only=True)
    try:
        wb_formulas = load_workbook(BytesIO(buffer), data_only=False, read_only=True)
    except Exception:  # noqa: BLE001 - cached values alone are still usable
        wb_formulas = None

    rows: list[CargoRow] = []
    try:
        for ws in wb_values.worksheets:
            iter_rows = list(ws.iter_rows())
            layout = _header_layout(iter_rows)
            if layout is None:
                continue
            header_idx, col_map, labels = layout
            if (any("包装尺寸" in (label or "") for label in labels.values())
                    and any("数量件" in (label or "") for label in labels.values())):
                col_map = _shipping_note_loading_map(iter_rows[header_idx], col_map, labels)
            col_map = _adjust_ambiguous_dimension_columns(
                iter_rows, header_idx, col_map, labels,
            )

            formula_rows: list = []
            if wb_formulas is not None and ws.title in wb_formulas.sheetnames:
                try:
                    formula_rows = list(wb_formulas[ws.title].iter_rows())
                except Exception:  # noqa: BLE001
                    formula_rows = []

            for idx in range(header_idx + 1, len(iter_rows)):
                row = iter_rows[idx]
                cells: dict[str, CellValue] = {}
                row_has_value = False
                for col_idx, cell in enumerate(row):
                    key = col_map.get(col_idx)
                    if not key:
                        continue
                    raw_value = cell.value
                    formula = None
                    cached_missing = False
                    if formula_rows and idx < len(formula_rows) and col_idx < len(formula_rows[idx]):
                        fvalue = formula_rows[idx][col_idx].value
                        if isinstance(fvalue, str) and fvalue.startswith("="):
                            formula = fvalue
                            if raw_value is None:
                                cached_missing = True
                    raw = None if raw_value is None else str(raw_value).strip()
                    if raw:
                        row_has_value = True
                    if formula is not None:
                        row_has_value = True
                    if raw is None and formula is None:
                        continue
                    cells[key] = CellValue(
                        raw=raw,
                        column_letter=cell.column_letter,
                        header=labels.get(col_idx),
                        formula=formula,
                        cached_missing=cached_missing,
                    )
                if not row_has_value:
                    continue
                rows.append(CargoRow(
                    sheet=ws.title,
                    row_index=idx,
                    cells=cells,
                    is_summary=_is_summary_row(row, col_map),
                ))
    finally:
        wb_values.close()
        if wb_formulas is not None:
            wb_formulas.close()
    return rows


def _cell_number(row: CargoRow, key: str) -> tuple[float | None, str | None]:
    cell = row.cells.get(key)
    if not cell:
        return None, None
    return _parse_number(cell.raw)


def _header_unit(cell: CellValue | None, kind: str) -> str | None:
    if not cell or not cell.header:
        return None
    detected = _detect_unit(cell.header)
    if detected:
        k, unit = detected.split(":", 1)
        if k == kind:
            return unit
    return None


def _header_basis(cell: CellValue | None) -> str | None:
    """Infer per-package vs line-total from the header wording."""
    if not cell or not cell.header:
        return None
    h = cell.header.lower()
    if any(token in h for token in ("单件", "每件", "单箱", "每箱", "unit", "per package", "per carton")):
        return "per_package"
    if any(token in h for token in ("总", "合计", "total", "line")):
        return "line_total"
    return None


def find_source_totals(rows: list[CargoRow]) -> dict[str, float | int | str | None]:
    """Find a summary row's stated gross weight / volume / package count.

    The source total is *never* substituted for the recomputed line sum; both
    are returned so the caller can display the difference.  The formula text is
    also returned when available so a truncated Excel range (e.g.
    ``=SUM(G13:G31)`` while data continues to row 37) can be explained.
    """
    result: dict[str, float | int | str | None] = {
        "gross_weight_kg": None,
        "volume_m3": None,
        "package_count": None,
        "gross_weight_formula": None,
        "gross_weight_cell": None,
        "volume_formula": None,
        "volume_cell": None,
    }
    for row in rows:
        if not row.is_summary:
            continue
        for key, cell in row.cells.items():
            if not cell.raw:
                continue
            label = f"{cell.header or ''} {key}".lower()
            number, unit = _parse_number(cell.raw)
            if number is None:
                continue
            header_unit = _header_unit(cell, "mass")
            is_weight = (
                key in ("gross_weight", "gross_weight_total", "gross_weight_per_package")
                or "毛重" in label or "gross" in label or "g.w." in label
            )
            if is_weight and result["gross_weight_kg"] is None:
                result["gross_weight_kg"] = _convert_mass(number, unit, header_unit)[0]
                result["gross_weight_formula"] = cell.formula
                result["gross_weight_cell"] = f"{cell.column_letter}{row.row_index + 1}"
                continue
            is_volume = (
                key == "volume"
                or "体积" in label or "volume" in label or "cbm" in label
                or "立方" in label or "m³" in label or "m3" in label
            )
            if is_volume and result["volume_m3"] is None:
                result["volume_m3"] = number
                result["volume_formula"] = cell.formula
                result["volume_cell"] = f"{cell.column_letter}{row.row_index + 1}"
                continue
            is_count = (
                key == "package_count" or "件数" in label or "箱数" in label
                or "carton" in label or "package" in label
            )
            if is_count and result["package_count"] is None:
                result["package_count"] = int(round(number))
    return result


def _weight_basis_for_entries(entries: list[dict], source_weight: float | None) -> str:
    """Decide whether the gross-weight cells are line totals or per package.

    With several packages per line and no explicit unit-weight header, the
    safe default is a line total (the common packing-list convention), but the
    assumption is recorded in ``weight_note``.  When a footer total exists it
    is used to confirm the interpretation; a mismatch is left for the quality
    report instead of being hidden.
    """
    ambiguous = [e for e in entries if e["n"] > 1 and e["basis"] is None and e["gross_raw"] is not None]
    if not ambiguous:
        return "per_package"
    sum_line = sum(e["gross_raw"] for e in entries if e["gross_raw"] is not None)
    sum_pkg = sum(e["gross_raw"] * e["n"] for e in entries if e["gross_raw"] is not None)
    if source_weight is not None:
        tolerance = max(0.5, abs(source_weight) * 1e-6)
        if abs(sum_line - source_weight) <= tolerance:
            return "line_total"
        if abs(sum_pkg - source_weight) <= tolerance:
            return "per_package"
    return "line_total"


def _looks_like_shipping_note(rows: list[CargoRow]) -> bool:
    """True for the Chinese/Japanese 发货单 layout.

    The distinguishing cells are the combined ``包装尺寸`` column and the
    ``数量件`` package-count column.  In this layout a package can span several
    item rows (merged J/K cells), so the rows must be grouped before packing.
    """
    for row in rows:
        dims = row.cells.get("dimensions")
        count = row.cells.get("package_count")
        if (dims and count and dims.header and count.header
                and "包装尺寸" in dims.header and "数量件" in count.header):
            return True
    return False


def _group_shipping_note_entries(entries: list[dict]) -> list[dict]:
    """Collapse item rows into the physical package groups of a 发货单.

    A package row carries the merged ``包装尺寸``/``数量件`` anchor; the rows
    below it are the individual items packed inside that same package.  The
    group keeps one package count and one dimension, while its weight is the
    sum of every line's ``重量小计``.  Rows before any geometry (e.g. a unit
    `(kg)` cell) are ignored.
    """
    groups: list[list[dict]] = []
    current: list[dict] = []
    for entry in entries:
        if entry.get("has_geometry"):
            if current:
                groups.append(current)
            current = [entry]
        elif current:
            current.append(entry)
    if current:
        groups.append(current)

    merged_entries: list[dict] = []
    for group in groups:
        anchor = group[0]
        gross_values = [e["gross_raw"] for e in group if e["gross_raw"] is not None]
        total_gross = sum(gross_values) if gross_values else None
        quantities = [e["quantity"] for e in group if e["quantity"] is not None]
        total_quantity = sum(quantities) if quantities else None
        descriptions = []
        for entry in group:
            value = (entry.get("description") or "").strip()
            if value and value not in descriptions:
                descriptions.append(value)
        package_types = [e["package_type"] for e in group if e.get("package_type")]
        refs = [e.get("ref") for e in group if e.get("ref")]
        if len(refs) > 1 and refs[0] != refs[-1]:
            group_ref = f"{refs[0]}-{refs[-1]}"
        else:
            group_ref = refs[0] if refs else anchor.get("ref")

        if not descriptions:
            description = f"合并包装组（{len(group)} 个品名行）"
        elif len(group) > 1:
            description = f"{descriptions[0]} 等{len(group)}项（合并包装）"
        else:
            description = descriptions[0]

        note_parts = []
        if len(group) > 1:
            note_parts.append(
                f"合并包装组：{len(group)} 个品名行；"
                f"重量小计合计 {total_gross:.3f} kg" if total_gross is not None
                else f"合并包装组：{len(group)} 个品名行"
            )
        if anchor.get("count_note"):
            note_parts.append(anchor["count_note"])

        contained_items = []
        for entry in group:
            name = (entry.get("description") or "").strip()
            if not name and entry.get("gross_raw") is None:
                continue
            contained_items.append({
                "name": name or "（未命名品名行）",
                "item_code": entry.get("item_code"),
                "material": entry.get("material"),
                "quantity": entry.get("quantity"),
                "unit_weight_kg": entry.get("unit_weight_kg"),
                "line_weight_kg": entry.get("gross_raw"),
                "source_row_index": entry["row"].row_index,
                "source_row": entry["row"].row_index + 1,
                "source_refs": entry.get("source_refs", []),
            })

        merged = dict(anchor)
        merged.update({
            "description": description,
            "package_type": package_types[0] if package_types else None,
            "ref": group_ref,
            "source_refs": [ref for entry in group for ref in entry.get("source_refs", [])],
            "quantity": total_quantity,
            "gross_raw": total_gross,
            "basis": "line_total" if total_gross is not None else anchor.get("basis"),
            "count_note": "；".join(note_parts) or None,
            "has_geometry": True,
            "contained_items": contained_items,
            "group_item_count": len(contained_items),
        })
        merged_entries.append(merged)
    return merged_entries


def _absorb_continuation(anchor: dict, *, net_kg: float | None,
                         net_line_total: float | None, gross_kg: float | None,
                         row_index: int) -> None:
    """Add one continuation row's weight to the carton it belongs to.

    A packing list writes one carton over several item rows by merging the carton
    column.  The follow-up rows have an item code and a weight but no carton
    count and no dimensions, and the reader used to drop them outright — on
    DEMO2026001 that silently lost 3.0 kg and 0.64 kg, which is exactly the gap
    between the per-piece column total and the footer total.  Their weight is
    added to the anchor's line total, so 495 + 510 stays one carton of 1005 kg
    instead of becoming an 81st carton.
    """
    incoming = net_line_total if net_line_total is not None else net_kg
    if incoming is not None:
        base = anchor.get("net_line_total")
        if base is None and anchor.get("net_kg") is not None:
            base = anchor["net_kg"] * anchor["n"]
        if base is not None:
            anchor["net_line_total"] = base + incoming
    if gross_kg is not None:
        anchor["gross_raw"] = (anchor.get("gross_raw") or 0.0) + gross_kg
        anchor["basis"] = "line_total"
    anchor.setdefault("merged_rows", []).append(row_index + 1)


def build_packages(rows: list[CargoRow], expand_quantity: bool = False) -> list[CargoPackage]:
    """Turn data rows into cargo-line records (or physical packages).

    By default one record is produced per source line and ``package_count``
    keeps the declared number of physical packages.  Pass
    ``expand_quantity=True`` to receive one record per physical package (the
    solver normally does this through :func:`expand_packages`).

    A 发货单 has an extra wrinkle: one physical package can cover a block of
    several item rows, and the source workbook expresses this by leaving the
    package columns blank in the following rows (or by merging them).  Those
    rows are grouped under the preceding package row so their weights are not
    lost and they are not counted as extra cartons.
    """
    shipping_note = _looks_like_shipping_note(rows)
    if shipping_note:
        first_summary = next((i for i, row in enumerate(rows) if row.is_summary), len(rows))
        data_rows = [row for row in rows[:first_summary] if not row.is_summary]
    else:
        data_rows = [row for row in rows if not row.is_summary]

    entries: list[dict] = []
    # Row index of the last row that produced (or was absorbed into) an entry, so
    # a continuation row is only ever attached to the row directly above it.
    last_row_index = -2
    for row in data_rows:
        qty, _ = _cell_number(row, "quantity")
        ctns_raw, _ = _cell_number(row, "package_count")
        n = 1
        count_note = None
        if ctns_raw is not None:
            n = int(round(ctns_raw))
            if n <= 0:
                n = 1
                count_note = f"件数 {ctns_raw:g} 不合法，按 1 件处理"
            elif abs(ctns_raw - n) > 1e-6:
                count_note = f"件数 {ctns_raw:g} 非整数，按 {n} 件处理"

        # Combined dimension cell takes precedence over separate L/W/H columns.
        dims_cell = row.cells.get("dimensions")
        dims = _parse_dimension_triplet(dims_cell.raw if dims_cell else None)
        if dims:
            l_mm, w_mm, h_mm, length_unit = dims
        else:
            l, lu = _cell_number(row, "length")
            w, wu = _cell_number(row, "width")
            h, hu = _cell_number(row, "height")
            l_mm = _convert_length(l, lu, _header_unit(row.cells.get("length"), "len"))[0] if l is not None else None
            w_mm = _convert_length(w, wu, _header_unit(row.cells.get("width"), "len"))[0] if w is not None else None
            h_mm = _convert_length(h, hu, _header_unit(row.cells.get("height"), "len"))[0] if h is not None else None
            length_unit = (lu or _header_unit(row.cells.get("length"), "len") or "mm").lower()

        gross_cell = row.cells.get("gross_weight_per_package") or row.cells.get("gross_weight_total") or row.cells.get("gross_weight")
        gross_raw, gross_unit = _parse_number(gross_cell.raw if gross_cell else None)
        gross_kg = _convert_mass(gross_raw, gross_unit, _header_unit(gross_cell, "mass"))[0] if gross_raw is not None else None
        net_cell = row.cells.get("net_weight")
        net_raw, net_unit = _parse_number(net_cell.raw if net_cell else None)
        net_kg = _convert_mass(net_raw, net_unit, _header_unit(net_cell, "mass"))[0] if net_raw is not None else None
        # Pieces per carton and a weight column with no net/gross label.  Both are
        # needed to turn a per-piece net weight into a carton weight; neither is a
        # cargo quantity, so they are read here rather than through _cell_number.
        pieces, _pieces_unit = _cell_number(row, "pieces_per_case")
        declared_line_raw, _declared_unit = _cell_number(row, "declared_line_weight")
        line_net_total = wsem.proven_line_total(net_kg, pieces, declared_line_raw)

        explicit_basis = None
        if row.cells.get("gross_weight_per_package"):
            explicit_basis = "per_package"
        elif row.cells.get("gross_weight_total"):
            explicit_basis = "line_total"
        elif gross_cell:
            explicit_basis = _header_basis(gross_cell)

        stackable, stackable_known = _parse_bool(row.cells.get("stackable").raw if row.cells.get("stackable") else None)
        fragile, _fragile_known = _parse_bool(row.cells.get("fragile").raw if row.cells.get("fragile") else None)
        rotate_cell = row.cells.get("rotate")
        if rotate_cell is None:
            can_rotate, _rotate_known = True, False
        else:
            can_rotate, _rotate_known = _parse_bool(rotate_cell.raw)
        max_top_load, _ = _cell_number(row, "max_top_load")
        max_stack_layers = _parse_int(row.cells.get("max_stack_layers").raw if row.cells.get("max_stack_layers") else None)

        description = row.cells.get("description").raw if row.cells.get("description") else None
        package_type = row.cells.get("package_type").raw if row.cells.get("package_type") else None
        ref = row.cells.get("ref").raw if row.cells.get("ref") else None
        item_code = row.cells.get("item_code").raw if row.cells.get("item_code") else None
        material = row.cells.get("material").raw if row.cells.get("material") else None
        unit_weight, _ = _cell_number(row, "unit_weight")
        # Box-size lists often have one row per physical box, a package number
        # and L*W*H, but no quantity/carton column.  Such a row describes one
        # box; it must not be discarded as a "total-only" row.
        if qty is None and ctns_raw is None and (l_mm or w_mm or h_mm):
            qty = 1.0
        if not description:
            description = ref or ("包装箱" if (l_mm or w_mm or h_mm) else None)
        if not package_type and (l_mm or w_mm or h_mm):
            package_type = "Box"
        # A unit-only row such as the "(kg)" cell under a merged header is not
        # a cargo line.  It has no description, dimensions, count or numeric
        # weight, so it must not become a package.
        if not any([description, l_mm, w_mm, h_mm, gross_kg, qty, ctns_raw]):
            # Before discarding it, offer the row to the carton above: a merged
            # carton column leaves the second item row with a weight but no count
            # and no geometry, and that weight is real cargo.
            if (entries and row.row_index == last_row_index + 1
                    and entries[-1]["has_geometry"]
                    and (net_kg is not None or gross_kg is not None)):
                _absorb_continuation(entries[-1], net_kg=net_kg,
                                     net_line_total=line_net_total, gross_kg=gross_kg,
                                     row_index=row.row_index)
                last_row_index = row.row_index
            continue
        refs = [
            {"sheet": row.sheet, "row_index": row.row_index,
             "column": cell.column_letter, "header": cell.header,
             "raw": cell.raw, "formula": cell.formula,
             "cached_missing": cell.cached_missing}
            for cell in row.cells.values()
        ]

        entries.append({
            "row": row,
            "description": description,
            "package_type": package_type,
            "ref": ref,
            "item_code": item_code,
            "material": material,
            "unit_weight_kg": unit_weight,
            "source_refs": refs,
            "quantity": qty,
            "n": n,
            "count_note": count_note,
            "length_mm": l_mm,
            "width_mm": w_mm,
            "height_mm": h_mm,
            "length_unit": length_unit,
            "gross_raw": gross_kg,
            "gross_unit": (gross_unit or _header_unit(gross_cell, "mass") or "kg").lower(),
            "net_kg": net_kg,
            # Per-line net total when the source proves it (per-piece x pieces),
            # else None and the legacy per-package reading below still applies.
            "net_line_total": line_net_total,
            "pieces_per_case": pieces,
            "has_package_count": ctns_raw is not None,
            "has_geometry": bool(dims or l_mm or w_mm or h_mm or ctns_raw is not None),
            "basis": explicit_basis,
            "gross_cell": gross_cell,
            "stackable": stackable,
            "stackable_known": stackable_known,
            "fragile": fragile,
            "can_rotate": can_rotate,
            "max_top_load": max_top_load,
            "max_stack_layers": max_stack_layers,
        })
        last_row_index = row.row_index

    # A merged carton column (``G13:G14``) leaves the second item row with no
    # carton count; those rows were absorbed into their anchor while scanning.
    if shipping_note:
        entries = _group_shipping_note_entries(entries)

    totals = find_source_totals(rows)
    default_basis = _weight_basis_for_entries(entries, totals.get("gross_weight_kg"))

    packages: list[CargoPackage] = []
    used_ids: set[str] = set()

    def unique(base: str, suffix: str | None = None) -> str:
        candidate = f"{base}-{suffix}" if suffix else base
        if candidate not in used_ids:
            used_ids.add(candidate)
            return candidate
        i = 2
        while f"{candidate}-{i}" in used_ids:
            i += 1
        candidate = f"{candidate}-{i}"
        used_ids.add(candidate)
        return candidate

    for entry in entries:
        row: CargoRow = entry["row"]
        n: int = entry["n"]
        basis = entry["basis"] or default_basis

        weight_note = None
        per_package_gross = entry["gross_raw"]
        per_package_net = entry["net_kg"]
        net_basis = None
        net_line_total = entry.get("net_line_total")
        if net_line_total is not None:
            # Proven: per-piece net x pieces per carton reproduces the declared
            # line total.  The carton therefore weighs that total, not the
            # per-piece number the column stores.
            net_basis = "line_total"
            per_package_net = net_line_total / n
        elif entry["net_kg"] is not None:
            net_cell = row.cells.get("net_weight")
            net_basis = _header_basis(net_cell) or ("line_total" if n > 1 else "per_package")
            if net_basis == "line_total" and n > 1:
                per_package_net = entry["net_kg"] / n

        # "net only" / "missing" describe what the SOURCE declared, so they are
        # decided on the resolved per-carton value, not on the raw column.
        if entry["gross_raw"] is None and per_package_net is not None:
            basis = "net_only"
        if entry["gross_raw"] is None and per_package_net is None:
            basis = "missing"

        if basis == "line_total" and entry["gross_raw"] is not None and n > 1:
            per_package_gross = entry["gross_raw"] / n
            weight_note = f"毛重为行合计，按 {n} 件分摊；请核对来源表口径"
        elif basis == "net_only":
            per_package_gross = None
            weight_note = "仅有净重，未计包装自重；质量与重心为暂定"
            if net_basis == "line_total" and per_package_net is not None:
                weight_note += (
                    f"；净重为每件净重 × 每箱 {entry['pieces_per_case']:g} 件，"
                    f"与来源行合计一致" if entry.get("pieces_per_case")
                    else "；净重为行合计口径"
                )
        elif basis == "missing":
            weight_note = "缺少毛重/净重，质量未知"
        elif n > 1 and entry["gross_raw"] is not None:
            weight_note = "毛重按单件口径读取"

        ref = entry.get("ref")
        base = (ref or "").strip() or f"P{len(packages) + 1:03d}"
        description = entry.get("description")
        package_type = entry.get("package_type")
        refs = entry.get("source_refs") or []

        copies = n if expand_quantity else 1
        for copy_index in range(copies):
            if copies > 1:
                cargo_id = unique(base, str(copy_index + 1))
                package_count = 1
            else:
                cargo_id = unique(base)
                package_count = n
            packages.append(CargoPackage(
                cargo_id=cargo_id,
                description=description,
                package_type=package_type,
                quantity=entry["quantity"],
                package_count=package_count,
                length_mm=entry["length_mm"],
                width_mm=entry["width_mm"],
                height_mm=entry["height_mm"],
                gross_weight_kg=per_package_gross,
                net_weight_kg=per_package_net,
                can_rotate_90=entry["can_rotate"],
                stackable=entry["stackable"],
                fragile=entry["fragile"],
                length_unit=entry["length_unit"],
                weight_unit=entry["gross_unit"],
                source_refs=refs,
                confidence="source",
                manual_override=False,
                source_line_id=cargo_id,
                stackable_known=entry["stackable_known"],
                max_top_load_kg=entry["max_top_load"],
                max_stack_layers=entry["max_stack_layers"],
                declared_gross_weight_kg=entry["gross_raw"],
                gross_weight_basis=basis,
                net_weight_basis=net_basis,
                # The same four concepts the import reader records: the per-piece
                # number the sheet printed, the line total it proves, the mass the
                # solver may use, and where the numbers came from.
                piece_net_weight_kg=(entry["net_kg"]
                                     if entry.get("pieces_per_case") else None),
                line_net_weight_kg=(entry.get("net_line_total")
                                    if entry.get("net_line_total") is not None
                                    else (per_package_net * n if per_package_net is not None and n else None)),
                planning_mass_kg=(per_package_gross if per_package_gross is not None
                                  else per_package_net),
                planning_mass_basis=(
                    "missing" if per_package_gross is None and per_package_net is None
                    else ("gross" if per_package_gross is not None else "net")),
                weight_source=f"{row.sheet}#{row.row_index + 1}",
                weight_estimated=False,
                weight_note="；".join(
                    part for part in (weight_note, entry.get("count_note")) if part
                ) or None,
                contained_items=entry.get("contained_items", []),
            ))
    return packages


def expand_packages(packages: list[CargoPackage]) -> list[CargoPackage]:
    """Expand line records into one record per physical package.

    This is deliberately *not* a row merge: each line expands on its own, using
    its own declared package count and per-package dimensions/weight.
    """
    expanded: list[CargoPackage] = []
    used: set[str] = set()
    used_physical: set[str] = set()

    def _unique(physical: str) -> str:
        candidate, suffix = physical, 2
        while candidate in used_physical:
            candidate = f"{physical}~{suffix}"
            suffix += 1
        used_physical.add(candidate)
        return candidate

    for line in packages:
        n = int(round(line.package_count or 1))
        n = max(1, n)
        for i in range(n):
            base = line.cargo_id if n == 1 else f"{line.cargo_id}-{i + 1}"
            candidate = base
            j = 2
            while candidate in used:
                candidate = f"{base}-{j}"
                j += 1
            used.add(candidate)
            # The physical id travels with the package through expansion, so a
            # placement, a rule result and an export row can always be traced
            # back to one source row even when the display name is not unique.
            physical = line.physical_package_id or line.source_line_id or line.cargo_id
            if n > 1:
                physical = f"{physical}#{i + 1}"
            expanded.append(replace(
                line,
                cargo_id=candidate,
                physical_package_id=_unique(str(physical)),
                package_count=1,
                source_line_id=line.source_line_id or line.cargo_id,
            ))
    return expanded


def parse_workbook(buffer: bytes, expand_quantity: bool = False) -> tuple[list[CargoRow], list[CargoPackage]]:
    rows = read_cargo_rows(buffer)
    return rows, build_packages(rows, expand_quantity=expand_quantity)
