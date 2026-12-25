"""Runtime Excel cargo-list recognition and standardization.

The importer is deliberately rule-based: it inspects every sheet, scores header
rows, reads values, and maps columns to the existing CargoPackage contract.  It
does not contain a branch per customer and it never modifies the source workbook.

The canonical intermediate is ``CargoItem`` (one logical line with a quantity);
``to_packages`` expands it into the physical packages consumed by the existing
packing engine.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import asdict, dataclass, field
from io import BytesIO
from pathlib import Path
from typing import Any

from openpyxl import load_workbook

from . import weight_semantics
from .customer_rules import is_p_sales
from .manifest import CargoPackage
from .weight_audit import audit_issues, build_weight_audit


_STANDARD_FIELDS = {
    "cargo_code", "cargo_name", "length_mm", "width_mm", "height_mm",
    "dimensions", "quantity", "unit_weight_kg", "total_weight_kg",
    "case_id",
    "piece_weight_kg", "pieces",
    "net_weight_kg", "volume_cbm", "supplier", "cargo_group", "package_type",
    "marks", "remarks", "fragile", "can_rotate", "can_stack",
    "max_top_load_kg", "max_stack_layers",
}

_CORE_FIELDS = {"cargo_name", "dimensions", "length_mm", "width_mm", "height_mm",
                "quantity", "unit_weight_kg", "total_weight_kg"}

_ALIASES: dict[str, tuple[str, ...]] = {
    "cargo_code": ("编号", "序号", "行号", "货号", "货物编号", "包装编号", "item no",
                   "item", "no", "ref", "code", "p/no", "packege no", "package no"),
    "case_id": ("case no", "case no.", "case", "箱号", "包装号", "外箱号"),
    "cargo_name": ("品名", "名称", "货物名称", "货物描述", "产品名称", "商品名称",
                   "description", "goods", "goods description", "commodity",
                   "product", "cargo description", "name"),
    "length_mm": ("长", "长度", "length", "l", "l(mm)", "长mm", "长cm", "长m",
                  "carton l", "carton length", "box l", "box length"),
    "width_mm": ("宽", "宽度", "width", "w", "w(mm)", "宽mm", "宽cm", "宽m",
                 "carton w", "carton width", "box w", "box width"),
    "height_mm": ("高", "高度", "height", "h", "h(mm)", "高mm", "高cm", "高m",
                  "carton h", "carton height", "box h", "box height"),
    "dimensions": ("尺寸", "包装尺寸", "规格", "规格尺寸", "体积", "dimensions",
                   "dimension", "size", "measurement", "carton size", "box size",
                   "l*w*h", "长宽高"),
    "quantity": ("数量", "箱数", "箱量", "件数", "包装数量", "总件数", "总箱数",
                 "qty", "quantity", "pcs", "pieces", "ctns", "cartons",
                 "packages", "package count", "package", "packing qty",
                 "packing quantity", "pkg", "pkgs", "qty per case", "qtypercase"),
    "unit_weight_kg": ("单重", "单件重量", "单箱重量", "单位重量", "每箱毛重",
                       "每件毛重", "unit weight", "weight/pcs", "weight/ctn",
                       "weight per unit", "g.w. per package", "per carton"),
    "piece_weight_kg": ("n.w", "nw", "kg/pc", "kg/pcs", "per pc weight", "per piece weight"),
    "total_weight_kg": ("总重", "总重量", "毛重", "毛重合计", "总毛重", "g.w.",
                        "gross weight", "total weight", "total gross weight",
                        "total g.w.", "line gross weight", "total.w", "totalw"),
    "net_weight_kg": ("净重", "净重合计", "n.w.", "net weight", "net", "total n.w."),
    "volume_cbm": ("体积", "体积m3", "体积m³", "cbm", "volume", "measurement cbm"),
    "supplier": ("供应商", "厂家", "工厂", "supplier", "vendor", "factory"),
    "cargo_group": ("货物类别", "类别", "分类", "cargo group", "category", "type"),
    "package_type": ("包装", "包装方式", "包装类型", "package", "packing",
                     "package type", "pack type"),
    "marks": ("唛头", "marks", "mark", "shipping marks"),
    "remarks": ("备注", "说明", "remark", "remarks", "note"),
    "fragile": ("易碎", "fragile"),
    "can_rotate": ("可旋转", "允许旋转", "rotate", "rotatable"),
    "can_stack": ("可堆码", "允许堆码", "堆码", "stackable", "can stack"),
    "max_top_load_kg": ("允许顶载", "最大顶载", "顶载", "承重", "max top load",
                        "top load", "allowable top load"),
    "max_stack_layers": ("最大堆叠层数", "堆码层数", "最大层数", "max stack layers",
                         "max layers"),
}

_SUMMARY_RE = re.compile(r"(合计|总计|小计|total|subtotal|grand total|备注|remark|summary)", re.I)
_IGNORE_HEADERS = re.compile(r"(清单数量|配件数量|箱重|箱体重量|package\s*weight)", re.I)
_DIM_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(mm|cm|m|in|inch|毫米|厘米|米|英寸)?\s*[*xX×]\s*"
    r"(\d+(?:\.\d+)?)\s*(mm|cm|m|in|inch|毫米|厘米|米|英寸)?\s*[*xX×]\s*"
    r"(\d+(?:\.\d+)?)\s*(mm|cm|m|in|inch|毫米|厘米|米|英寸)?", re.I)


def _norm(text) -> str:
    return re.sub(r"[\s:：,，.。()（）\[\]【】/\\_\-]", "", str(text or "").strip().lower())


_ALIAS_INDEX: list[tuple[str, str]] = sorted(
    (( _norm(alias), field) for field, aliases in _ALIASES.items() for alias in aliases),
    key=lambda item: len(item[0]), reverse=True,
)


def _match_header(text) -> tuple[str, float] | None:
    norm = _norm(text)
    if not norm:
        return None
    for alias, field in _ALIAS_INDEX:
        if norm == alias:
            return field, 0.98
    for alias, field in _ALIAS_INDEX:
        if len(alias) >= 2 and alias in norm:
            return field, 0.72
    return None


def _number(value) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace(",", "")
    match = re.search(r"-?\d+(?:\.\d+)?", text)
    return float(match.group(0)) if match else None


def _bool(value) -> bool | None:
    if value is None:
        return None
    text = str(value).strip().lower()
    if any(x in text for x in ("否", "不可", "禁止", "no", "false", "n")):
        return False
    if any(x in text for x in ("是", "可", "允许", "yes", "true", "y")):
        return True
    return None


def _unit(text) -> str | None:
    low = str(text or "").lower()
    if re.search(r"(mm|毫米)", low):
        return "mm"
    if re.search(r"(cm|厘米)", low):
        return "cm"
    if re.search(r"(inch|英寸)", low):
        return "in"
    if re.search(r"(?<![a-z])m(?![a-z])|米", low):
        return "m"
    return None


_FACTOR = {"mm": 1.0, "cm": 10.0, "m": 1000.0, "in": 25.4}


def _infer_unit(values: list[float]) -> tuple[str, float, bool]:
    if not values:
        return "mm", 0.55, True
    maximum = max(abs(v) for v in values)
    if maximum >= 100:
        return "mm", 0.88, True
    if maximum >= 10:
        return "cm", 0.65, True
    return "m", 0.65, True


def _letter(index: int) -> str:
    value = ""
    index += 1
    while index:
        index, rem = divmod(index - 1, 26)
        value = chr(65 + rem) + value
    return value


@dataclass
class CargoItem:
    cargo_code: str
    cargo_name: str
    length_mm: float | None
    width_mm: float | None
    height_mm: float | None
    quantity: float
    unit_weight_kg: float | None
    total_weight_kg: float | None
    net_weight_kg: float | None
    volume_cbm: float | None
    total_volume_cbm: float | None
    supplier: str | None
    cargo_group: str | None
    package_type: str | None
    source_file: str
    source_sheet: str
    source_row: int
    raw_values: dict
    recognition_confidence: float
    user_confirmed_fields: list[str] = field(default_factory=list)
    orientation_constraints: dict = field(default_factory=dict)
    stacking_constraints: dict = field(default_factory=dict)
    fragile: bool = False
    can_rotate: bool | None = None
    can_stack: bool | None = None
    case_id: str | None = None
    color_group: str | None = None
    remarks: str | None = None
    marks: str | None = None
    merge_key: str | None = None
    #: P（双层）is an *additional* condition on the package, not a category.  It
    #: is kept as its own boolean so a rule can require "exactly two layers" on
    #: a ZY, a ZZ, an XY or an LS without the category being rewritten.
    p_sales_exact_two_layers: bool = False
    piece_weight_kg: float | None = None
    pieces: float | None = None
    issues: list[dict] = field(default_factory=list)
    declared_volume_cbm: float | None = None
    weight_basis: str = "unknown"
    volume_basis: str = "calculated"
    derived_instance_ids: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


def _iter_xls(buffer: bytes) -> list[dict]:
    import xlrd
    book = xlrd.open_workbook(file_contents=buffer)
    sheets = []
    for sh in book.sheets():
        rows = []
        for r in range(sh.nrows):
            rows.append([sh.cell_value(r, c) for c in range(sh.ncols)])
        sheets.append({"name": sh.name, "rows": rows, "merged": [], "hidden_rows": set()})
    return sheets


def _iter_xlsx(buffer: bytes) -> list[dict]:
    wb = load_workbook(BytesIO(buffer), data_only=True, read_only=False)
    formulas = load_workbook(BytesIO(buffer), data_only=False, read_only=False)
    sheets = []
    for ws in wb.worksheets:
        # V4 A4：显式记录截断，不再静默丢弃。上层据此发 BLOCKING 告警，
        # 操作员必须看到"实际多少行/读了多少行/丢了多少行"。
        actual_max_row = int(ws.max_row or 0)
        actual_max_col = int(ws.max_column or 0)
        max_row = min(actual_max_row, 5000)
        max_col = min(actual_max_col, 80)
        truncated_rows = max(0, actual_max_row - max_row)
        truncated_cols = max(0, actual_max_col - max_col)
        rows = [[ws.cell(r, c).value for c in range(1, max_col + 1)] for r in range(1, max_row + 1)]
        merged = []
        for rng in ws.merged_cells.ranges:
            merged.append({
                "min_row": rng.min_row - 1, "max_row": rng.max_row - 1,
                "min_col": rng.min_col - 1, "max_col": rng.max_col - 1,
                "value": ws.cell(rng.min_row, rng.min_col).value,
            })
        hidden_rows = {r - 1 for r, dim in ws.row_dimensions.items() if dim.hidden}
        fills = {}
        for r in range(1, max_row + 1):
            for c in range(1, max_col + 1):
                cell = ws.cell(r, c)
                fill = cell.fill
                if fill is None or fill.fill_type in (None, "none"):
                    continue
                start = fill.start_color
                # rgb may be "FFRRGGBB", "00000000" for automatic; theme/indexed
                # are deliberately kept as identifiers, never mapped to a named
                # colour in code.
                if start and start.type == "rgb" and start.rgb not in (None, "00000000"):
                    fills[(r - 1, c - 1)] = f"rgb:{start.rgb}"
                elif start and start.type == "theme":
                    fills[(r - 1, c - 1)] = f"theme:{start.theme}:{round(float(start.tint or 0), 4)}"
                elif start and start.type == "indexed":
                    fills[(r - 1, c - 1)] = f"indexed:{start.indexed}:{round(float(start.tint or 0), 4)}"
        sheets.append({"name": ws.title, "rows": rows, "merged": merged,
                       "hidden_rows": hidden_rows, "formula_sheet": formulas[ws.title],
                       "fills": fills,
                       # V4 A4: truncation provenance — never silently drop rows/cols.
                       "actual_max_row": actual_max_row, "actual_max_col": actual_max_col,
                       "read_max_row": max_row, "read_max_col": max_col,
                       "truncated_rows": truncated_rows, "truncated_cols": truncated_cols})
    return sheets


def _load_sheets(buffer: bytes, filename: str) -> list[dict]:
    if filename.lower().endswith(".xls"):
        return _iter_xls(buffer)
    if not filename.lower().endswith((".xlsx", ".xlsm")):
        raise ValueError("UNSUPPORTED_FORMAT")
    return _iter_xlsx(buffer)


def _header_scan(sheet: dict) -> list[dict]:
    rows = sheet["rows"]
    width = max((len(r) for r in rows), default=0)
    candidates = []
    for idx, row in enumerate(rows[:60]):
        row = _fill_merged_header(sheet, idx, width)
        mapping = {}
        labels = {}
        confidences = {}
        score = 0.0
        for col, value in enumerate(row):
            label = str(value or "").strip()
            if _IGNORE_HEADERS.search(label):
                continue
            match = _match_header(value)
            if match:
                field, confidence = match
                if field not in mapping or confidence > confidences.get(field, 0):
                    mapping[field] = col
                    labels[col] = label
                    confidences[field] = confidence
                    score += confidence + (1.0 if field in _CORE_FIELDS else 0.2)
        if mapping:
            candidates.append({"header_row": idx, "mapping": mapping,
                               "labels": labels, "score": round(score, 3)})
    candidates.sort(key=lambda item: item["score"], reverse=True)
    return candidates


def _fill_merged_header(sheet: dict, header_row: int, width: int) -> list:
    row = list(sheet["rows"][header_row])
    for merged in sheet["merged"]:
        if merged["min_row"] <= header_row <= merged["max_row"]:
            for col in range(merged["min_col"], min(merged["max_col"] + 1, width)):
                if col >= len(row) or row[col] is None:
                    row[col] = merged["value"]
    return row


def _data_rows(sheet: dict, header_row: int, width: int) -> list[tuple[int, list]]:
    rows = []
    for idx in range(header_row + 1, len(sheet["rows"])):
        row = sheet["rows"][idx]
        if not any(v is not None and str(v).strip() for v in row):
            continue
        texts = [str(v).strip() for v in row if v is not None and str(v).strip()]
        if texts and _SUMMARY_RE.search(texts[0]):
            break
        if any(_SUMMARY_RE.search(t) for t in texts):
            continue
        rows.append((idx, row))
    return rows


def _dimension_triplet(value) -> tuple[float, float, float, str, bool] | None:
    text = str(value or "")
    match = _DIM_RE.search(text)
    if not match:
        labeled = []
        for label in ("L", "W", "H", "长", "宽", "高"):
            found = re.search(rf"{label}\s*[=:：]\s*(\d+(?:\.\d+)?)", text, re.I)
            if found:
                labeled.append(float(found.group(1)))
        if len(labeled) < 3:
            return None
        nums = labeled[:3]
        explicit = _unit(text)
        unit = explicit or _infer_unit(nums)[0]
        factor = _FACTOR.get(unit, 1.0)
        return nums[0] * factor, nums[1] * factor, nums[2] * factor, unit, explicit is None
    nums = [float(match.group(1)), float(match.group(3)), float(match.group(5))]
    units = [match.group(2), match.group(4), match.group(6)]
    explicit = [u for u in units if u]
    if explicit:
        unit = _unit(explicit[0]) or "mm"
        inferred = False
    else:
        unit, _conf, inferred = _infer_unit(nums)
    factor = _FACTOR.get(unit, 1.0)
    return nums[0] * factor, nums[1] * factor, nums[2] * factor, unit, inferred


def _source_raw(row: list, labels: dict[int, str], mapping: dict[str, int]) -> dict:
    return {
        field: {"column": _letter(col), "header": labels.get(col),
                "value": row[col] if col < len(row) else None}
        for field, col in mapping.items()
    }


def _issue(level: str, code: str, message: str, sheet: str, row: int, field: str | None = None) -> dict:
    return {"level": level, "code": code, "message": message,
            "sheet": sheet, "row": row, "field": field}


def _merged_cell(sheet: dict, row: int, col: int) -> tuple[Any, int | None]:
    """Value inherited from a merged range, plus its top row (0-based)."""
    for merged in sheet.get("merged", []):
        if merged["min_row"] <= row <= merged["max_row"] and merged["min_col"] <= col <= merged["max_col"]:
            top = merged["min_row"]
            rows = sheet["rows"]
            value = rows[top][merged["min_col"]] if top < len(rows) else None
            return (rows[row][col] if row < len(rows) and col < len(rows[row]) and rows[row][col] is not None else value), top
    return (sheet["rows"][row][col] if row < len(sheet["rows"]) and col < len(sheet["rows"][row]) else None), None


def _fill_key(sheet: dict, row: int, col: int) -> str | None:
    fills = sheet.get("fills") or {}
    if (row, col) in fills:
        return fills[(row, col)]
    for merged in sheet.get("merged", []):
        if merged["min_row"] <= row <= merged["max_row"] and merged["min_col"] <= col <= merged["max_col"]:
            return fills.get((merged["min_row"], merged["min_col"])) or fills.get((merged["min_row"], col))
    return None


def _augment_unit_columns(sheet: dict, header_row: int, mapping: dict[str, int],
                          labels: dict[int, str]) -> None:
    """Recognise unit-coded columns used by the Demo-style packing list.

    A header row can merge ``QTY.PER CASE`` across PCS/PKG units, so the unit
    cell in the first data rows is a more reliable signal than the header text.
    """
    width = max((len(r) for r in sheet["rows"]), default=0)
    data_rows = _data_rows(sheet, header_row, width)[:8]
    for col in range(max(0, width - 1)):
        unit = None
        for _index, row in data_rows:
            value, _parent = _merged_cell(sheet, _index, col + 1)
            text = _norm(value)
            if text:
                unit = text
                break
        if not unit:
            continue
        numeric = any(_number(_merged_cell(sheet, i, col)[0]) is not None for i, _r in data_rows)
        if not numeric:
            continue
        if unit in ("pkg", "pkgs", "package", "packages"):
            mapping["quantity"] = col
            labels[col] = "PKG"
        elif unit in ("kgpc", "kgpcs", "kgperpc", "kgperpiece"):
            mapping["piece_weight_kg"] = col
            mapping.pop("net_weight_kg", None)
            labels[col] = "KG/PC"
        elif unit == "pcs":
            mapping.setdefault("pieces", col)
            labels.setdefault(col, "PCS")
        elif unit == "kg":
            mapping["total_weight_kg"] = col
            labels[col] = "TOTAL.W"


def _build_items(sheet: dict, header_row: int, mapping: dict[str, int],
                 labels: dict[int, str], filename: str) -> tuple[list[CargoItem], list[dict]]:
    width = max((len(r) for r in sheet["rows"]), default=0)
    rows = _data_rows(sheet, header_row, width)
    items: list[CargoItem] = []
    issues: list[dict] = []
    for row_index, row in rows:
        raw = _source_raw(row, labels, mapping)
        def value(field):
            col = mapping.get(field)
            if col is None:
                return None
            return _merged_cell(sheet, row_index, col)[0]
        def text(field):
            v = value(field)
            return None if v is None or str(v).strip() == "" else str(v).strip()

        merge_parents = [
            parent for field, col in mapping.items()
            if (parent := _merged_cell(sheet, row_index, col)[1]) is not None
        ]
        merge_key = f"{sheet['name']}:{min(merge_parents)}" if merge_parents else None

        formula_sheet = sheet.get("formula_sheet")
        for field, col in mapping.items():
            if formula_sheet is not None and col < formula_sheet.max_column:
                formula_value = formula_sheet.cell(row_index + 1, col + 1).value
                data_value = row[col] if col < len(row) else None
                if isinstance(formula_value, str) and formula_value.startswith("=") and data_value is None:
                    issues.append(_issue("WARNING", "FORMULA_CACHE_MISSING",
                                         f"{field} 公式单元格无缓存结果，请重算或补充",
                                         sheet["name"], row_index + 1, field))

        dims = _dimension_triplet(value("dimensions")) if "dimensions" in mapping else None
        inferred = False
        length = width_mm = height = None
        unit = "mm"
        if dims:
            length, width_mm, height, unit, inferred = dims
        else:
            for field, target in (("length_mm", "l"), ("width_mm", "w"), ("height_mm", "h")):
                raw_num = value(field)
                num = _number(raw_num)
                if num is not None:
                    u = _unit(labels.get(mapping.get(field, -1), ""))
                    if u is None:
                        u, _c, inferred_one = _infer_unit([num])
                        inferred = inferred or inferred_one
                    if u == "mm":
                        converted = num
                    else:
                        converted = num * _FACTOR.get(u, 1.0)
                    if target == "l":
                        length = converted
                    elif target == "w":
                        width_mm = converted
                    else:
                        height = converted

        quantity_raw = value("quantity")
        quantity = _number(quantity_raw)
        if quantity is None:
            quantity = 1.0
            issues.append(_issue("INFO", "QUANTITY_DEFAULT",
                                 "未提供数量，按一行一件处理", sheet["name"], row_index + 1, "quantity"))
        if quantity <= 0:
            issues.append(_issue("BLOCKING", "INVALID_QUANTITY",
                                 "数量必须大于 0", sheet["name"], row_index + 1, "quantity"))
        if abs(quantity - round(quantity)) > 1e-6:
            issues.append(_issue("WARNING", "QUANTITY_NOT_INTEGER",
                                 f"数量 {quantity:g} 非整数，进入装柜时将按最接近整数处理",
                                 sheet["name"], row_index + 1, "quantity"))

        unit_weight = _number(value("unit_weight_kg"))
        total_weight = _number(value("total_weight_kg"))
        net_weight = _number(value("net_weight_kg"))
        piece_weight = _number(value("piece_weight_kg"))
        pieces = _number(value("pieces"))
        weight_basis = "unit" if unit_weight is not None else "unknown"
        if unit_weight is None and total_weight is not None and quantity:
            unit_weight = total_weight / quantity
            if quantity == 1:
                weight_basis = "package_total"
            else:
                weight_basis = "total_divided"
                issues.append(_issue("WARNING", "WEIGHT_BASIS_AMBIGUOUS",
                                     "仅提供总重量，已按数量折算单箱重量，请确认", sheet["name"],
                                     row_index + 1, "total_weight_kg"))
        if unit_weight is not None and total_weight is None:
            total_weight = unit_weight * quantity
        # A separate net column with no gross column: the sheet declared a net
        # weight and nothing else, so say exactly that instead of leaving the
        # basis "unknown" and letting a reader guess that 80 kg includes packing.
        if unit_weight is None and total_weight is None and net_weight is not None:
            weight_basis = "net_only"
        # A weight column headed neither net nor gross ("TOTAL.W") gives no
        # basis on its own.  When the cell equals per-piece net weight x pieces,
        # the column is demonstrably a net line total: record that, so no
        # downstream consumer can call the number a gross weight.  The value
        # itself is untouched.
        if (weight_basis in ("package_total", "total_divided")
                and weight_semantics.proven_line_total(piece_weight, pieces, total_weight) is not None):
            weight_basis = "line_total_net"
        if unit_weight is not None and total_weight is not None and quantity:
            expected = unit_weight * quantity
            if abs(total_weight - expected) > max(0.05, expected * 0.02):
                issues.append(_issue("WARNING", "WEIGHT_MISMATCH",
                                     f"总重量 {total_weight:.2f} 与数量×单重 {expected:.2f} 不一致",
                                     sheet["name"], row_index + 1, "total_weight_kg"))

        calculated_volume = ((length or 0) * (width_mm or 0) * (height or 0)) / 1e9 if length and width_mm and height else None
        declared_volume = _number(value("volume_cbm"))
        volume_basis = "calculated"
        if declared_volume is not None:
            volume_basis = "declared"
            target = calculated_volume
            if target and abs(declared_volume - target) > max(0.0005, target * 0.03):
                issues.append(_issue("WARNING", "VOLUME_MISMATCH",
                                     f"来源体积 {declared_volume:.6f} m³ 与长宽高计算 {target:.6f} m³ 不一致",
                                     sheet["name"], row_index + 1, "volume_cbm"))

        code = text("cargo_code") or text("case_id") or f"ROW{row_index + 1}"
        name = text("cargo_name") or code
        if not (length and width_mm and height):
            issues.append(_issue("BLOCKING", "MISSING_DIMENSION",
                                 "缺少完整长宽高，不能进入空间计算", sheet["name"], row_index + 1, "dimensions"))
        if inferred:
            issues.append(_issue(
                "INFO" if unit == "mm" else "WARNING",
                "UNIT_INFERRED",
                f"尺寸单位未明确，按 {unit} 解释，请确认", sheet["name"], row_index + 1, "dimensions"))
        fragile = _bool(value("fragile")) is True
        can_rotate = _bool(value("can_rotate"))
        can_stack = _bool(value("can_stack"))
        total_volume = calculated_volume * quantity if calculated_volume else None
        confidence = 0.45
        confidence += 0.2 if length and width_mm and height else 0
        confidence += 0.15 if unit_weight is not None else 0
        confidence += 0.1 if value("quantity") is not None else 0
        confidence += 0.1 if text("cargo_name") else 0
        item = CargoItem(
            cargo_code=code, cargo_name=name,
            length_mm=round(length, 3) if length else None,
            width_mm=round(width_mm, 3) if width_mm else None,
            height_mm=round(height, 3) if height else None,
            quantity=quantity, unit_weight_kg=unit_weight,
            total_weight_kg=total_weight, net_weight_kg=net_weight,
            volume_cbm=round(calculated_volume, 6) if calculated_volume else declared_volume,
            total_volume_cbm=round(total_volume, 6) if total_volume else None,
            declared_volume_cbm=declared_volume, volume_basis=volume_basis,
            supplier=text("supplier"), cargo_group=text("cargo_group"),
            package_type=text("package_type") or "Box", source_file=filename,
            source_sheet=sheet["name"], source_row=row_index + 1,
            case_id=text("case_id") or code,
            color_group=(
                _fill_key(sheet, row_index, mapping.get("case_id", -1))
                or _fill_key(sheet, row_index, mapping.get("cargo_code", -1))
                or _fill_key(sheet, row_index, mapping.get("cargo_name", -1))
            ),
            remarks=text("remarks"), marks=text("marks"),
            merge_key=merge_key, piece_weight_kg=piece_weight, pieces=pieces,
            p_sales_exact_two_layers=is_p_sales(text("remarks")),
            raw_values=raw, recognition_confidence=round(min(1.0, confidence), 3),
            orientation_constraints={"can_rotate": can_rotate, "can_stack": can_stack},
            stacking_constraints={"max_top_load_kg": _number(value("max_top_load_kg")),
                                  "max_stack_layers": _number(value("max_stack_layers"))},
            fragile=fragile,
            can_rotate=can_rotate, can_stack=can_stack,
            issues=[i for i in issues if i["sheet"] == sheet["name"] and i["row"] == row_index + 1],
            weight_basis=weight_basis,
        )
        items.append(item)
    seen: dict[str, int] = {}
    for item in items:
        seen[item.cargo_code] = seen.get(item.cargo_code, 0) + 1
    for code, count in seen.items():
        if count > 1:
            issues.append(_issue("WARNING", "DUPLICATE_CARGO_CODE",
                                 f"货物编号 {code} 出现 {count} 次", sheet["name"], 0))
    if not items:
        issues.append(_issue("BLOCKING", "NO_CARGO_ITEMS",
                             "未识别到货物数据行", sheet["name"], header_row + 1))
    return items, issues


def _detail_weight_sums(items: list[CargoItem]) -> dict:
    """Sum the parsed line weights, and the derived net sum.

    ``total_weight_kg`` is whatever the mapped weight column holds — this helper
    never decides what that means on its own.  The net figure is only asserted
    when the column agrees with ``per-piece net weight x piece count`` on the
    rows that carry both; a column that agrees on most rows is reported as such
    ("line_total_matches_piece_net_on_78_of_80_rows") instead of as a clean
    identity, and the disagreeing rows are listed so they can be inspected.
    """
    empty = {"line_total_kg": None, "net_kg": None, "net_source": None,
             "rows_checked": 0, "rows_consistent": 0, "mismatch_rows": []}
    if not items:
        return empty
    line_total = sum((item.total_weight_kg or 0.0) for item in items)
    checked = 0
    consistent = 0
    mismatched: list[int] = []
    for item in items:
        if (item.piece_weight_kg is None or item.pieces is None
                or item.total_weight_kg is None):
            continue
        checked += 1
        expected = item.piece_weight_kg * item.pieces
        if abs(expected - item.total_weight_kg) <= max(0.05, abs(item.total_weight_kg) * 1e-4):
            consistent += 1
        else:
            mismatched.append(item.source_row)
    net_kg: float | None = None
    net_source: str | None = None
    if checked and consistent == checked:
        net_kg = round(line_total, 3)
        net_source = "line_total_equals_piece_net_times_pieces"
    elif checked and consistent >= 0.95 * checked:
        net_kg = round(line_total, 3)
        net_source = f"line_total_matches_piece_net_on_{consistent}_of_{checked}_rows"
    elif items and all(item.net_weight_kg is not None for item in items):
        net_kg = round(sum(item.net_weight_kg for item in items), 3)
        net_source = "net_column"
    return {"line_total_kg": round(line_total, 3), "net_kg": net_kg,
            "net_source": net_source, "rows_checked": checked,
            "rows_consistent": consistent, "mismatch_rows": mismatched}


def inspect_workbook(buffer: bytes, filename: str, mapping_override: dict | None = None,
                     sheet_name: str | None = None, header_row: int | None = None) -> dict:
    sheets = _load_sheets(buffer, filename)
    summaries = []
    selected = None
    all_candidates = []
    for sheet in sheets:
        candidates = _header_scan(sheet)
        if not candidates:
            summaries.append({"name": sheet["name"], "header_row": None,
                              "data_rows": 0, "recognized_fields": [], "score": 0})
            continue
        candidate = candidates[0]
        if not any(key in candidate["mapping"] for key in
                   ("cargo_name", "dimensions", "length_mm", "width_mm", "height_mm")):
            summaries.append({"name": sheet["name"], "header_row": candidate["header_row"] + 1,
                              "data_rows": 0, "recognized_fields": sorted(candidate["mapping"]),
                              "score": candidate["score"]})
            continue
        all_candidates.append((sheet, candidate))
        if sheet_name and sheet["name"] == sheet_name:
            selected = (sheet, candidate)
        summaries.append({
            "name": sheet["name"], "header_row": candidate["header_row"] + 1,
            "data_rows": len(_data_rows(sheet, candidate["header_row"], 80)),
            "recognized_fields": sorted(candidate["mapping"]),
            "score": candidate["score"],
        })
    if selected is None:
        best = max(sheets, key=lambda sh: (_header_scan(sh)[0]["score"] if _header_scan(sh) else -1), default=None)
        if best is None:
            return {"ok": False, "sheets": summaries, "issues": [
                {"level": "BLOCKING", "code": "NO_HEADER", "message": "没有找到可识别的货物表头"}]}
        cand = _header_scan(best)[0]
        selected = (best, cand)
    sheet, candidate = selected
    header_row = candidate["header_row"] if header_row is None else max(0, header_row - 1)
    width = max((len(r) for r in sheet["rows"]), default=0)
    merged_header = _fill_merged_header(sheet, header_row, width)
    mapping = candidate["mapping"]
    labels = candidate["labels"]
    _augment_unit_columns(sheet, header_row, mapping, labels)
    combined_sheets = [sheet["name"]]
    if sheet_name is None and not mapping_override and len(all_candidates) > 1:
        # Multiple cargo sheets with their own header positions are combined;
        # a user-selected sheet (or an explicit mapping) switches to one-sheet
        # mode so a mapping can never be silently applied to another layout.
        items = []
        issues = []
        for other_sheet, other_candidate in all_candidates:
            other_width = max((len(r) for r in other_sheet["rows"]), default=0)
            other_header = _fill_merged_header(other_sheet, other_candidate["header_row"], other_width)
            _augment_unit_columns(other_sheet, other_candidate["header_row"],
                                  other_candidate["mapping"], other_candidate["labels"])
            other_items, other_issues = _build_items(
                other_sheet, other_candidate["header_row"], other_candidate["mapping"],
                other_candidate["labels"], filename,
            )
            items.extend(other_items)
            issues.extend(other_issues)
        combined_sheets = [s["name"] for s, _ in all_candidates]
    else:
        if mapping_override:
            for field, col in mapping_override.items():
                if field not in _STANDARD_FIELDS or col is None:
                    continue
                if isinstance(col, int):
                    idx = col
                else:
                    match = re.fullmatch(r"[A-Za-z]+", str(col).strip())
                    if match:
                        idx = 0
                        for ch in match.group(0).upper():
                            idx = idx * 26 + (ord(ch) - 64)
                        idx -= 1
                    else:
                        continue
                if 0 <= idx < width:
                    mapping[field] = idx
                    labels[idx] = str(merged_header[idx] or "")
        items, issues = _build_items(sheet, header_row, mapping, labels, filename)
    items, group_issues = group_case_items(items)
    issues.extend(group_issues)
    mapping_view = {}
    for field, col in sorted(mapping.items()):
        mapping_view[field] = {
            "column": _letter(col), "header": labels.get(col), "confidence": 0.95,
        }
    data_rows_all = _data_rows(sheet, header_row, width)
    columns = []
    for col in range(width):
        header = merged_header[col] if col < len(merged_header) else None
        samples = [
            row[col] for _idx, row in data_rows_all[:5]
            if col < len(row) and row[col] is not None and str(row[col]).strip()
        ][:3]
        columns.append({"column": _letter(col), "header": header, "samples": samples})
    total_packages = sum(max(1, int(round(max(0, item.quantity)))) for item in items)
    total_weight = sum((item.total_weight_kg or 0) for item in items)
    total_volume = sum((item.total_volume_cbm or 0) for item in items)
    preview_packages = to_packages(items, expand_quantity=True)
    items_view = [item.to_dict() for item in items]

    # Footer declarations are read from the rows *below* the last parsed line,
    # so the line-item header can never be mistaken for a totals block.
    sheet_items = [item for item in items if item.source_sheet == sheet["name"]]
    footer_start = (max(item.source_row for item in sheet_items)
                    if sheet_items else header_row + 1)
    detail = _detail_weight_sums(sheet_items)
    weight_audit = build_weight_audit(
        sheets,
        sheet_name=sheet["name"],
        start_row=footer_start,
        weight_column=mapping.get("total_weight_kg"),
        detail_line_total_kg=detail["line_total_kg"],
        detail_net_kg=detail["net_kg"],
        detail_net_source=detail["net_source"],
        detail_row_check=detail,
        package_count=total_packages,
        # Nothing in this import path carries a per-package gross weight that
        # the source itself declared as gross, so the audit must not see one.
        packages_with_verified_gross=0,
    )
    issues.extend(audit_issues(weight_audit))
    return {
        "ok": True,
        "file_name": filename,
        "file_sha256": hashlib.sha256(buffer).hexdigest(),
        "sheets": summaries,
        "selected_sheet": sheet["name"],
        "combined_sheets": combined_sheets,
        "header_row": header_row + 1,
        "mapping": mapping_view,
        "columns": columns,
        "items": items_view,
        "packages": [p.to_dict() for p in preview_packages],
        "summary": {
            "item_count": len(items), "package_count": total_packages,
            "total_weight_kg": round(total_weight, 3),
            "total_volume_cbm": round(total_volume, 6),
            "blocking_count": sum(1 for i in issues if i["level"] == "BLOCKING"),
            "warning_count": sum(1 for i in issues if i["level"] == "WARNING"),
            "confidence": round(sum(i.recognition_confidence for i in items) / len(items), 3) if items else 0,
        },
        "issues": issues,
        "weight_audit": weight_audit,
    }


def group_case_items(items: list[CargoItem]) -> tuple[list[CargoItem], list[dict]]:
    """Merge multiple Excel goods lines that share one explicit CASE No.

    Only a safe, auditable merge is automatic: every line must be one outer
    package with identical dimensions.  A weight/dimension ambiguity is left to
    the user instead of being silently combined.
    """
    from dataclasses import replace
    groups: dict[str, list[CargoItem]] = {}
    order = []
    for item in items:
        # Only a *drawn* merge proves one outer package: when the package-count
        # cell spans several rows, every one of those rows reports the same
        # merge anchor.  Two rows that merely repeat the same CASE label are two
        # physical packages (the footer counts them separately), so grouping on
        # case_id alone silently deletes one -- that is how 98 became 97.
        key = item.merge_key if item.merge_key else f"__row__:{item.source_row}"
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(item)
    result = []
    issues = []
    repeated = {code for code, count in
                ((code, sum(1 for i in items if i.case_id == code))
                 for code in {i.case_id for i in items if i.case_id})
                if count > 1}
    for code in sorted(repeated):
        rows = [i.source_row for i in items if i.case_id == code]
        issues.append(_issue("INFO", "SAME_CASE_SEPARATE_PACKAGES",
                             f"CASE {code} 出现 {len(rows)} 次，按 {len(rows)} 个独立物理包装件处理"
                             f"（行 {', '.join(map(str, rows))}）",
                             items[0].source_sheet, rows[0], "case_id"))
    for key in order:
        group = groups[key]
        if len(group) == 1:
            result.append(group[0])
            continue
        first = group[0]
        case_ids = list(dict.fromkeys(x.case_id for x in group if x.case_id))
        combined_case_id = "+".join(case_ids) if len(case_ids) > 1 else (case_ids[0] if case_ids else None)
        same_dimensions = all(
            abs((x.length_mm or 0) - (first.length_mm or 0)) < 0.5
            and abs((x.width_mm or 0) - (first.width_mm or 0)) < 0.5
            and abs((x.height_mm or 0) - (first.height_mm or 0)) < 0.5
            for x in group
        )
        if not same_dimensions or any(abs(float(x.quantity) - 1) > 1e-6 for x in group):
            issues.append(_issue("WARNING", "CASE_GROUP_AMBIGUOUS",
                                 f"CASE {key} 有多行货物但尺寸或数量不一致，未自动合并",
                                 first.source_sheet, first.source_row, "case_id"))
            result.extend(group)
            continue
        total_weight = sum((x.total_weight_kg or 0) for x in group)
        total_volume = sum((x.total_volume_cbm or 0) for x in group)
        # The merged case's weight is the sum of its lines.  It may only be
        # called a net total when that sum is exactly the lines' own net weight
        # (per-piece x pieces); otherwise the class stays unlabelled.
        contained_net = sum((x.piece_weight_kg or 0) * (x.pieces or 0) for x in group)
        provable_net = (
            all(x.piece_weight_kg is not None and x.pieces for x in group)
            and abs(contained_net - total_weight) <= max(0.05, abs(total_weight) * 1e-4)
        )
        merged = replace(
            first,
            cargo_code=combined_case_id or first.cargo_code,
            case_id=combined_case_id,
            cargo_name=" + ".join(dict.fromkeys(x.cargo_name for x in group)),
            unit_weight_kg=total_weight,
            total_weight_kg=total_weight,
            net_weight_kg=sum((x.net_weight_kg or 0) for x in group) or None,
            total_volume_cbm=total_volume or None,
            quantity=1,
            derived_instance_ids=[],
            weight_basis="line_total_net" if provable_net else "package_total",
            issues=first.issues + [i for x in group[1:] for i in x.issues],
        )
        result.append(merged)
        issues.append(_issue("INFO", "CASE_GROUPED",
                             f"CASE {key} 的 {len(group)} 行货物合并为一个外包装，重量 {total_weight:g} kg",
                             first.source_sheet, first.source_row, "case_id"))
    return result, issues


def _split_weights(item: CargoItem, package_count: int) -> dict:
    """Put one line's weight into the field that describes it.

    The source cell holds a single number; what it *means* comes from
    ``weight_basis``.  A declared gross weight fills ``gross``; a net weight
    fills ``net``; an unlabelled package total fills neither — but it still
    fills the planning mass, because refusing to guess must not turn a 890 kg
    carton into a 0 kg one.
    """
    klass = weight_semantics.normalise_basis(item.weight_basis)
    count = max(1, package_count)
    per_package = item.unit_weight_kg
    if per_package is None and item.total_weight_kg is not None:
        per_package = item.total_weight_kg / count

    gross = per_package if klass in weight_semantics.VERIFIED_GROSS else None
    if klass in (weight_semantics.NET, weight_semantics.LINE_TOTAL_NET):
        net = per_package if per_package is not None else item.net_weight_kg
    else:
        # An unlabelled total is not net weight either; promoting it into the
        # net field would repeat the very substitution this split exists to stop.
        net = item.net_weight_kg
    planning = per_package if per_package is not None else net
    source = (f"{item.source_file}#{item.source_sheet}!{item.source_row}"
              if item.source_file else None)
    return {
        "gross": gross,
        "net": net,
        "planning": planning,
        "basis": klass if planning is not None else weight_semantics.MISSING,
        "piece_net": item.piece_weight_kg,
        "line_net": (net * count) if net is not None else None,
        "source": source,
        "estimated": klass == weight_semantics.ESTIMATED,
    }


def _physical_package_id(item: CargoItem, index: int) -> str:
    """Stable per-package identity: ``file#sheet#row#piece``.

    Derived only from the source location, never from list order or from the
    customer's CASE label, so the same workbook always yields the same ids and
    two rows sharing one CASE label stay two distinct packages.
    """
    name = Path(item.source_file).name if item.source_file else "workbook"
    sheet = item.source_sheet or "sheet"
    row = item.source_row or 0
    return f"{name}#{sheet}#{row}#{index + 1}"


def to_packages(items: list[CargoItem], expand_quantity: bool = True) -> list[CargoPackage]:
    packages: list[CargoPackage] = []
    used: set[str] = set()
    for item in items:
        n = max(1, int(round(item.quantity))) if expand_quantity else 1
        weights = _split_weights(item, n)
        # ``cargo_id`` is the display name, so it must still be unique: two rows
        # may carry the same code, and a solver keyed on a duplicate would treat
        # them as one package.  The suffix is applied here, in source order, so
        # the first row keeps the bare code.
        ids: list[str] = []
        for index in range(n):
            base = f"{item.cargo_code}-{index + 1}" if n > 1 else str(item.cargo_code)
            candidate = base
            suffix = 2
            while candidate in used:
                candidate = f"{base}-{suffix}"
                suffix += 1
            used.add(candidate)
            ids.append(candidate)
        item.derived_instance_ids = ids
        for index in range(n):
            packages.append(CargoPackage(
                cargo_id=ids[index],
                physical_package_id=_physical_package_id(item, index),
                description=item.cargo_name, package_type=item.package_type,
                quantity=1, package_count=1,
                length_mm=item.length_mm, width_mm=item.width_mm, height_mm=item.height_mm,
                gross_weight_kg=weights["gross"], net_weight_kg=weights["net"],
                planning_mass_kg=weights["planning"],
                planning_mass_basis=weights["basis"],
                piece_net_weight_kg=weights["piece_net"],
                line_net_weight_kg=weights["line_net"],
                weight_source=weights["source"], weight_estimated=weights["estimated"],
                can_rotate_90=item.can_rotate is not False,
                stackable=item.can_stack is True,
                stackable_known=item.can_stack is not None,
                fragile=item.fragile, source_refs=[{
                    "file": item.source_file, "sheet": item.source_sheet,
                    "row": item.source_row, "raw": item.raw_values,
                }], source_line_id=item.cargo_code,
                max_top_load_kg=item.stacking_constraints.get("max_top_load_kg"),
                max_stack_layers=(int(item.stacking_constraints["max_stack_layers"])
                                  if item.stacking_constraints.get("max_stack_layers") is not None else None),
                gross_weight_basis=item.weight_basis,
                declared_gross_weight_kg=item.total_weight_kg,
                case_id=item.case_id, color_group=item.color_group,
                remarks=item.remarks, supplier=item.supplier,
                pieces=item.pieces, piece_weight_kg=item.piece_weight_kg,
                p_sales_exact_two_layers=item.p_sales_exact_two_layers,
            ))
    return packages


def mapping_from_template(template: dict | None) -> tuple[dict | None, str | None, int | None]:
    if not template:
        return None, None, None
    return template.get("mapping") or {}, template.get("sheet_name"), template.get("header_row")
