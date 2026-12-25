"""Compatibility adapter: canonical cargo data -> the contract the app speaks.

``cargo_parser`` answers one question well: *what does this workbook contain*,
in three layers -- goods line, package group, physical package.  The rest of the
application was built against an older answer: ``items / packages / summary``,
one row per outer package, with ``quantity`` meaning "how many cartons".

This module is the only place that translation happens.  Both import entries
(``/loading/excel/import`` and ``/loading/parse-file``) call
``parse_document`` and then read the same dict, so they cannot drift apart --
which is exactly what happened before, when one entry used the Excel engine and
the other built packages straight from a row reader that could not see a
per-piece weight.

Three rules this adapter will not break:

* The three counts stay three numbers.  ``cargo_item_line_count`` (goods lines),
  ``package_group_count`` (CASE / NO groups) and ``physical_package_count``
  (cartons on the floor) are all reported; none is derived from another.
* Nothing is invented to make an old field look complete.  A missing gross
  weight stays ``None``; a legacy field with no canonical source is omitted
  rather than filled with a plausible number.
* Source evidence survives the translation.  Every legacy item carries the rows
  it was built from, and the preview keeps the per-column unit mapping.

Module layout::

    cargo_parser.parse_workbook
              |
              v
    canonical_parse()  ->  Shipment (+ multi-sheet merge)
              |
              v
    adapt_preview()    ->  legacy preview dict + canonical extras
    adapt_rows()       ->  legacy CargoRow dicts (for /loading/parse-file)
    adapt_packages()   ->  CargoPackage list (the solver's food)
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from . import cargo_parser, weight_audit as weight_audit_module, weight_semantics
from .cargo_parser import PackageGroup, Shipment
from .excel_engine import _load_sheets
from .manifest import CargoPackage

#: Bumped whenever the canonical shape of a preview changes in a way a saved
#: template or a client would notice.  Written into every response so an old
#: client can tell it is reading a new parse.
PARSER_VERSION = "universal-cargo-parser/1.0"

#: Legacy field name -> canonical field name.  Used when a client sends an old
#: mapping (a saved Excel template, or a hand-built ``mapping_json``) and the
#: core needs to be told which column is which.
LEGACY_TO_CANONICAL: dict[str, str] = {
    "cargo_code": "cargo_code",
    "cargo_name": "cargo_name",
    "case_id": "group_no",
    "dimensions": "dimensions",
    "length_mm": "length_mm",
    "width_mm": "width_mm",
    "height_mm": "height_mm",
    # ``quantity`` was the outer-package count in the old contract: it was what
    # ``to_packages`` expanded by.  Mapping it to ``package_count`` keeps that
    # meaning instead of silently turning 80 cartons into 6,942 pieces.
    "quantity": "package_count",
    "qty_per_package": "qty_per_package",
    "piece_weight_kg": "piece_net_weight",
    "net_weight_kg": "line_net_weight",
    "total_weight_kg": "group_gross_weight",
    "unit_weight_kg": "package_gross_weight",
    "volume_cbm": "volume_per_package",
    "package_type": "package_type",
    "supplier": "supplier",
    "marks": "marks",
    "remarks": "remarks",
    "fragile": "fragile",
    "can_rotate": "can_rotate",
    "can_stack": "can_stack",
    "max_top_load_kg": "max_top_load_kg",
    "max_stack_layers": "max_stack_layers",
}

#: The reverse view, for clients that still read the old field names.  A legacy
#: field is only published when the canonical parse actually has its source.
CANONICAL_TO_LEGACY: dict[str, str] = {
    "group_no": "case_id",
    "package_count": "quantity",
    "piece_net_weight": "piece_weight_kg",
    "line_net_weight": "net_weight_kg",
    "group_gross_weight": "total_weight_kg",
    "package_gross_weight": "unit_weight_kg",
    "volume_per_package": "volume_cbm",
    # Fields whose old and new names agree are copied verbatim.
    "cargo_code": "cargo_code",
    "cargo_name": "cargo_name",
    "dimensions": "dimensions",
    "length_mm": "length_mm",
    "width_mm": "width_mm",
    "height_mm": "height_mm",
    "package_type": "package_type",
    "supplier": "supplier",
    "marks": "marks",
    "remarks": "remarks",
    "fragile": "fragile",
    "can_rotate": "can_rotate",
    "can_stack": "can_stack",
    "max_top_load_kg": "max_top_load_kg",
    "max_stack_layers": "max_stack_layers",
}

#: P0/P1/P2 -> the three levels the importer has always emitted.
SEVERITY_TO_LEVEL = {"P0": "BLOCKING", "P1": "WARNING", "P2": "INFO"}


# ---------------------------------------------------------------------------
# Parsing: one document in, one canonical shipment out
# ---------------------------------------------------------------------------
def canonical_mapping(mapping: dict | None) -> dict | None:
    """Translate a legacy column mapping into canonical field names."""
    if not mapping:
        return None
    out: dict[str, Any] = {}
    for field, column in mapping.items():
        name = LEGACY_TO_CANONICAL.get(field)
        if name is None and field in cargo_parser.FIELD_ALIASES:
            name = field
        if name is None or column is None:
            continue
        out[name] = column
    return out or None


def parse_document(buffer: bytes, filename: str, *, sheet_name: str | None = None,
                   header_row: int | None = None,
                   mapping_override: dict | None = None,
                   customer_id: str | None = None) -> Shipment:
    """Parse a workbook, combining several cargo sheets the way the old UI did.

    A workbook may hold one cargo table per sheet (货物A / 货物B).  The old
    inspector summed them, and refusing to would quietly drop goods.  Combining
    only happens when the caller did not name a sheet: an explicit sheet (or an
    explicit mapping) is a statement that only that table counts.

    ``customer_id`` is only used to look up a customer profile that renames what
    the single weight column means.  A profile can also recognise its own
    documents from the company block the sheet prints, which is what makes the
    rule work for an upload that carries no customer yet.
    """
    canonical = canonical_mapping(mapping_override)
    shipment = cargo_parser.parse_workbook(buffer, filename, sheet_name,
                                           header_row, canonical)
    if not (sheet_name or mapping_override):
        _combine_extra_sheets(buffer, filename, shipment)
    _apply_customer_weight_basis(shipment, customer_id)
    return shipment


def _combine_extra_sheets(buffer: bytes, filename: str, shipment: Shipment) -> None:
    """Fold the other cargo sheets of the same workbook into ``shipment``."""
    extra = [(entry["name"], entry.get("header_row"))
             for entry in shipment.sheets
             if entry.get("header_row") and entry.get("data_rows")
             and entry["name"] != shipment.sheet_name]
    if not extra:
        return
    seen = {group.group_key for group in shipment.groups}
    for name, head in extra:
        other = cargo_parser.parse_workbook(buffer, filename, name, head, None)
        for group in other.groups:
            if group.group_key in seen:
                # Two sheets may both number their cases from 1.  The sheet is
                # part of the identity once they are combined.
                group.group_key = f"{name}!{group.group_key}"
                group.group_label = group.group_key
            seen.add(group.group_key)
            shipment.groups.append(group)
        for issue in other.issues:
            issue.setdefault("sheet", name)
            shipment.issues.append(issue)
        shipment.extra_sheets.append(name)


def _apply_customer_weight_basis(shipment: Shipment,
                                 customer_id: str | None) -> dict | None:
    """Re-label the single weight column when a customer profile says to.

    The rule is looked up, never assumed: no profile match means the historical
    net reading stays exactly as it was.
    """
    headers = [str(column.get("header") or "") for column in shipment.columns]
    rule = weight_semantics.match_basis_rule(
        shipment.company_text, customer_id=customer_id, headers=headers)
    if not rule:
        return None
    if str(rule.get("labeled_weight_is") or "").lower() != "gross":
        return None
    receipt = weight_semantics.apply_declared_gross_basis(shipment, rule)
    if receipt.get("applied"):
        headers_text = "、".join(receipt.get("matched_headers") or []) or "N.W./TOTAL.W"
        shipment.issues.append({
            "severity": "P2",
            "code": "WEIGHT_BASIS_FROM_CUSTOMER_PROFILE",
            "message": (
                f"{receipt.get('customer') or '该客户'}档案规定：本箱单唯一的重量列"
                f"（{headers_text}）按毛重读取，净重未申报。"
                "系统按原值记毛重，不做任何分摊；"
                "表尾与分柜仍保留各自声明的毛重，差异另行报出。"
            ),
            "row": shipment.header_row,
            "field": "line_net_weight",
        })
    return receipt


def combined_sheet_names(shipment: Shipment) -> list[str]:
    """Sheets that contributed goods, in the order they were read."""
    names = [shipment.sheet_name] if shipment.sheet_name else []
    for name in shipment.extra_sheets:
        if name not in names:
            names.append(name)
    return names


# ---------------------------------------------------------------------------
# Issues
# ---------------------------------------------------------------------------
def legacy_issues(shipment: Shipment, volume: dict) -> list[dict]:
    """Canonical issues + the volume note, in the importer's own issue shape."""
    issues: list[dict] = []
    for issue in shipment.issues:
        severity = str(issue.get("severity") or "P1")
        issues.append({
            "level": SEVERITY_TO_LEVEL.get(severity, "WARNING"),
            "severity": severity,
            "code": issue.get("code"),
            "message": issue.get("message"),
            "sheet": issue.get("sheet") or shipment.sheet_name,
            "row": issue.get("row"),
            "field": issue.get("field"),
            "source": "cargo_parser",
        })
    status = volume.get("volume_reconciliation_status")
    if status not in (None, "AGREES", "NOT_COMPARABLE"):
        issues.append({
            "level": "INFO",
            "severity": "P2",
            "code": "VOLUME_TWO_BASES",
            "message": (
                f"体积存在两种口径：逐行体积 "
                f"{volume.get('source_row_volume_total_m3')} m³，"
                f"物理包装体积 {volume.get('physical_package_volume_total_m3')} m³，"
                f"差额 {volume.get('volume_reconciliation_difference_m3')} m³。"
                "装柜空间按物理包装体积计算；两者均保留，不做调平。"
            ),
            "sheet": shipment.sheet_name,
            "row": None,
            "field": "volume",
            "source": "cargo_parser",
        })
    return issues


def blocking_reasons(issues: list[dict]) -> list[dict]:
    return [issue for issue in issues if issue.get("level") == "BLOCKING"]


# ---------------------------------------------------------------------------
# Legacy items: one entry per physical package family
# ---------------------------------------------------------------------------
def _family_items(shipment: Shipment) -> list[dict]:
    """The old ``items`` list, rebuilt from the canonical families.

    One entry per *physical package*, which is what the old contract meant: its
    ``quantity`` was expanded by ``to_packages`` to produce exactly these.  A
    carton holding two CASE numbers is one entry here and two groups in
    ``groups``, so neither statement is lost.
    """
    items: list[dict] = []
    for entry in shipment.families():
        groups: list[PackageGroup] = entry["groups"]
        head = groups[0]
        count = max(int(round(entry["count"] or 1)), 1)
        lines = [line for group in groups for line in group.lines]
        label = "+".join(group.group_key for group in groups)
        net = sum(group.net_weight_total_kg or 0 for group in groups) or None
        gross = sum(group.gross_weight_total_kg or 0 for group in groups) or None
        per_package_volume = next(
            (group.volume_per_package_m3 or group.computed_volume_m3
             for group in groups
             if group.volume_per_package_m3 or group.computed_volume_m3), None)
        mass = head.planning_mass_kg
        basis = head.planning_mass_basis
        if len(groups) > 1 and count != 1:
            mass, basis = None, "group_gross_not_per_package"
        pieces = sum(line.item_quantity or 0 for line in lines) or None
        item: dict = {
            "cargo_code": "+".join(line.cargo_code for line in lines if line.cargo_code) or label,
            "cargo_name": _label_for(groups),
            "length_mm": head.length_mm, "width_mm": head.width_mm,
            "height_mm": head.height_mm,
            "quantity": float(count),
            "unit_weight_kg": mass,
            "total_weight_kg": (round(mass * count, 3) if mass is not None else None),
            "net_weight_kg": (round(net / count, 3) if net is not None else None),
            # The gross this family states for one package, when the source (or
            # the customer's own profile) gave one.  Kept beside the net so a
            # consumer never has to guess which of the two it is holding.
            "gross_weight_kg": (round(gross / count, 3) if gross is not None else None),
            "volume_cbm": per_package_volume,
            "total_volume_cbm": (round(per_package_volume * count, 6)
                                 if per_package_volume is not None else None),
            "supplier": None,
            "cargo_group": None,
            "package_type": head.package_type,
            "source_file": shipment.file_name,
            "source_sheet": shipment.sheet_name,
            "source_row": lines[0].source_row if lines else None,
            "raw_values": lines[0].raw if lines else {},
            "recognition_confidence": 0.9,
            "user_confirmed_fields": [],
            "orientation_constraints": {},
            "stacking_constraints": _stacking(head),
            "fragile": any(group.fragile for group in groups),
            "can_rotate": head.can_rotate_90,
            "can_stack": head.stackable,
            "case_id": label,
            "color_group": None,
            "remarks": head.packing_note_raw,
            "marks": None,
            "merge_key": (label if len(groups) > 1 else None),
            "piece_weight_kg": _uniform_piece_net(lines),
            "pieces": pieces,
            "issues": [issue for group in groups for issue in group.issues],
            "declared_volume_cbm": per_package_volume,
            "weight_basis": basis,
            "volume_basis": head.volume_basis,
            "derived_instance_ids": [],
            # Canonical extras, for the confirmation screen.
            "group_keys": [group.group_key for group in groups],
            "package_group_count": len(groups),
            "physical_package_count": count,
            "cargo_item_line_count": len(lines),
            "net_weight_total_kg": net,
            "gross_weight_total_kg": gross,
            "planning_mass_kg": mass,
            "planning_mass_basis": basis,
            "length_mm_per_package": head.length_mm,
            "source_rows": [line.source_row for line in lines],
        }
        items.append(item)
    return items


def _stacking(group: PackageGroup) -> dict:
    out = {}
    if group.max_top_load_kg is not None:
        out["max_top_load_kg"] = group.max_top_load_kg
    if group.max_stack_layers is not None:
        out["max_stack_layers"] = group.max_stack_layers
    if group.stackable_known:
        out["stackable"] = group.stackable
    return out


def _uniform_piece_net(lines) -> float | None:
    values = {line.piece_net_weight_kg for line in lines
              if line.piece_net_weight_kg is not None}
    return values.pop() if len(values) == 1 else None


def _label_for(groups: list[PackageGroup]) -> str:
    names = [line.cargo_name for group in groups for line in group.lines if line.cargo_name]
    unique = list(dict.fromkeys(names))
    if not unique:
        return "+".join(group.group_key for group in groups)
    head = " + ".join(unique[:2])
    return head if len(unique) <= 2 else f"{head} 等 {len(unique)} 项"


# ---------------------------------------------------------------------------
# Mapping view
# ---------------------------------------------------------------------------
def mapping_view(shipment: Shipment) -> dict:
    """Canonical mapping, plus the legacy names a saved template still uses."""
    view: dict[str, dict] = {}
    for field, entry in shipment.mapping.items():
        view[field] = {
            "column": entry.get("column"),
            "header": entry.get("header"),
            "confidence": entry.get("confidence"),
            "unit_raw": entry.get("unit_raw"),
            "normalized_unit": entry.get("normalized_unit"),
            "mapping_method": entry.get("mapping_method"),
        }
    for canonical, legacy in CANONICAL_TO_LEGACY.items():
        if legacy in view or canonical not in view:
            continue
        view[legacy] = dict(view[canonical], canonical_field=canonical)
    return view


def columns_view(shipment: Shipment, sheets: list[dict]) -> list[dict]:
    """Per-column metadata, with the sample values the old UI shows."""
    rows = []
    for sheet in sheets:
        if sheet.get("name") == shipment.sheet_name:
            rows = sheet.get("rows") or []
            break
    head = max(0, (shipment.header_row or 1) - 1)
    data = rows[head + 1:head + 6]
    out = []
    for entry in shipment.columns:
        index = _column_index(entry.get("column"))
        samples = []
        for row in data:
            if index is None or index >= len(row):
                continue
            value = row[index]
            if value is None or (isinstance(value, str) and not value.strip()):
                continue
            samples.append(value)
            if len(samples) >= 3:
                break
        out.append({**entry, "samples": samples})
    return out


def _column_index(letter: str | None) -> int | None:
    if not letter:
        return None
    index = 0
    for char in str(letter).upper():
        if not char.isalpha():
            return None
        index = index * 26 + (ord(char) - 64)
    return index - 1


# ---------------------------------------------------------------------------
# Weight audit
# ---------------------------------------------------------------------------
def build_audit(shipment: Shipment, sheets: list[dict],
                packages: list[CargoPackage]) -> dict:
    """Reconcile the footer declarations against the recomputed detail.

    The audit is the same module the old path used, fed with the canonical
    numbers instead of the old reader's.  It still refuses to apportion a
    shipment total, and still keeps every difference.

    Two things are supplied that the old call site could not know:

    * the per-package gross sum, so a declared G.W. is compared against gross
      rather than against net (SampleShipper declares 5,450 and every one of its nine
      cartons states its own gross; comparing that to 4,792 net would report a
      658 kg "difference" that is really just net vs gross);
    * a column-mapped totals row, when the footer states its totals with no
      label at all.  That is not an inference: the row is read through the
      mapped columns, exactly as the details were, and the cell is named.
    """
    lines = [line for group in shipment.groups for line in group.lines]
    net_values = [line.line_net_weight_kg for line in lines
                  if line.line_net_weight_kg is not None]
    line_total = round(sum(net_values), 3) if net_values else None
    gross_values = [package.gross_weight_kg for package in packages]
    packages_gross = (round(sum(gross_values), 3)
                      if gross_values and all(value is not None for value in gross_values)
                      else None)
    # When a customer profile says the single weight column is a gross weight,
    # that column is no longer net evidence: the net sum is unknown, and the
    # same numbers become the per-carton gross the audit reconciles against.
    weight_basis = str(shipment.weight_basis or "").lower()
    declared_weight_is_gross = weight_basis == "gross"
    detail_net = None if declared_weight_is_gross else line_total
    detail_gross = line_total if declared_weight_is_gross else packages_gross
    if declared_weight_is_gross and detail_gross is None:
        detail_gross = packages_gross
    last_row = max((line.source_row for line in lines), default=shipment.header_row or 1)
    weight_column = _column_index(
        (shipment.mapping.get("line_net_weight") or {}).get("column"))
    # A customer-profile reading is a real gross for planning, but it is not a
    # written G.W. declaration, so it must not lift the payload verdict.  Every
    # other populating basis keeps the meaning it has always had.
    verified = sum(1 for package in packages
                   if package.gross_weight_kg is not None
                   and weight_semantics.normalise_basis(package.gross_weight_basis)
                   != weight_semantics.CUSTOMER_DECLARED_GROSS)
    audit = weight_audit_module.build_weight_audit(
        sheets,
        sheet_name=shipment.sheet_name,
        start_row=last_row,
        weight_column=weight_column,
        detail_line_total_kg=line_total,
        detail_net_kg=detail_net,
        detail_net_source=("sum_of_line_net"
                           if detail_net is not None else
                           ("customer_profile_relabelled_gross"
                            if declared_weight_is_gross else None)),
        detail_row_check={"mismatch_rows": []},
        detail_gross_kg=detail_gross,
        packages_with_verified_gross=verified,
        package_count=int(round(shipment.totals()["physical_package_count"])),
        declared_weight_is_gross=declared_weight_is_gross,
    )
    audit["weight_basis"] = {
        "basis": weight_basis or "net",
        "declared_weight_is_gross": declared_weight_is_gross,
        "receipt": shipment.weight_basis_receipt or None,
    }
    return _supplement_declared(audit, shipment, detail_net)


def _supplement_declared(audit: dict, shipment: Shipment,
                         detail_net: float | None) -> dict:
    """Add the totals row read through the mapped columns, when nothing was labelled.

    A footer that says "G.W.(KGS): 49,756.9" is found by its label.  A footer
    that writes ``20 | 4792 | 5450 | 9`` on a bare numeric row is found only by
    the columns it shares with the detail.  Both are declarations; the second
    one is added here, with its own method and cell, so the report can tell the
    reader which kind of evidence it is looking at.
    """
    declared = shipment.declared or {}
    column_net = declared.get("net_declared")
    if column_net is None:
        column_net = declared.get("line_net_weight")
    column_gross = declared.get("gross_declared")
    if column_gross is None:
        column_gross = declared.get("group_gross_weight")
    added = []
    if column_net is not None and audit["declared"].get("net_kg") is None:
        audit["declared"]["net_kg"] = float(column_net)
        audit["declared"]["net_cell"] = (
            declared.get("net_declared_cell") or declared.get("line_net_weight_cell"))
        added.append(("net", column_net, audit["declared"]["net_cell"]))
    if column_gross is not None and audit["declared"].get("gross_kg") is None:
        audit["declared"]["gross_kg"] = float(column_gross)
        audit["declared"]["gross_cell"] = (
            declared.get("gross_declared_cell") or declared.get("group_gross_weight_cell"))
        added.append(("gross", column_gross, audit["declared"]["gross_cell"]))
    if not added:
        return audit
    for weight_type, value, cell in added:
        audit["source_weight_totals"].append({
            "weight_type": weight_type,
            "value_kg": float(value),
            "source_sheet": shipment.sheet_name,
            "source_cell": cell,
            "source_row": declared.get("declared_row"),
            "source_column": (cell or "")[:1] or None,
            "source_label": "合计行（无文字标签，按列映射读取）",
            "scope": "shipment",
            "container_label": None,
            "identification_method": "mapped_column_total_row",
            "confidence": 0.85,
            "status": "DECLARED",
            "note": "表尾没有 N.W./G.W. 文字标签，合计值按与明细相同的列读取。",
        })
    # The "no declaration found" note is now false: one was found, on a row
    # without a label.  Drop it rather than leave a contradiction in the report.
    audit["warnings"] = [w for w in audit["warnings"]
                         if w.get("subtype") != "NO_DECLARED_TOTAL"]
    detail = audit["detail"]
    audit["differences"]["detail_vs_declared_net_kg"] = _difference(
        detail_net, audit["declared"]["net_kg"])
    reference = detail["gross_kg"] if detail.get("gross_kg") is not None else detail_net
    audit["differences"]["detail_vs_declared_gross_kg"] = _difference(
        reference, audit["declared"]["gross_kg"])
    disagree = any(
        value is not None and abs(value) > max(0.1, abs(reference or 1) * 1e-4)
        for value in (audit["differences"]["detail_vs_declared_net_kg"],
                      audit["differences"]["detail_vs_declared_gross_kg"])
    )
    audit["status"] = "RECONCILIATION_WARNING" if disagree else "RECONCILED"
    return audit


def _difference(detail: float | None, declared: float | None) -> float | None:
    if detail is None or declared is None:
        return None
    return round(detail - declared, 3)


# ---------------------------------------------------------------------------
# The preview both entries return
# ---------------------------------------------------------------------------
def adapt_preview(shipment: Shipment, buffer: bytes, filename: str) -> dict:
    """The full preview: every legacy key, plus the canonical three layers."""
    return preview_from_shipment(shipment, _load_sheets(buffer, filename),
                                 filename, hashlib.sha256(buffer).hexdigest())


def preview_from_shipment(shipment: Shipment, sheets: list[dict], filename: str,
                          sha256: str | None = None) -> dict:
    """Build the preview from a canonical shipment plus its raw grid.

    Split out of :func:`adapt_preview` so a preview can be rebuilt from an
    edited shipment without re-reading the workbook.  The confirmation
    workbench changes a value and asks for the totals again; routing that
    through the same function is what keeps "what the file said" and "what the
    operator corrected" from being computed by two different arithmetics.
    """
    packages = cargo_parser.to_cargo_packages(shipment)
    totals = shipment.totals()
    volume = shipment.volume_reconciliation()
    audit = build_audit(shipment, sheets, packages)
    items = _family_items(shipment)
    issues = legacy_issues(shipment, volume)
    issues.extend(weight_audit_module.audit_issues(audit))
    # V4 A4: surface workbook truncation instead of silently dropping data.
    # ``excel_engine`` records actual/read row+col counts on each sheet grid.
    # A truncated sheet is BLOCKING: solving on a partial cargo list would
    # quietly omit goods, which is worse than refusing the file.
    for sheet in sheets or []:
        if not isinstance(sheet, dict):
            continue
        cut_rows = int(sheet.get("truncated_rows") or 0)
        cut_cols = int(sheet.get("truncated_cols") or 0)
        if cut_rows <= 0 and cut_cols <= 0:
            continue
        parts = []
        if cut_rows > 0:
            parts.append(f"行 {sheet.get('actual_max_row')}→{sheet.get('read_max_row')}，"
                         f"丢弃 {cut_rows} 行")
        if cut_cols > 0:
            parts.append(f"列 {sheet.get('actual_max_col')}→{sheet.get('read_max_col')}，"
                         f"丢弃 {cut_cols} 列")
        issues.append({
            "level": "BLOCKING",
            "severity": "P0",
            "code": "WORKBOOK_TRUNCATED",
            "message": (f"工作表「{sheet.get('name')}」超出读取上限（{'；'.join(parts)}），"
                        "货物数据可能被截断，禁止据此求解；请拆分箱单后重新上传。"),
            "sheet": sheet.get("name"),
            "row": None,
            "field": "workbook_limits",
            "source": "excel_engine",
        })
    blocking = blocking_reasons(issues)
    summary = {
        # ---- legacy keys, same meanings as before ----------------------
        "item_count": len(items),
        "package_count": int(round(totals["physical_package_count"])),
        # The legacy label behind this key is 来源重量合计 -- "the total the
        # sheet stated".  For a sheet that itemises gross weight, that total is
        # the gross, not the net: showing 2,070 kg for a workbook that declares
        # 15,050 kg makes the load look 13 tonnes lighter than it is, which is
        # the same substitution the P0 weight rules forbid everywhere else.
        # When no gross was stated the net total is the stated total (Demo:
        # 47,636.9), and the declared footer gross is reported separately.
        "total_weight_kg": (totals["gross_weight_kg"]
                            if totals["gross_weight_kg"] is not None
                            else totals["net_weight_kg"]),
        "total_volume_cbm": totals["volume_m3"],
        "blocking_count": len(blocking),
        "warning_count": sum(1 for issue in issues if issue["level"] == "WARNING"),
        "confidence": round(sum(1.0 for _ in items) / len(items), 3) if items else 0.0,
        # ---- the three counts, never collapsed ------------------------
        "cargo_item_line_count": totals["cargo_item_line_count"],
        "package_group_count": totals["package_group_count"],
        "physical_package_count": int(round(totals["physical_package_count"])),
        # ---- canonical totals ----------------------------------------
        "item_quantity": totals["item_quantity"],
        "net_weight_kg": totals["net_weight_kg"],
        "gross_weight_kg": totals["gross_weight_kg"],
        "volume_m3": totals["volume_m3"],
        "source_row_volume_total_m3": volume["source_row_volume_total_m3"],
        "physical_package_volume_total_m3": volume["physical_package_volume_total_m3"],
        # The sheet's own 体积合计.  Kept apart from the two computed totals: it
        # is what the customer declared, not something we derived, and the
        # comparison against the physical volume is itself a finding.
        "shipment_declared_volume_total_m3": volume["shipment_declared_volume_total_m3"],
        "volume_reconciliation_difference_m3":
            volume["volume_reconciliation_difference_m3"],
        "volume_reconciliation_status": volume["volume_reconciliation_status"],
        "declared_vs_physical_status": volume["declared_vs_physical_status"],
        "volume_row_overcount_m3": volume["row_overcount_m3"],
        "volume_duplicate_group_count": len(volume["counted_twice_groups"]),
        "planning_mass_kg": round(sum(p.planning_mass_kg or 0 for p in packages), 3) or None,
        "planning_mass_basis": _dominant_basis(packages),
    }
    structure = json.dumps({
        "sheet": shipment.sheet_name, "header": shipment.header_row,
        "columns": [{"column": c.get("column"), "header": c.get("header")}
                    for c in shipment.columns],
    }, ensure_ascii=False, sort_keys=True)
    preview = {
        "ok": True,
        "parser_version": PARSER_VERSION,
        "parse_status": shipment.status,
        "file_name": filename,
        "file_sha256": sha256,
        "sheets": shipment.sheets,
        "selected_sheet": shipment.sheet_name,
        "combined_sheets": combined_sheet_names(shipment),
        "header_row": shipment.header_row,
        "mapping": mapping_view(shipment),
        "columns": columns_view(shipment, sheets),
        "items": items,
        "packages": [package.to_dict() for package in packages],
        "summary": summary,
        # What the single weight column on this sheet means.  ``net`` is the
        # historical reading; ``gross`` means a customer profile re-labelled it
        # and the UI must not print the word 净重 over those numbers.
        "weight_basis": shipment.weight_basis or "net",
        "weight_basis_receipt": shipment.weight_basis_receipt or None,
        "issues": issues,
        "warnings": [issue for issue in issues if issue["level"] != "BLOCKING"],
        "blocking_reasons": blocking,
        "weight_audit": audit,
        "volume_audit": volume,
        "source_evidence": source_evidence(shipment),
        "cargo_lines": shipment.cargo_lines(),
        "groups": [group.to_dict() for group in shipment.groups],
        "container": shipment.container,
        "declared": shipment.declared,
        "structure_hash": hashlib.sha256(structure.encode("utf-8")).hexdigest(),
        "export_allowed": not blocking,
    }
    # Imported here: the review module reads this preview, so importing it at
    # module level would close the loop.
    from . import parse_review, template_match
    # What this layout *is*, in the terms a saved template remembers.  Always
    # present, so "does this file match a saved layout" can be answered from
    # the preview alone, and so the answer is the same in both entries.
    preview["structure"] = template_match.structure_features(preview)
    preview["review"] = parse_review.build_review(preview)
    return preview


def rehydrate(preview: dict) -> Shipment:
    """Rebuild the canonical shipment a preview was made from.

    Needed because a correction is applied to the *parse*, not to the numbers
    on screen: the operator says "the net weight column is G, not F" or "this
    group holds 40 cartons", and everything downstream -- items, packages,
    volumes, weight audit, the three counts -- has to be recomputed by the code
    that computed it the first time.

    The preview carries every layer, including the raw grid, so nothing has to
    be read from the workbook again.  Fields that are presentation-only (the
    legacy ``items`` list, the summary, the audit) are ignored here: they are
    outputs, and rebuilding them from a shipment that was itself rebuilt from
    them would double-count.
    """
    groups = []
    for entry in preview.get("groups") or []:
        lines = [cargo_parser.CargoLine(
            source_row=int(line.get("source_row") or 0),
            group_key=line.get("group_key"),
            cargo_name=line.get("cargo_name"),
            cargo_code=line.get("cargo_code"),
            drawing_no=line.get("drawing_no"),
            material=line.get("material"),
            item_quantity=line.get("item_quantity"),
            item_unit=line.get("item_unit"),
            piece_net_weight_kg=line.get("piece_net_weight_kg"),
            line_net_weight_kg=line.get("line_net_weight_kg"),
            raw=dict(line.get("raw") or {}),
            inherited_fields=list(line.get("inherited_fields") or []),
        ) for line in entry.get("lines") or []]
        groups.append(PackageGroup(
            group_key=entry.get("group_key") or "",
            group_label=entry.get("group_label") or entry.get("group_key") or "",
            package_count=entry.get("package_count"),
            package_unit=entry.get("package_unit") or "CTNS",
            package_count_anchor_row=entry.get("package_count_anchor_row"),
            qty_per_package=entry.get("qty_per_package"),
            length_mm=entry.get("length_mm"),
            width_mm=entry.get("width_mm"),
            height_mm=entry.get("height_mm"),
            dimension_basis=entry.get("dimension_basis") or "missing",
            dimension_source_row=entry.get("dimension_source_row"),
            volume_per_package_m3=entry.get("volume_per_package_m3"),
            volume_basis=entry.get("volume_basis") or "missing",
            net_weight_total_kg=entry.get("net_weight_total_kg"),
            gross_weight_total_kg=entry.get("gross_weight_total_kg"),
            gross_weight_basis=entry.get("gross_weight_basis") or "missing",
            planning_mass_kg=entry.get("planning_mass_kg"),
            planning_mass_basis=entry.get("planning_mass_basis") or "missing",
            packing_note_raw=entry.get("packing_note_raw"),
            package_type=entry.get("package_type"),
            lines=lines,
            issues=list(entry.get("issues") or []),
            stackable=entry.get("stackable"),
            stackable_known=bool(entry.get("stackable_known")),
            fragile=bool(entry.get("fragile")),
            can_rotate_90=bool(entry.get("can_rotate_90", True)),
            max_top_load_kg=entry.get("max_top_load_kg"),
            max_stack_layers=entry.get("max_stack_layers"),
            constraint_source_row=entry.get("constraint_source_row"),
            color_group=entry.get("color_group"),
        ))
    return Shipment(
        file_name=preview.get("file_name") or "cargo.xlsx",
        sheet_name=preview.get("selected_sheet") or "",
        header_row=int(preview.get("header_row") or 1),
        mapping=dict(preview.get("mapping") or {}),
        columns=list(preview.get("columns") or []),
        groups=groups,
        # Canonical issues are carried through so a correction does not erase
        # the findings that prompted it.  The volume note and the audit issues
        # are excluded because they are re-derived by the rebuild itself.
        issues=[{"code": issue.get("code"), "severity": issue.get("severity"),
                 "message": issue.get("message"), "sheet": issue.get("sheet"),
                 "row": issue.get("row"), "field": issue.get("field")}
                for issue in (preview.get("issues") or [])
                if issue.get("source") == "cargo_parser"
                and issue.get("code") != "VOLUME_TWO_BASES"],
        declared=dict(preview.get("declared") or {}),
        container=dict(preview.get("container") or {}),
        sheets=list(preview.get("sheets") or []),
        status=str(preview.get("parse_status") or "READY"),
        extra_sheets=list(preview.get("combined_sheets") or [])[1:],
    )


def rebuild(preview: dict, shipment: Shipment) -> dict:
    """Regenerate a preview from an edited shipment, keeping its identity."""
    fresh = preview_from_shipment(shipment, list(preview.get("sheets") or []),
                                  preview.get("file_name") or "cargo.xlsx",
                                  preview.get("file_sha256"))
    for key in ("template_id", "applied_template", "structure_hash"):
        if key in preview and key not in fresh:
            fresh[key] = preview[key]
    return fresh


def _dominant_basis(packages: list[CargoPackage]) -> str | None:
    counts: dict[str, int] = {}
    for package in packages:
        basis = package.planning_mass_basis or "missing"
        counts[basis] = counts.get(basis, 0) + 1
    if not counts:
        return None
    if len(counts) == 1:
        return next(iter(counts))
    return "mixed"


def source_evidence(shipment: Shipment) -> list[dict]:
    """Every column-to-field decision, with the cells that produced it."""
    out = []
    for field, entry in shipment.mapping.items():
        out.append({
            "field": field,
            "column": entry.get("column"),
            "header": entry.get("header"),
            "unit_raw": entry.get("unit_raw"),
            "normalized_unit": entry.get("normalized_unit"),
            "mapping_method": entry.get("mapping_method"),
            "confidence": entry.get("confidence"),
            "source_cells": entry.get("source_cells") or [],
        })
    return out


# ---------------------------------------------------------------------------
# Legacy rows and packages
# ---------------------------------------------------------------------------
def adapt_packages(shipment: Shipment) -> list[CargoPackage]:
    return cargo_parser.to_cargo_packages(shipment)


def adapt_packages_with_weights(
    shipment: Shipment,
    *,
    template_config: dict | None = None,
    packages: list[CargoPackage] | None = None,
) -> tuple[list[CargoPackage], Any]:
    """Build packages and attach unified line-weight provenance.

    This is the opt-in entry point for the common weight extraction layer.  The
    classic :func:`adapt_packages` is left untouched, so existing imports and
    every solver keep their current numbers.  Callers that want CASE-level
    content/gross evidence (and, later, Gate 2's source-aware direction check)
    use this function: it returns ``(packages, CaseWeightBook)``.

    ``template_config`` is an existing template record that may carry a
    ``weight_template_map`` bound to this sheet/header/signature; passing it is
    optional -- without it the extractor stays weak-signal and only calls a
    weight what the data proves (e.g. ``TOTAL.W == N.W x qty`` -> CONTENT_NET).
    """
    from . import line_weight

    packages = list(packages) if packages is not None else cargo_parser.to_cargo_packages(shipment)
    book = line_weight.extract_case_weights(shipment, template_config)
    line_weight.attach_to_packages(packages, book, shipment)
    return packages, book


def adapt_rows(shipment: Shipment, preview: dict | None = None) -> list[dict]:
    """Legacy ``CargoRow`` dicts, one per goods line.

    ``/loading/parse-file`` returns ``rows`` and clients replay them into
    ``/loading/solve`` and a saved plan.  Building them from the canonical lines
    keeps every line visible with its own source row, so a saved plan can still
    say where each figure came from.
    """
    mapping = (preview or {}).get("mapping") or mapping_view(shipment)
    cells_meta = {}
    for field, entry in mapping.items():
        column = entry.get("column")
        if column:
            cells_meta[field] = {"column": column, "header": entry.get("header")}
    rows = []
    for group in shipment.groups:
        for line in group.lines:
            cells = {}
            for field, raw in (line.raw or {}).items():
                meta = cells_meta.get(field, {})
                cells[field] = {
                    "raw": None if raw is None else str(raw),
                    "column_letter": meta.get("column"),
                    "header": meta.get("header"),
                    "formula": None,
                    "cached_missing": False,
                }
            rows.append({
                "sheet": shipment.sheet_name,
                "row_index": (line.source_row or 1) - 1,
                "is_summary": False,
                "cells": cells,
            })
    return rows
