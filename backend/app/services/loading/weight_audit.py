"""Weight declarations in a workbook footer, and how they reconcile.

A packing list usually states its own totals somewhere below the last line:
a ``TOTAL`` row, a ``N.W.(KGS)`` / ``G.W.(KGS)`` pair, and one row per
container with a case count and its own net/gross subtotal.  Those numbers are
evidence, not decoration — but they are also frequently inconsistent with each
other, and the line items rarely carry a per-package gross weight at all.

This module reads that footer the way a person would: by looking for weight
*labels*, not for fixed row or column numbers.  It then compares every
declaration with the recomputed detail sum and reports the differences instead
of choosing one of them.

Three rules are deliberate:

* Nothing here is written back.  A declaration never overwrites a package
  weight, and a difference is never "spread" across packages.
* A total is only called net or gross when the source labels it as such.
  An unlabelled line total stays ``unspecified``.
* A shipment-level gross weight with no per-container or per-package mapping
  stays shipment-level.  It may not be used to claim a container passed a
  payload check.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any

NET = "net"
GROSS = "gross"
UNSPECIFIED = "unspecified"

#: Relative tolerance for "these two numbers agree".  Floating-point sums of
#: 80 rows carrying one decimal place drift by well under 0.1 kg, so anything
#: larger than 1e-4 of the reference is a real difference, not rounding.
TOLERANCE_REL = 1e-4
#: Absolute floor so a tiny reference value does not produce false warnings.
TOLERANCE_ABS = 0.1

# ``N.W`` / ``N.W.`` / ``N.W.(KGS)`` / ``净重``, but never ``TOTAL.W`` and never
# the ``No.`` of "Container No.".
_WEIGHT_LABELS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (NET, re.compile(r"(?<![a-z])n\.?\s*w\.?(?![a-z])|net\s*(?:weight|wt)|净重",
                     re.IGNORECASE)),
    (GROSS, re.compile(r"(?<![a-z])g\.?\s*w\.?(?![a-z])|gross\s*(?:weight|wt)|毛重",
                       re.IGNORECASE)),
)

_SUBTOTAL_LABEL = re.compile(r"(小计|小計|subtotal)", re.IGNORECASE)
_TOTAL_LABEL = re.compile(r"(合计|总计|总数|total|grand\s*total)", re.IGNORECASE)
#: A container row label in the footer block, e.g. ``20F``, ``40GP``, ``C1``.
_CONTAINER_LABEL = re.compile(r"^\s*(?:[1-5]?\d\s*(?:gp|hc|hq|f|ft|feet|rf)|c\s*\d+)\s*$",
                              re.IGNORECASE)


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _number(value: Any) -> float | None:
    if _is_number(value):
        return float(value)
    if isinstance(value, str):
        text = value.strip().replace(",", "")
        if re.fullmatch(r"-?\d+(?:\.\d+)?", text):
            return float(text)
    return None


def _is_blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _row_is_blank(row: list) -> bool:
    return all(_is_blank(value) for value in row)


def _row_text(row: list) -> str:
    return " ".join(str(v).strip() for v in row if isinstance(v, str) and v.strip())


def _merged_span(sheet: dict, row_index: int, col_index: int) -> tuple[int, int]:
    for merged in sheet.get("merged") or []:
        if (merged["min_row"] <= row_index <= merged["max_row"]
                and merged["min_col"] <= col_index <= merged["max_col"]):
            return int(merged["min_col"]), int(merged["max_col"])
    return col_index, col_index


def _weight_labels(sheet: dict, row_index: int) -> list[tuple[str, int, str]]:
    """Return ``(weight_type, column, label_text)`` for a row's weight labels."""
    row = (sheet.get("rows") or [])[row_index]
    found: list[tuple[str, int, str]] = []
    seen: set[tuple[str, int]] = set()
    for col_index, value in enumerate(row):
        if not isinstance(value, str):
            continue
        text = value.strip()
        if not text:
            continue
        for weight_type, pattern in _WEIGHT_LABELS:
            if not pattern.search(text):
                continue
            left, _right = _merged_span(sheet, row_index, col_index)
            key = (weight_type, left)
            if key in seen:
                continue
            seen.add(key)
            found.append((weight_type, left, text))
    return found


def _leftmost_text(row: list, skip_cols: set[int]) -> str | None:
    for col_index, value in enumerate(row):
        if col_index in skip_cols:
            continue
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _first_number_before(row: list, limit: int, skip_cols: set[int]) -> float | None:
    for col_index in range(min(limit, len(row))):
        if col_index in skip_cols:
            continue
        number = _number(row[col_index])
        if number is not None:
            return number
    return None


def _nearest_number_after(row: list, start: int) -> float | None:
    """The first meaningful cell to the right of a label, if it is numeric.

    A text cell in between means the label describes something else (for
    example the ``N.W.`` column heading of a table), so no total is claimed.
    """
    for col_index in range(start + 1, len(row)):
        value = row[col_index]
        if _is_blank(value):
            continue
        return _number(value)
    return None


def _cell_ref(column: int, row_index: int) -> str:
    letters = ""
    value = column + 1
    while value:
        value, remainder = divmod(value - 1, 26)
        letters = chr(65 + remainder) + letters
    return f"{letters}{row_index + 1}"


# --------------------------------------------------------------------------- records
@dataclass
class SourceWeightTotal:
    """One weight figure stated by the source, traceable to a single cell."""

    weight_type: str            # net | gross | unspecified
    value_kg: float
    source_sheet: str
    source_cell: str
    source_row: int             # 1-based, as Excel shows it
    source_column: str
    source_label: str
    scope: str                  # detail | shipment | container | group
    container_label: str | None = None
    identification_method: str = "labelled_total"
    confidence: float = 0.9
    status: str = "DECLARED"
    note: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class ContainerSubtotal:
    """One row of a footer block: a container (or group) and its own subtotals."""

    label: str | None
    group_kind: str             # container | group
    case_quantity: float | None
    net_weight_kg: float | None
    gross_weight_kg: float | None
    source_sheet: str
    source_rows: list[int] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class ReconciliationWarning:
    """A difference between a recomputed detail sum and a source declaration."""

    subtype: str
    weight_type: str
    detail_sum_kg: float | None
    declared_kg: float | None
    difference_kg: float | None
    difference_pct: float | None
    cells: list[str]
    message: str
    recommendation: str
    affects_formal_payload: bool
    severity: str = "warning"
    code: str = "DATA_RECONCILIATION_WARNING"

    def to_dict(self) -> dict:
        return asdict(self)

    def to_issue(self) -> dict:
        """The shape ``excel_engine`` uses for its own issue list."""
        return {
            "level": self.severity.upper(),
            "code": self.code,
            "message": self.message,
            "sheet": None,
            "row": None,
            "field": "weight",
            "subtype": self.subtype,
            "weight_type": self.weight_type,
            "detail_sum_kg": self.detail_sum_kg,
            "declared_kg": self.declared_kg,
            "difference_kg": self.difference_kg,
            "difference_pct": self.difference_pct,
            "cells": self.cells,
            "recommendation": self.recommendation,
            "affects_formal_payload": self.affects_formal_payload,
        }


def _tolerance(reference: float | None) -> float:
    if reference is None:
        return TOLERANCE_ABS
    return max(TOLERANCE_ABS, abs(reference) * TOLERANCE_REL)


def _difference(detail: float | None, declared: float | None) -> float | None:
    if detail is None or declared is None:
        return None
    return round(detail - declared, 3)


def _difference_pct(detail: float | None, declared: float | None) -> float | None:
    difference = _difference(detail, declared)
    if difference is None or not declared:
        return None
    return round(difference / declared * 100, 4)


# --------------------------------------------------------------------------- scanning
def scan_footer(sheet: dict, start_row: int, weight_column: int | None = None) -> dict:
    """Read the weight declarations below the last line item.

    ``start_row`` is 0-based and must point *after* the last data row, so the
    line-item header can never be mistaken for a totals block.
    """
    rows = sheet.get("rows") or []
    sheet_name = str(sheet.get("name") or "")
    totals: list[SourceWeightTotal] = []
    subtotals: list[ContainerSubtotal] = []
    notes: list[str] = []
    consumed: set[int] = set()

    # 1. The unlabelled line-total row (``TOTAL:`` / ``合计``) is described by
    #    the mapped weight column, which is the only column we can trust here.
    if weight_column is not None:
        for row_index in range(max(0, start_row), len(rows)):
            if row_index in consumed:
                continue
            row = rows[row_index]
            if weight_column >= len(row):
                continue
            if not _TOTAL_LABEL.search(_row_text(row)):
                continue
            value = _number(row[weight_column])
            if value is None:
                continue
            totals.append(SourceWeightTotal(
                weight_type=UNSPECIFIED,
                value_kg=value,
                source_sheet=sheet_name,
                source_cell=_cell_ref(weight_column, row_index),
                source_row=row_index + 1,
                source_column=_cell_ref(weight_column, row_index).rstrip("0123456789"),
                source_label=_leftmost_text(row, set()) or "TOTAL",
                scope="detail",
                identification_method="detail_total_row",
                confidence=0.9,
                note="逐行重量列的合计行；列标题未声明净重/毛重，此处不推断。",
            ))
            consumed.add(row_index)

    # 2. A block whose header names two weight columns (N.W. and G.W.) is a
    #    per-container (or per-group) table.  Its data rows are the rows below
    #    that still carry a number in those columns.
    row_index = max(0, start_row)
    while row_index < len(rows):
        labels = _weight_labels(sheet, row_index)
        types = {weight_type for weight_type, _col, _text in labels}
        # Two different weight types in the *same* cell ("G.W./N.W.") describe one
        # column, not a two-column table; reading it as a block would invent a
        # structure that is not there.
        if len(types) < 2 or len({col for _t, col, _x in labels}) < 2:
            row_index += 1
            continue
        columns: dict[str, int] = {}
        for weight_type, col_index, _text in labels:
            columns.setdefault(weight_type, col_index)
        consumed.add(row_index)
        header_index = row_index
        block_rows: list[int] = []
        probe = row_index + 1
        while probe < len(rows):
            row = rows[probe]
            if _row_is_blank(row):
                break
            # Only a *new block header* ends the block.  A weight label that sits
            # beside the block (e.g. "G.W.(KGS):" in a right-hand column) does
            # not: that row still belongs to the same table.
            header_labels = [label for label in _weight_labels(sheet, probe)
                             if label[1] in columns.values()]
            if len({weight_type for weight_type, _c, _t in header_labels}) >= 2:
                break
            if _SUBTOTAL_LABEL.search(_row_text(row)):
                notes.append(f"第 {probe + 1} 行是小计行，已排除在分柜合计之外")
                break
            if not any(_number(row[c]) is not None
                       for c in columns.values() if c < len(row)):
                break
            block_rows.append(probe)
            probe += 1

        weight_cols = set(columns.values())
        for block_index in block_rows:
            row = rows[block_index]
            label = _leftmost_text(row, weight_cols)
            net = _number(row[columns[NET]]) if NET in columns and columns[NET] < len(row) else None
            gross = (_number(row[columns[GROSS]])
                     if GROSS in columns and columns[GROSS] < len(row) else None)
            first_weight_col = min(weight_cols)
            case_quantity = _first_number_before(row, first_weight_col, weight_cols)
            subtotals.append(ContainerSubtotal(
                label=label,
                group_kind=("container"
                            if label and _CONTAINER_LABEL.match(label) else "group"),
                case_quantity=case_quantity,
                net_weight_kg=net,
                gross_weight_kg=gross,
                source_sheet=sheet_name,
                source_rows=[block_index + 1],
            ))
        row_index = max(probe, header_index + 1)

    # 3. A labelled single figure ("G.W.(KGS): 49,756.9") is a shipment-level
    #    declaration.  Only rows carrying exactly one weight label qualify:
    #    with two labels on one row there is no way to attribute the number.
    for row_index, row in enumerate(rows):
        if row_index < max(0, start_row) or row_index in consumed:
            continue
        labels = _weight_labels(sheet, row_index)
        if len({weight_type for weight_type, _c, _t in labels}) != 1:
            continue
        weight_type, col_index, text = labels[0]
        value = _nearest_number_after(row, col_index)
        if value is None:
            continue
        totals.append(SourceWeightTotal(
            weight_type=weight_type,
            value_kg=value,
            source_sheet=sheet_name,
            source_cell=_cell_ref(col_index, row_index),
            source_row=row_index + 1,
            source_column=_cell_ref(col_index, row_index).rstrip("0123456789"),
            source_label=text,
            scope="shipment",
            identification_method="labelled_total",
            confidence=0.95,
            note="表尾标签直接声明的整票重量。",
        ))
        consumed.add(row_index)

    return {
        "sheet": sheet_name,
        "source_weight_totals": totals,
        "container_subtotals": subtotals,
        "notes": notes,
    }


# --------------------------------------------------------------------------- reconciliation
def _pick(totals: list[SourceWeightTotal], weight_type: str, scope: str) -> SourceWeightTotal | None:
    for total in totals:
        if total.weight_type == weight_type and total.scope == scope:
            return total
    return None


def build_weight_audit(sheets: list[dict], *,
                       sheet_name: str | None = None,
                       start_row: int = 0,
                       weight_column: int | None = None,
                       detail_line_total_kg: float | None = None,
                       detail_net_kg: float | None = None,
                       detail_net_source: str | None = None,
                       detail_row_check: dict | None = None,
                       detail_gross_kg: float | None = None,
                       packages_with_verified_gross: int = 0,
                       package_count: int | None = None,
                       declared_weight_is_gross: bool = False) -> dict:
    """Scan the footer and reconcile it against the recomputed detail sums.

    ``detail_line_total_kg`` is the sum of the parsed line weights; the audit
    never assumes what that column means.  ``detail_net_kg`` is the net sum when
    it can be derived from per-piece net weight, and is ``None`` otherwise.

    ``detail_gross_kg`` is the sum of the *per-package* gross weights, and is
    only passed when every package carries one.  When it is present the declared
    gross is compared against gross -- not against net, which would manufacture
    a "difference" out of the very thing the two columns are supposed to
    describe.  Left ``None`` (the historical call sites), the comparison falls
    back to net and reports the missing per-package evidence, as before.

    ``declared_weight_is_gross`` says the single weight column was read as gross
    because the customer's profile says that is what their documents mean.  The
    three gross numbers a sheet like that carries -- per carton, per container,
    and the footer declaration -- are then reported as *one* disagreement
    instead of three, because they are one question: which gross is the real
    one.  Nothing is averaged and nothing is apportioned.
    """
    sheet = None
    if sheet_name:
        sheet = next((s for s in sheets if s.get("name") == sheet_name), None)
    if sheet is None and sheets:
        sheet = sheets[0]

    scanned = (scan_footer(sheet, start_row, weight_column)
               if sheet is not None else
               {"sheet": None, "source_weight_totals": [], "container_subtotals": [], "notes": []})
    totals: list[SourceWeightTotal] = scanned["source_weight_totals"]
    subtotals: list[ContainerSubtotal] = scanned["container_subtotals"]

    detail_total = _pick(totals, UNSPECIFIED, "detail")
    declared_net = _pick(totals, NET, "shipment")
    declared_gross = _pick(totals, GROSS, "shipment")

    container_net = [s.net_weight_kg for s in subtotals if s.net_weight_kg is not None]
    container_gross = [s.gross_weight_kg for s in subtotals if s.gross_weight_kg is not None]
    container_net_sum = round(sum(container_net), 3) if container_net else None
    container_gross_sum = round(sum(container_gross), 3) if container_gross else None
    container_case_sum = [s.case_quantity for s in subtotals if s.case_quantity is not None]

    warnings: list[ReconciliationWarning] = []

    def warn(subtype: str, weight_type: str, detail: float | None, declared: float | None,
             cells: list[str], message: str, recommendation: str,
             affects_formal_payload: bool, severity: str = "warning") -> None:
        warnings.append(ReconciliationWarning(
            subtype=subtype,
            weight_type=weight_type,
            detail_sum_kg=None if detail is None else round(detail, 3),
            declared_kg=None if declared is None else round(declared, 3),
            difference_kg=_difference(detail, declared),
            difference_pct=_difference_pct(detail, declared),
            cells=[cell for cell in cells if cell],
            message=message,
            recommendation=recommendation,
            affects_formal_payload=affects_formal_payload,
            severity=severity,
        ))

    detail_cells = [detail_total.source_cell] if detail_total else []
    net_cells = [declared_net.source_cell] if declared_net else []
    gross_cells = [declared_gross.source_cell] if declared_gross else []

    # Is the line-total column the same number as the derived net sum?  If so we
    # have proof that the column is net, and no gross may be claimed from it.
    line_total_is_net = (
        detail_net_kg is not None and detail_line_total_kg is not None
        and abs(detail_line_total_kg - detail_net_kg) <= _tolerance(detail_net_kg)
    )

    if detail_net_kg is not None and declared_net is not None:
        if abs(detail_net_kg - declared_net.value_kg) > _tolerance(declared_net.value_kg):
            warn("DETAIL_NET_VS_DECLARED_NET", NET, detail_net_kg, declared_net.value_kg,
                 detail_cells + net_cells,
                 f"逐行净重合计 {detail_net_kg:.1f}kg 与表尾声明 N.W. "
                 f"{declared_net.value_kg:.1f}kg 不一致"
                 f"（差额 {detail_net_kg - declared_net.value_kg:+.1f}kg）",
                 "请核对哪一行为准；系统不会自动改写其中任何一方。",
                 affects_formal_payload=True)

    if declared_gross is not None and declared_weight_is_gross and detail_gross_kg is not None:
        # One question, one finding: which gross does this shipment weigh?
        numbers = {"逐箱毛重合计": detail_gross_kg}
        if container_gross_sum is not None:
            numbers["分柜 G.W. 小计"] = container_gross_sum
        numbers["表尾声明 G.W."] = declared_gross.value_kg
        spread = max(numbers.values()) - min(numbers.values())
        if spread > _tolerance(declared_gross.value_kg):
            listing = "、".join(f"{name} {value:.1f}kg" for name, value in numbers.items())
            warn("GROSS_BASIS_INCONSISTENT", GROSS, detail_gross_kg,
                 declared_gross.value_kg, detail_cells + gross_cells,
                 f"按客户口径该重量列记毛重，但源单据出现三个毛重：{listing}，"
                 f"最大相差 {spread:.1f}kg。三者互不相等，这是源单据自身的毛重口径矛盾，"
                 "不是可以平掉的误差；系统三处原值全留，不做平均、不做分摊。",
                 "请制单人确认以哪一个毛重为准；装柜质量按逐箱毛重计算，"
                 "表尾与分柜声明仅作对照，不参与逐箱计算。",
                 affects_formal_payload=True)
    elif declared_gross is not None:
        if detail_gross_kg is not None:
            if abs(detail_gross_kg - declared_gross.value_kg) > _tolerance(declared_gross.value_kg):
                warn("GROSS_NOT_IN_DETAIL_LINES", GROSS, detail_gross_kg,
                     declared_gross.value_kg, detail_cells + gross_cells,
                     f"逐包毛重合计 {detail_gross_kg:.1f}kg 与表尾声明 G.W. "
                     f"{declared_gross.value_kg:.1f}kg 不一致"
                     f"（差额 {detail_gross_kg - declared_gross.value_kg:+.1f}kg）",
                     "请核对哪一行为准；系统不会自动改写其中任何一方。",
                     affects_formal_payload=True)
        else:
            # 明细只申报净重、毛重只在表尾（或分柜）声明，是箱单的常规写法，
            # 不是数据错误：G.W.−N.W. 就是包装重量，天然存在。把净重合计和
            # 声明 G.W. 相比，只会把包装重变成一个"差额"；再要求把它分摊到
            # 每件包装，等于用推算值替换源单据的申报值。两者都不做。
            # 这里只如实登记事实与口径，供人工知悉，不阻断确认。
            net_reference = (detail_net_kg if detail_net_kg is not None
                             else detail_line_total_kg)
            if (net_reference is not None
                    and abs(net_reference - declared_gross.value_kg)
                    > _tolerance(declared_gross.value_kg)):
                packaging_kg = round(declared_gross.value_kg - net_reference, 3)
                warn("GROSS_NOT_IN_DETAIL_LINES", GROSS, None, declared_gross.value_kg,
                     detail_cells + gross_cells,
                     f"表尾声明 G.W. {declared_gross.value_kg:.1f}kg；明细只有净重合计 "
                     f"{net_reference:.1f}kg，两者相差 {packaging_kg:+.1f}kg，"
                     "这部分是包装重量，属毛重/净重两个口径，不是数据差错。"
                     "系统按原值读取，不做任何分摊，也不改写任何一方。",
                     "装柜规划用明细净重，载荷口径记为整票声明 G.W.；"
                     "若需要逐件毛重，请提供逐箱毛重列，系统不会用推算值代替。",
                     affects_formal_payload=False, severity="info")

        if container_gross_sum is not None and abs(container_gross_sum - declared_gross.value_kg) > _tolerance(declared_gross.value_kg):
            warn("CONTAINER_GROSS_VS_DECLARED_GROSS", GROSS, container_gross_sum,
                 declared_gross.value_kg,
                 gross_cells + [f"{s.source_sheet}!{s.source_rows[0]}" for s in subtotals if s.gross_weight_kg is not None],
                 f"分柜 G.W. 小计之和 {container_gross_sum:.1f}kg 与表尾声明 G.W. "
                 f"{declared_gross.value_kg:.1f}kg 不一致"
                 f"（差额 {container_gross_sum - declared_gross.value_kg:+.1f}kg）；"
                 "同一份文件里出现了两个毛重口径，这是源单据自身的矛盾。",
                 "以哪一个为准需要制单人确认；系统保留两者，不做平均、不做分摊、不自行修正。",
                 affects_formal_payload=True)

    if container_net_sum is not None:
        reference = declared_net.value_kg if declared_net is not None else detail_net_kg
        if reference is not None and abs(container_net_sum - reference) > _tolerance(reference):
            warn("CONTAINER_NET_VS_DECLARED_NET", NET, container_net_sum, reference,
                 net_cells + [f"{s.source_sheet}!{s.source_rows[0]}" for s in subtotals if s.net_weight_kg is not None],
                 f"分柜 N.W. 小计之和 {container_net_sum:.1f}kg 与声明净重 "
                 f"{reference:.1f}kg 不一致"
                 f"（差额 {container_net_sum - reference:+.1f}kg）",
                 "请核对分柜小计；系统不会把差额自动补到任一柜。",
                 affects_formal_payload=True)

    # The footer block proves how many cases each container holds, but not
    # *which* cases.  Without case numbers the gross weight cannot be attached
    # to a specific container, so no per-container payload verdict is possible.
    container_attribution = "UNAVAILABLE"
    if subtotals and container_case_sum and package_count is not None:
        if sum(container_case_sum) != package_count:
            warn("CONTAINER_CASE_COUNT_VS_PACKAGES", "unspecified",
                 float(sum(container_case_sum)), float(package_count), [],
                 f"分柜件数合计 {sum(container_case_sum):g} 与解析出的包装数 "
                 f"{package_count} 不一致",
                 "请确认是否有包装未列入分柜统计。",
                 affects_formal_payload=False, severity="info")
    if container_gross_sum is not None:
        warn("CONTAINER_ATTRIBUTION_UNAVAILABLE", GROSS, None, None,
             [f"{s.source_sheet}!{s.source_rows[0]}" for s in subtotals],
             "表尾给出了分柜 G.W. 小计，但没有 CASE No. 与柜号的对应关系，"
             "无法据此判断某个柜子是否通过载荷校验。",
             "逐柜载荷结论保持 CONDITIONAL；如需正式结论，请提供按柜分组的箱号清单。",
             affects_formal_payload=True, severity="info")

    if not totals:
        warn("NO_DECLARED_TOTAL", UNSPECIFIED, detail_line_total_kg, None, [],
             "工作簿中没有找到可识别的重量声明（合计行或 N.W./G.W. 标签）。",
             "重量结论仅依据逐行数据，保持 CONDITIONAL。",
             affects_formal_payload=True, severity="info")

    # Rows whose line weight is not ``per-piece net weight x pieces``.  A merged
    # CASE (several goods lines packed into one outer carton) legitimately looks
    # like this, so it is reported for inspection rather than treated as an
    # error, and it never changes the totals.
    row_check = detail_row_check or {}
    mismatch_rows = row_check.get("mismatch_rows") or []
    if mismatch_rows:
        warn("PIECE_NET_ROW_MISMATCH", NET, detail_net_kg, detail_net_kg,
             [f"{scanned['sheet']}!{row}" for row in mismatch_rows],
             f"{len(mismatch_rows)} 行的行重量不等于「单件净重×件数」"
             f"（第 {', '.join(str(r) for r in mismatch_rows[:8])} 行）；"
             "这些行可能是一个外包装合并了多行货物，也可能是源表本身有误。",
             "明细净重按行合计采用；如需逐行确认，请核对这些行的 N.W./PCS/TOTAL.W。",
             affects_formal_payload=False, severity="info")

    # What the evidence actually supports — independent of what the solver
    # currently does with it.
    if package_count and packages_with_verified_gross >= package_count:
        payload_basis = "VERIFIED_GROSS"
    elif declared_gross is not None:
        payload_basis = "DECLARED_GROSS_ONLY"
    elif detail_net_kg is not None or detail_line_total_kg is not None:
        payload_basis = "NET_ONLY"
    else:
        payload_basis = "MISSING"

    blocking = [w for w in warnings if w.affects_formal_payload and w.severity == "warning"]
    if not totals:
        status = "NO_DECLARATION"
    elif blocking:
        status = "RECONCILIATION_WARNING"
    else:
        status = "RECONCILED"

    return {
        "ok": True,
        "sheet": scanned["sheet"],
        "scan_start_row": start_row + 1,
        "source_weight_totals": [t.to_dict() for t in totals],
        "container_subtotals": [s.to_dict() for s in subtotals],
        "notes": scanned["notes"],
        "detail": {
            "line_total_kg": None if detail_line_total_kg is None else round(detail_line_total_kg, 3),
            "net_kg": None if detail_net_kg is None else round(detail_net_kg, 3),
            "gross_kg": None if detail_gross_kg is None else round(detail_gross_kg, 3),
            "net_source": detail_net_source,
            "line_total_equals_net": line_total_is_net,
            "declared_total_cell": detail_total.source_cell if detail_total else None,
        },
        "declared": {
            "net_kg": declared_net.value_kg if declared_net else None,
            "net_cell": declared_net.source_cell if declared_net else None,
            "gross_kg": declared_gross.value_kg if declared_gross else None,
            "gross_cell": declared_gross.source_cell if declared_gross else None,
            "container_net_total_kg": container_net_sum,
            "container_gross_total_kg": container_gross_sum,
        },
        "differences": {
            "detail_vs_declared_net_kg": _difference(
                detail_net_kg, declared_net.value_kg if declared_net else None),
            "detail_vs_declared_gross_kg": _difference(
                detail_net_kg if detail_net_kg is not None else detail_line_total_kg,
                declared_gross.value_kg if declared_gross else None),
            "container_gross_vs_declared_gross_kg": _difference(
                container_gross_sum, declared_gross.value_kg if declared_gross else None),
            "container_net_vs_declared_net_kg": _difference(
                container_net_sum, declared_net.value_kg if declared_net else None),
        },
        "payload_basis": payload_basis,
        "formal_payload_allowed": payload_basis == "VERIFIED_GROSS",
        "container_attribution": container_attribution,
        "status": status,
        "warnings": [w.to_dict() for w in warnings],
    }


def audit_issues(audit: dict) -> list[dict]:
    """Turn the audit warnings into the issue rows the importer already emits."""
    issues = []
    for warning in audit.get("warnings") or []:
        issues.append({
            "level": str(warning.get("severity") or "warning").upper(),
            "code": warning.get("code") or "DATA_RECONCILIATION_WARNING",
            "message": warning.get("message"),
            "sheet": audit.get("sheet"),
            "row": None,
            "field": "weight",
            "subtype": warning.get("subtype"),
            "weight_type": warning.get("weight_type"),
            "detail_sum_kg": warning.get("detail_sum_kg"),
            "declared_kg": warning.get("declared_kg"),
            "difference_kg": warning.get("difference_kg"),
            "difference_pct": warning.get("difference_pct"),
            "cells": warning.get("cells"),
            "recommendation": warning.get("recommendation"),
            "affects_formal_payload": warning.get("affects_formal_payload"),
        })
    return issues
