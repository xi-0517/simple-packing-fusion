"""Unified line-level weight facts and CASE-level weight aggregation.

This module is the common data capability shared by every cargo template.  It
answers one question without touching any solver: *what weight did the source
actually write on each detail line, and what is that weight allowed to be
called?*

Three layers, deliberately separate:

* :class:`LineWeightFact` -- one immutable fact per physical detail row.  Every
  original value and its source cell survive; aggregation never rewrites it.
* :class:`CaseContentWeight` -- the content (goods) weight of one CASE No.,
  summed from its line facts.  It is **not** a gross weight, even when the
  source headed the column ``TOTAL.W``.
* :class:`CaseGrossWeight` -- gross weight, managed independently.  Only a
  source-declared per-package G.W. may be ``VERIFIED_GW``; a group total that
  was divided by a package count is ``ESTIMATED_GW`` with its method recorded.

Hard rules enforced here (the user's accepted design):

1. No cabinet-level ``G.W. - N.W.`` difference is ever spread over packages.
2. Same CASE No., several lines -> **sum**, never ``max``.
3. N.W. is never renamed into G.W.; ``TOTAL.W`` defaults to
   ``CONTENT_UNLABELLED`` and becomes ``CONTENT_NET`` only by template
   declaration or a proven ``N.W x qty`` relationship.
4. Lines with different weight semantics are not added together into one
   authoritative figure.
5. Subtotal / duplicate summary rows and duplicate weight fields are detected
   and excluded before aggregation, so nothing is counted twice.
6. Everything carries a source cell and a calculation expression.

This module does not import or modify the solvers, ``n_layer``, ``two_layer``
or ``one_side``, and does not redefine the vocabulary in ``weight_semantics``;
it reuses that module's classes where they carry the same meaning.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field, replace
from typing import Any, Iterable

from . import weight_semantics as ws
from .manifest import _parse_number as _parse_number_with_unit

# --------------------------------------------------------------------------- semantics
# Content weight (what is inside the case).
CONTENT_NET = "CONTENT_NET"              # proven / declared N.W x qty total
CONTENT_UNLABELLED = "CONTENT_UNLABELLED"  # TOTAL.W, nature not yet confirmed
CONTENT_MIXED = "CONTENT_MIXED"          # lines of different semantics -> no sum
CONTENT_MISSING = "CONTENT_MISSING"

# Gross weight (independent layer).
VERIFIED_GW = "VERIFIED_GW"              # source declared a physical-package G.W.
ESTIMATED_GW = "ESTIMATED_GW"            # group total / count -- legacy estimate
GW_MISSING = "GW_MISSING"

# What a raw G.W. number measures.  Only PACKAGE_GROSS may back VERIFIED_GW.
GROSS_OBJECT_LINE = "LINE_GROSS"         # one product line inside a package
GROSS_OBJECT_GROUP = "GROUP_GROSS"       # CASE / NO group, not one physical box
GROSS_OBJECT_PACKAGE = "PACKAGE_GROSS"   # one physical CargoPackage

#: Explicit package-count evidence vs. the parser's one-package default.
PACKAGE_COUNT_EXPLICIT_CELL = "declared_cell"
PACKAGE_COUNT_SHARED_MERGE = "shared_merged_cell"
PACKAGE_COUNT_STRUCTURAL_SINGLE = "single_group_single_package_family"
PACKAGE_COUNT_UNSTATED = "unstated"

AGG_SUM = "sum_of_lines"
AGG_SINGLE = "single_line"
AGG_BLOCKED = "blocked_mixed_semantics"

#: A row whose cargo name / case label is only a total marker is not cargo.
_TOTAL_TEXT = __import__("re").compile(
    r"^\s*(?:total|sub[\s-]?total|grand[\s-]?total|合计|总计|小计|共计)\s*[:：]?\s*$",
    __import__("re").I,
)


# --------------------------------------------------------------------------- records
@dataclass(frozen=True)
class LineWeightFact:
    """One original detail line's weight facts.  Immutable: never re-summed."""

    line_id: str                       # stable: file#sheet#row
    source_file: str
    source_sheet: str
    source_row: int
    cargo_name: str | None
    case_no_raw: str | None            # CASE No. exactly as printed
    case_no_resolved: str | None       # CASE after template continuation rule
    case_key: str                      # attribution key (CASE or parser group_key fallback)
    case_no_fallback: bool             # True when case_key came from group_key, not a CASE No.
    nw_per_piece_kg: float | None
    nw_line_kg: float | None
    total_w_kg: float | None
    gw_raw_kg: float | None
    piece_weight_kg: float | None
    qty: float | None
    unit: str | None
    weight_semantics: str              # CONTENT_* / VERIFIED_GW / ESTIMATED_GW
    estimation_method: str | None
    source_cells: dict[str, str] = field(default_factory=dict)
    inherited_fields: list[str] = field(default_factory=list)
    is_subtotal: bool = False
    is_duplicate: bool = False
    unresolved_reason: str | None = None
    weight_basis_raw: str | None = None
    # --- Phase A/B-Correction: three separate identities -------------------
    #: Explicit alias of ``line_id``: one original Excel detail row.
    source_line_id: str | None = None
    #: CASE / parser-group identity of the *content* this line belongs to.
    content_group_id: str | None = None
    #: Set only after a verified parser-family -> CargoPackage mapping.
    physical_package_id: str | None = None
    #: LINE_GROSS / GROUP_GROSS / PACKAGE_GROSS / None.
    gross_object: str | None = None
    #: Raw weight value before conversion; ``*_kg`` fields hold kg only.
    weight_value_raw: float | None = None
    weight_unit_raw: str | None = None
    normalized_weight_unit: str = ws.WEIGHT_UNIT_UNKNOWN
    quantity_unit_raw: str | None = None
    normalized_quantity_unit: str = ws.WEIGHT_UNIT_UNKNOWN
    weight_conversion: dict | None = None
    package_count: float | None = None
    package_count_source: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class CaseContentWeight:
    """Content (goods) weight of one CASE No., traceable to its line facts."""

    case_no: str
    line_ids: list[str]
    content_weight_kg: float | None
    semantics: str
    aggregation_rule: str
    calc_expression: str | None
    source_cells: list[str]
    qty_total: float | None = None
    unmerged_line_ids: list[str] = field(default_factory=list)
    note: str | None = None
    #: Explicit content-group identity; kept apart from physical-package id.
    content_group_id: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class CaseGrossWeight:
    """Gross weight of one CASE No., separate from content weight."""

    case_no: str
    gross_weight_kg: float | None
    semantics: str                      # VERIFIED_GW / ESTIMATED_GW / GW_MISSING
    estimation_method: str | None = None
    source_cells: list[str] = field(default_factory=list)
    evidence: str | None = None
    note: str | None = None
    #: Line / group / physical package: only PACKAGE_GROSS may be VERIFIED.
    gross_object: str | None = None
    content_group_id: str | None = None
    physical_package_id: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class CaseWeightBook:
    """All three layers plus lines that could not be attributed to a CASE."""

    source_file: str
    source_sheet: str
    template_id: str | None
    line_facts: list[LineWeightFact] = field(default_factory=list)
    case_content: list[CaseContentWeight] = field(default_factory=list)
    case_gross: list[CaseGrossWeight] = field(default_factory=list)
    unassigned_line_ids: list[str] = field(default_factory=list)
    detected_issues: list[dict] = field(default_factory=list)
    #: Verified parser-family -> CargoPackage mapping, one entry per package.
    package_identity_index: list[dict] = field(default_factory=list)
    unmatched_package_ids: list[str] = field(default_factory=list)
    identity_issues: list[dict] = field(default_factory=list)

    def content_by_case(self) -> dict[str, CaseContentWeight]:
        return {entry.case_no: entry for entry in self.case_content}

    def gross_by_case(self) -> dict[str, CaseGrossWeight]:
        return {entry.case_no: entry for entry in self.case_gross}

    def gross_by_physical_package(self) -> dict[str, CaseGrossWeight]:
        return {entry.physical_package_id: entry for entry in self.case_gross
                if entry.physical_package_id}

    def to_dict(self) -> dict:
        return {
            "source_file": self.source_file,
            "source_sheet": self.source_sheet,
            "template_id": self.template_id,
            "line_facts": [f.to_dict() for f in self.line_facts],
            "case_content": [c.to_dict() for c in self.case_content],
            "case_gross": [g.to_dict() for g in self.case_gross],
            "unassigned_line_ids": list(self.unassigned_line_ids),
            "detected_issues": list(self.detected_issues),
            "package_identity_index": [dict(e) for e in self.package_identity_index],
            "unmatched_package_ids": list(self.unmatched_package_ids),
            "identity_issues": [dict(e) for e in self.identity_issues],
        }


# --------------------------------------------------------------------------- template map
def _map_fields(template_map: dict | None) -> dict[str, dict]:
    """Normalise the ``fields`` block of a weight template map."""
    if not template_map:
        return {}
    fields = template_map.get("fields") or {}
    out: dict[str, dict] = {}
    for logical, spec in fields.items():
        if isinstance(spec, str):
            out[logical] = {"canonical": spec}
        elif isinstance(spec, dict):
            out[logical] = dict(spec)
    return out


def resolve_template_map(template_config: dict | None, shipment: Any) -> dict | None:
    """Find the ``weight_template_map`` bound to this exact template.

    The map lives inside an existing template record (DB row or profile JSON),
    never in a new global configuration source.  Matching is by sheet, header
    row and/or structure signature -- never by customer name alone.  A missing
    or non-matching map is returned as ``None`` so extraction stays
    weak-signal and keeps ``CONTENT_UNLABELLED``.
    """
    if not template_config:
        return None
    candidate = template_config.get("weight_template_map")
    if not candidate:
        return None
    maps = candidate if isinstance(candidate, list) else [candidate]
    for entry in maps:
        if not isinstance(entry, dict):
            continue
        match = entry.get("match") or {}
        if match.get("sheet") and match["sheet"] != getattr(shipment, "sheet_name", None):
            continue
        if match.get("header_row") and int(match["header_row"]) != int(
                getattr(shipment, "header_row", 0) or 0):
            continue
        signature = match.get("signature")
        if signature:
            structure = (template_config.get("structure") or {})
            if signature != (structure.get("signature") or structure.get("structure_hash")):
                continue
        return entry
    return None


def _canon(logical: str, fields: dict[str, dict]) -> str | None:
    spec = fields.get(logical) or {}
    return spec.get("canonical") or {
        "case_no": "group_no", "cargo_name": "cargo_name",
        "nw": "piece_net_weight", "total_w": "line_net_weight",
        "gw": "group_gross_weight", "qty": "item_quantity",
        "piece_weight": "piece_net_weight",
    }.get(logical)


# --------------------------------------------------------------------------- extraction
def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        text = value.strip().replace(",", "")
        try:
            return float(text)
        except ValueError:
            return None
    return None


def _sheet_of(group_key: str, shipment: Any) -> str:
    """The sheet a parser group came from (extra sheets prefix their group key)."""
    if "!" in group_key:
        return group_key.split("!", 1)[0]
    return str(getattr(shipment, "sheet_name", "") or "")


def _cell_ref(shipment: Any, field: str | None, row: int,
              sheet: str | None = None) -> str | None:
    """Source cell of a field on the *line's own* sheet.

    Extra-sheet groups carry their sheet in ``group_key``.  The shipment-level
    mapping describes the primary sheet only, so quoting a primary-sheet column
    letter for another sheet would be a fabricated coordinate; in that case we
    record the sheet and row and mark the column unresolved.
    """
    target = sheet or str(getattr(shipment, "sheet_name", "") or "")
    primary = str(getattr(shipment, "sheet_name", "") or "")
    entry = (getattr(shipment, "mapping", None) or {}).get(field or "")
    if not entry:
        return None
    column = entry.get("column") if isinstance(entry, dict) else entry
    if not column:
        return None
    if target != primary:
        return f"{target}!R{row}"
    return f"{target}!{column}{row}"


def _header_unit(shipment: Any, canonical: str | None) -> str | None:
    entry = (getattr(shipment, "mapping", None) or {}).get(canonical or "") or {}
    if not isinstance(entry, dict):
        return None
    return entry.get("unit_raw") or entry.get("normalized_unit")


def _mass_fact(shipment: Any, canonical: str | None, raw: Any) -> tuple[float | None, float | None, str, dict]:
    """Return ``(raw_number, kg_value, canonical_unit, conversion_evidence)``.

    The raw number and its original unit survive even when conversion is
    impossible.  ``kg_value`` stays None for unknown units -- no silent kg.
    """
    number, value_unit = _parse_number_with_unit(raw)
    header_unit = _header_unit(shipment, canonical)
    kg, unit, method = ws.normalise_mass(number, value_unit, header_unit)
    evidence = {
        "raw_value": number,
        "value_unit_raw": value_unit,
        "header_unit_raw": header_unit,
        "normalized_unit": unit,
        "converted_kg": kg,
        "method": method,
    }
    return number, kg, unit, evidence


def _quantity_units(raw: Any, line: Any, shipment: Any) -> tuple[str | None, str]:
    """Quantity unit comes from the quantity cell/item unit, never from weight."""
    _number_value, value_unit = _parse_number_with_unit(raw)
    raw_unit = value_unit or getattr(line, "item_unit", None)
    mapping_unit = _header_unit(shipment, "item_quantity")
    if raw_unit:
        text = str(raw_unit).strip().lower()
        if text in ("pcs", "pc", "piece", "pieces", "个", "只", "支", "台", "套", "件数"):
            return str(raw_unit), "PCS"
        if text in ("pkg", "pkgs", "ctn", "ctns", "carton", "cartons", "箱", "包"):
            return str(raw_unit), "PKG"
        return str(raw_unit), ws.WEIGHT_UNIT_UNKNOWN
    if mapping_unit in ("pcs", "PCS"):
        return "pcs", "PCS"
    if mapping_unit in ("pkg", "PKG"):
        return "pkg", "PKG"
    return None, ws.WEIGHT_UNIT_UNKNOWN


def _family_index(shipment: Any) -> dict[str, dict]:
    """One record per parser group, pointing at its physical-package family."""
    out: dict[str, dict] = {}
    for family in shipment.families():
        groups = family["groups"]
        count = max(int(round(family["count"] or 1)), 1)
        info = {
            "key": family["key"],
            "count": count,
            "group_keys": [g.group_key for g in groups],
            "rows": [(g.group_key, line.source_row) for g in groups for line in g.lines],
            "single_to_one": len(groups) == 1 and count == 1,
        }
        for group in groups:
            out[group.group_key] = info
    return out


def _semantics_for_line(total_w: float | None, nw_piece: float | None,
                        qty: float | None, gw: float | None,
                        basis: str | None, fields: dict[str, dict],
                        group: Any, package_count: float | None = None,
                        *, package_count_source: str | None = None,
                        family: dict | None = None,
                        weight_unit_known: bool = True) -> tuple[str, str | None, str | None]:
    """Return ``(semantics, estimation_method, gross_object)``.

    A G.W. becomes ``VERIFIED_GW`` only when the number measures one physical
    CargoPackage.  That means either an explicit per-package declaration, or a
    parser family that is provably one group in one carton.  A line inside a
    multi-line carton stays ``LINE_GROSS``; a group shared by several cartons
    stays ``GROUP_GROSS``.  Both remain ``ESTIMATED_GW`` and never enter a
    physical package's VERIFIED gross field.
    """
    gw_spec = fields.get("gw") or {}
    gw_declared = gw_spec.get("semantics") in (VERIFIED_GW, "gross")
    family_single_group = not (family and len(family.get("group_keys") or []) > 1)
    explicit_one = (package_count_source in (
        PACKAGE_COUNT_EXPLICIT_CELL, PACKAGE_COUNT_SHARED_MERGE)
        and package_count is not None and abs(float(package_count) - 1.0) < 1e-9
        and family_single_group)
    structural_one = bool(family and family.get("single_to_one"))
    one_package = explicit_one or structural_one
    group_total_basis = basis in (
        "group_total_declared", "group_gross_not_per_package", "gross_group_total",
        "gross_group_total_single_package", "line_total", "total_divided")

    per_package_basis = gw_declared or basis in (
        "per_package", "package_gross", "gross", "unit", "unit_weight",
        "per_package_declared")

    if gw is not None:
        if not weight_unit_known:
            return ESTIMATED_GW, "weight_unit_unknown_no_kg", GROSS_OBJECT_GROUP
        if per_package_basis:
            if one_package or (package_count_source == PACKAGE_COUNT_EXPLICIT_CELL
                               and package_count):
                return VERIFIED_GW, None, GROSS_OBJECT_PACKAGE
            return ESTIMATED_GW, "per_package_basis_without_count", GROSS_OBJECT_GROUP
        if group_total_basis and one_package:
            return VERIFIED_GW, None, GROSS_OBJECT_PACKAGE
        object_kind = (GROSS_OBJECT_LINE if family and len(family.get("group_keys") or []) > 1
                       else GROSS_OBJECT_GROUP)
        return ESTIMATED_GW, "group_gross_divided_by_package_count_legacy", object_kind

    # Content weight: TOTAL.W is never gross by default.
    if total_w is not None:
        total_spec = fields.get("total_w") or {}
        relation = total_spec.get("semantics")
        proven = (nw_piece is not None and qty
                  and abs(nw_piece * qty - total_w) <= max(0.05, abs(total_w) * 1e-4))
        if relation == CONTENT_NET or relation == "content_net":
            return CONTENT_NET, None, None
        if relation == CONTENT_UNLABELLED or relation == "content_unlabelled":
            return CONTENT_UNLABELLED, None, None
        if proven:
            return CONTENT_NET, None, None
        return CONTENT_UNLABELLED, None, None

    if nw_piece is not None or qty is not None:
        return CONTENT_UNLABELLED, None, None
    return CONTENT_MISSING, None, None


def extract_line_facts(shipment: Any, template_map: dict | None = None) -> list[LineWeightFact]:
    """Build one immutable :class:`LineWeightFact` per physical detail line."""
    fields = _map_fields(template_map)
    # Unknown templates must NOT guess: a blank CASE No. stays unattributed
    # unless the template explicitly declares how continuation rows inherit.
    continuation = (template_map or {}).get("case_continuation") or "unassigned"
    families = _family_index(shipment)
    has_count_column = "package_count" in (getattr(shipment, "mapping", None) or {})
    facts: list[LineWeightFact] = []
    seen_content: dict[tuple, str] = {}

    def value(raw: dict, logical: str) -> Any:
        canonical = _canon(logical, fields)
        return raw.get(canonical) if canonical else None

    previous_case: str | None = None
    # Two lines on the same physical row (different sheets, or repeated goods)
    # get distinct fact ids instead of being mistaken for duplicates.
    row_seen: dict[tuple[str, int], int] = {}
    for group in getattr(shipment, "groups", []) or []:
        group_key = str(getattr(group, "group_key", "") or "")
        sheet = _sheet_of(group_key, shipment)
        family = families.get(group_key)
        package_count = getattr(group, "package_count", None)
        if family and family.get("single_to_one"):
            count_source = PACKAGE_COUNT_STRUCTURAL_SINGLE
        elif getattr(group, "package_count_anchor_row", None) is not None:
            count_source = PACKAGE_COUNT_SHARED_MERGE
        elif has_count_column and package_count is not None:
            count_source = PACKAGE_COUNT_EXPLICIT_CELL
        else:
            count_source = PACKAGE_COUNT_UNSTATED
        for line in group.lines:
            raw = dict(line.raw or {})
            row = int(line.source_row or 0)
            occurrence = row_seen.get((sheet, row), 0) + 1
            row_seen[(sheet, row)] = occurrence
            line_id = (f"{getattr(shipment, 'file_name', '')}#{sheet}#"
                       f"{row}#{occurrence}")
            case_raw = value(raw, "case_no")
            case_text = str(case_raw).strip() if case_raw is not None else None

            def _is_total_label(text: str | None) -> bool:
                if not text:
                    return False
                cleaned = str(text).strip()
                if _TOTAL_TEXT.match(cleaned):
                    return True
                return bool(re.match(
                    r"^\s*(?:total|sub[\s-]?total|grand[\s-]?total|合计|总计|小计|共计)\b",
                    cleaned, re.I))

            is_total = _is_total_label(case_text) or _is_total_label(line.cargo_name)
            if case_text:
                case_resolved = case_text
                previous_case = case_text
            elif continuation == "inherit" and previous_case:
                case_resolved = previous_case
            else:
                case_resolved = None

            # --- weights: keep raw values and units, convert only known units --
            nw_raw, nw_kg, nw_unit, nw_conv = _mass_fact(
                shipment, _canon("nw", fields), value(raw, "nw"))
            total_raw, total_kg, total_unit, total_conv = _mass_fact(
                shipment, _canon("total_w", fields), value(raw, "total_w"))
            gw_raw, gw_kg, gw_unit, gw_conv = _mass_fact(
                shipment, _canon("gw", fields), value(raw, "gw"))
            pw_raw, pw_kg, _pw_unit, _pw_conv = _mass_fact(
                shipment, _canon("piece_weight", fields), value(raw, "piece_weight"))
            qty_raw = value(raw, "qty")
            qty = _number(qty_raw)
            quantity_unit_raw, quantity_unit_norm = _quantity_units(qty_raw, line, shipment)
            weight_value_raw = gw_raw if gw_raw is not None else (
                total_raw if total_raw is not None else nw_raw)
            primary_conv = gw_conv if gw_raw is not None else (
                total_conv if total_raw is not None else nw_conv)
            unit_known = all(
                conv["converted_kg"] is not None for conv in (nw_conv, total_conv, gw_conv)
                if conv["raw_value"] is not None)

            # A repeated goods row across merged sheets is one fact shown
            # twice.  Keep both for audit, mark the repeat, never sum it twice.
            content_sig = (sheet, row, line.cargo_name, nw_raw, qty, total_raw, gw_raw)
            duplicate = content_sig in seen_content
            if not duplicate:
                seen_content[content_sig] = line_id

            basis = getattr(group, "planning_mass_basis", None) or getattr(
                group, "gross_weight_basis", None)
            semantics, method, gross_object = _semantics_for_line(
                total_kg, nw_kg, qty, gw_kg, basis, fields, group,
                package_count=package_count, package_count_source=count_source,
                family=family, weight_unit_known=unit_known)

            source_cells = {}
            for logical in ("case_no", "cargo_name", "nw", "total_w", "gw", "qty", "piece_weight"):
                cell = _cell_ref(shipment, _canon(logical, fields), row, sheet)
                if cell:
                    source_cells[logical] = cell
            if sheet != str(getattr(shipment, "sheet_name", "") or ""):
                source_cells["_column_mapping"] = f"{sheet}!R{row}:column_unverified"

            nw_line = total_kg if total_kg is not None else (
                round(nw_kg * qty, 6) if nw_kg is not None and qty else None)

            unresolved_parts = []
            if case_resolved is None and not is_total:
                unresolved_parts.append("CASE_NO_BLANK_UNRESOLVED")
            if not unit_known:
                unresolved_parts.append("UNKNOWN_WEIGHT_UNIT")
            if sheet != str(getattr(shipment, "sheet_name", "") or ""):
                unresolved_parts.append("CROSS_SHEET_CELL_UNRESOLVED")

            fallback_key = str(getattr(group, "group_key", "") or "").strip()
            case_key = case_resolved or (fallback_key if fallback_key else line_id)
            used_fallback = case_resolved is None and bool(fallback_key)

            facts.append(LineWeightFact(
                line_id=line_id,
                source_file=str(getattr(shipment, "file_name", "") or ""),
                source_sheet=sheet,
                source_row=row,
                cargo_name=line.cargo_name,
                case_no_raw=case_text,
                case_no_resolved=case_resolved,
                case_key=case_key,
                case_no_fallback=used_fallback,
                nw_per_piece_kg=nw_kg,
                nw_line_kg=nw_line,
                total_w_kg=total_kg,
                gw_raw_kg=gw_kg,
                piece_weight_kg=pw_kg,
                qty=qty,
                unit=(getattr(line, "item_unit", None)
                      or _header_unit(shipment, "item_quantity")),
                weight_semantics=semantics,
                estimation_method=method,
                source_cells=source_cells,
                inherited_fields=list(getattr(line, "inherited_fields", None) or []),
                is_subtotal=is_total,
                is_duplicate=duplicate,
                unresolved_reason=";".join(unresolved_parts) if unresolved_parts else None,
                weight_basis_raw=str(basis) if basis else None,
                source_line_id=line_id,
                content_group_id=case_key,
                gross_object=gross_object,
                weight_value_raw=weight_value_raw,
                weight_unit_raw=(gw_conv or total_conv or nw_conv).get("value_unit_raw"),
                normalized_weight_unit=primary_conv.get("normalized_unit", ws.WEIGHT_UNIT_UNKNOWN),
                quantity_unit_raw=quantity_unit_raw,
                normalized_quantity_unit=quantity_unit_norm,
                weight_conversion=dict(primary_conv),
                package_count=package_count,
                package_count_source=count_source,
            ))
    return facts


# --------------------------------------------------------------------------- aggregation
def aggregate_case_content(facts: Iterable[LineWeightFact],
                           template_map: dict | None = None) -> tuple[list[CaseContentWeight], list[str]]:
    """Sum content weight per CASE No.  Returns (cases, unassigned_line_ids)."""
    grouped: dict[str, list[LineWeightFact]] = {}
    unassigned: list[str] = []
    for fact in facts:
        if fact.is_subtotal or fact.is_duplicate:
            continue
        if not fact.case_no_resolved:
            unassigned.append(fact.line_id)
            continue
        # content_group_id is the parser group key (sheet-qualified where
        # needed), not a physical package id and not a fuzzy label match.
        grouped.setdefault(fact.content_group_id or fact.case_key, []).append(fact)

    results: list[CaseContentWeight] = []
    for case_no, lines in grouped.items():
        usable = [ln for ln in lines if ln.weight_semantics in (
            CONTENT_NET, CONTENT_UNLABELLED)]
        mixed = len({ln.weight_semantics for ln in lines if ln.weight_semantics not in (
            CONTENT_NET, CONTENT_UNLABELLED)}) > 0
        if not usable or mixed:
            results.append(CaseContentWeight(
                case_no=case_no,
                line_ids=[ln.line_id for ln in lines],
                content_weight_kg=None,
                semantics=CONTENT_MIXED if mixed else CONTENT_MISSING,
                aggregation_rule=AGG_BLOCKED,
                calc_expression=None,
                source_cells=[c for ln in lines for c in ln.source_cells.values()],
                note="重量语义混装或缺失，未按单一口径求和；需人工确认。",
                content_group_id=case_no,
            ))
            continue

        values: list[float] = []
        expressions: list[str] = []
        for ln in usable:
            amount = ln.total_w_kg if ln.total_w_kg is not None else ln.nw_line_kg
            if amount is None:
                continue
            values.append(amount)
            cell = ln.source_cells.get("total_w") or ln.source_cells.get("nw") or ln.line_id
            expressions.append(f"{cell}={amount:g}")
        total = round(sum(values), 6) if values else None
        semantics = CONTENT_NET if all(
            ln.weight_semantics == CONTENT_NET for ln in usable) else CONTENT_UNLABELLED
        results.append(CaseContentWeight(
            case_no=case_no,
            line_ids=[ln.line_id for ln in lines],
            content_weight_kg=total,
            semantics=semantics,
            aggregation_rule=AGG_SUM if len(lines) > 1 else AGG_SINGLE,
            calc_expression=" + ".join(expressions) + f" = {total:g}" if total is not None else None,
            source_cells=[c for ln in lines for c in ln.source_cells.values()],
            qty_total=(round(sum(ln.qty or 0 for ln in lines), 6)
                       if any(ln.qty is not None for ln in lines) else None),
            note=("多行求和（不取最大值）" if len(lines) > 1 else None),
            content_group_id=case_no,
        ))
    return results, unassigned


def build_case_gross(facts: Iterable[LineWeightFact]) -> list[CaseGrossWeight]:
    """Gross layer: source-declared per-package G.W. only is VERIFIED_GW."""
    grouped: dict[str, list[LineWeightFact]] = {}
    for fact in facts:
        if fact.is_subtotal or fact.is_duplicate:
            continue
        if fact.weight_semantics not in (VERIFIED_GW, ESTIMATED_GW):
            continue
        # A genuine per-package G.W. is usable even when the template has no
        # CASE No.; the parser group_key keeps it individually traceable.  It
        # is never merged into another box.
        grouped.setdefault(fact.content_group_id or fact.case_key, []).append(fact)

    results: list[CaseGrossWeight] = []
    for case_no, lines in grouped.items():
        # Only PACKAGE_GROSS may be VERIFIED; a stray LINE_GROSS tag never
        # promotes a product-line number to a physical-carton measurement.
        verified = [ln for ln in lines if ln.weight_semantics == VERIFIED_GW
                    and ln.gross_object == GROSS_OBJECT_PACKAGE]
        estimated = [ln for ln in lines
                     if not (ln.weight_semantics == VERIFIED_GW
                             and ln.gross_object == GROSS_OBJECT_PACKAGE)]
        if verified:
            # All lines of one CASE should agree; a disagreement is recorded, never averaged.
            values = sorted({round(ln.gw_raw_kg, 6) for ln in verified if ln.gw_raw_kg is not None})
            results.append(CaseGrossWeight(
                case_no=case_no,
                gross_weight_kg=values[0] if len(values) == 1 else None,
                semantics=VERIFIED_GW if len(values) == 1 else GW_MISSING,
                source_cells=[c for ln in verified for c in ln.source_cells.values()],
                evidence="物理包装 PACKAGE_GROSS 原始 G.W. 单元格"
                         if len(values) == 1 else "同一 CASE 逐包 G.W. 不一致，未采用",
                note=("来源为解析器 group_key（模板无 CASE No.），逐行独立保留。"
                      if any(ln.case_no_fallback for ln in verified) else
                      (None if len(values) == 1 else "需人工确认哪一行为准；不做平均。")),
                gross_object=GROSS_OBJECT_PACKAGE,
                content_group_id=case_no,
            ))
        else:
            results.append(CaseGrossWeight(
                case_no=case_no,
                gross_weight_kg=None,
                semantics=ESTIMATED_GW,
                estimation_method=estimated[0].estimation_method,
                source_cells=[c for ln in estimated for c in ln.source_cells.values()],
                evidence="历史组/行毛重（估算，非单箱实测）",
                note="估算毛重不得认定为 VERIFIED_GW；新流程默认不作正式毛重使用。",
                gross_object=(estimated[0].gross_object
                              if estimated else GROSS_OBJECT_GROUP),
                content_group_id=case_no,
            ))
    return results


def extract_case_weights(shipment: Any, template_config: dict | None = None) -> CaseWeightBook:
    """Run all three layers over one parsed shipment."""
    template_map = resolve_template_map(template_config, shipment)
    facts = extract_line_facts(shipment, template_map)
    content, unassigned = aggregate_case_content(facts, template_map)
    gross = build_case_gross(facts)
    issues: list[dict] = []
    for fact in facts:
        if fact.is_subtotal:
            issues.append({"code": "SUBTOTAL_ROW_EXCLUDED", "line_id": fact.line_id,
                           "message": "小计/汇总行已识别并从归集中排除，防止重复统计。"})
        if fact.is_duplicate:
            issues.append({"code": "DUPLICATE_ROW_EXCLUDED", "line_id": fact.line_id,
                           "message": "同一源行重复出现，已排除，防止重复统计。"})
        if fact.unresolved_reason:
            codes = fact.unresolved_reason.split(";")
            for code in codes:
                messages = {
                    "CASE_NO_BLANK_UNRESOLVED": "CASE No. 空白且模板未声明归属规则，单独保留。",
                    "UNKNOWN_WEIGHT_UNIT": "重量单位无法识别，原始值保留但不生成 *_kg 数值。",
                    "CROSS_SHEET_CELL_UNRESOLVED": "跨表明细的列坐标来自主表映射，未验证；仅记录 sheet!行。",
                }
                issues.append({"code": code, "line_id": fact.line_id,
                               "message": messages.get(code, code)})
    return CaseWeightBook(
        source_file=str(getattr(shipment, "file_name", "") or ""),
        source_sheet=str(getattr(shipment, "sheet_name", "") or ""),
        template_id=(template_map or {}).get("template_id"),
        line_facts=facts,
        case_content=content,
        case_gross=gross,
        unassigned_line_ids=unassigned,
        detected_issues=issues,
    )


# --------------------------------------------------------------------------- manifest bridge
def build_package_identity_index(shipment: Any, packages: list[Any]) -> dict:
    """Map parser families to the concrete CargoPackages they produced.

    ``Shipment.families()`` and ``to_cargo_packages()`` walk the same families
    in the same order, expanding each into exactly ``count`` packages labelled
    ``"+".join(group_keys)``.  The mapping is accepted only when the sequence
    and the labels agree; two equal strings or a product row number are never
    taken as evidence of one physical carton.
    """
    families = shipment.families()
    expected = sum(max(int(round(f["count"] or 1)), 1) for f in families)
    entries: list[dict] = []
    issues: list[dict] = []
    if len(packages) != expected:
        issues.append({
            "code": "PACKAGE_SEQUENCE_COUNT_MISMATCH",
            "message": f"解析器族展开 {expected} 件，Manifest 实际 {len(packages)} 件；拒绝建立物理包装映射。",
            "expected": expected, "actual": len(packages),
        })
        return {"entries": entries, "issues": issues}

    cursor = 0
    for family in families:
        groups = family["groups"]
        count = max(int(round(family["count"] or 1)), 1)
        label = "+".join(g.group_key for g in groups)
        chunk = list(packages[cursor:cursor + count])
        if len(chunk) != count or any(getattr(p, "case_id", None) != label for p in chunk):
            issues.append({
                "code": "PACKAGE_SEQUENCE_LABEL_MISMATCH",
                "message": f"族 {label} 预期 {count} 件，实际标签不匹配；该族保持未匹配。",
                "family": label,
            })
            cursor += count
            continue
        rows = []
        for group in groups:
            sheet = _sheet_of(group.group_key, shipment)
            rows.extend((sheet, line.source_row) for line in group.lines)
        for piece, package in enumerate(chunk, start=1):
            pid = (f"{getattr(shipment, 'file_name', '')}#"
                   f"{getattr(shipment, 'sheet_name', '')}#{family['key']}#{piece}")
            entry = {
                "physical_package_id": pid,
                "package_index": cursor + piece - 1,
                "case_id": label,
                "cargo_id": getattr(package, "cargo_id", None),
                "content_group_ids": [g.group_key for g in groups],
                "source_rows": [{"sheet": sheet, "row": row} for sheet, row in rows],
                "verified": True,
                "basis": "parser_family_and_manifest_sequence",
            }
            entries.append(entry)
        cursor += count
    return {"entries": entries, "issues": issues}


def _combined_content(entries: list[CaseContentWeight]) -> CaseContentWeight | None:
    """Combine the content groups that share one physical carton."""
    usable = [e for e in entries if e is not None]
    if not usable:
        return None
    if len(usable) == 1:
        return usable[0]
    semantics = {e.semantics for e in usable}
    values = [e.content_weight_kg for e in usable]
    if len(semantics) == 1 and all(v is not None for v in values):
        total = round(sum(values), 6)  # type: ignore[arg-type]
        return CaseContentWeight(
            case_no="+".join(e.case_no for e in usable),
            content_group_id="+".join(e.content_group_id or e.case_no for e in usable),
            line_ids=[line for e in usable for line in e.line_ids],
            content_weight_kg=total,
            semantics=usable[0].semantics,
            aggregation_rule=AGG_SUM,
            calc_expression=" + ".join(f"({e.calc_expression})" for e in usable)
                            + f" = {total:g}",
            source_cells=[c for e in usable for c in e.source_cells],
            note="同一物理箱多条内容归集求和（不取最大值）",
        )
    return CaseContentWeight(
        case_no="+".join(e.case_no for e in usable),
        content_group_id="+".join(e.content_group_id or e.case_no for e in usable),
        line_ids=[line for e in usable for line in e.line_ids],
        content_weight_kg=None,
        semantics=CONTENT_MIXED,
        aggregation_rule=AGG_BLOCKED,
        calc_expression=None,
        source_cells=[c for e in usable for c in e.source_cells],
        note="同一物理箱内容语义不同，未合并为单一权威值。",
    )


def attach_to_packages(packages: list[Any], book: CaseWeightBook,
                       shipment: Any | None = None) -> list[Any]:
    """Attach provenance through a verified physical-package identity.

    No legacy numeric field is changed.  Physical-package gross is attached
    only when the G.W. object is ``PACKAGE_GROSS`` and the parser-family to
    CargoPackage mapping passed every structural check; group/line gross and
    estimates stay in the book and are never spread over cartons.
    """
    contents = book.content_by_case()
    grosses = book.gross_by_case()
    fact_rows: dict[tuple[str, int], list[str]] = {}
    for fact in book.line_facts:
        fact_rows.setdefault((fact.source_sheet, fact.source_row), []).append(fact.line_id)

    if shipment is None:
        # No structural evidence: keep the legacy provenance-only behaviour,
        # but never attach a physical-package gross.
        book.unmatched_package_ids = [str(getattr(p, "case_id", "")) for p in packages]
        book.identity_issues = [{
            "code": "PHYSICAL_IDENTITY_NOT_SUPPLIED",
            "message": "未提供 Shipment，无法验证物理包装身份；重量仅留在 CaseWeightBook。",
        }]
        for package in packages:
            case_no = getattr(package, "case_id", None)
            entry = contents.get(case_no)
            if entry is not None:
                package.case_content_weight_kg = entry.content_weight_kg
                package.case_content_semantics = entry.semantics
                package.case_content_calc = entry.calc_expression
            package.line_weight_fact_refs = [
                f.line_id for f in book.line_facts
                if f.content_group_id == case_no]
        return packages

    identity = build_package_identity_index(shipment, packages)
    book.package_identity_index = identity["entries"]
    book.identity_issues = identity["issues"]
    by_package: dict[int, dict] = {}
    for entry in identity["entries"]:
        entry.setdefault("line_ids", [])
        for row in entry["source_rows"]:
            for line_id in fact_rows.get((row["sheet"], row["row"]), []):
                if line_id not in entry["line_ids"]:
                    entry["line_ids"].append(line_id)
        by_package[entry["package_index"]] = entry

    # Stamp line facts with the physical package they actually landed in.
    physical_by_line: dict[str, str] = {}
    for entry in identity["entries"]:
        for line_id in entry.get("line_ids", []):
            physical_by_line[line_id] = entry["physical_package_id"]
    book.line_facts = [
        replace(f, physical_package_id=physical_by_line.get(f.line_id))
        for f in book.line_facts
    ]

    groups_by_physical: dict[str, list[str]] = {}
    for entry in identity["entries"]:
        groups_by_physical[entry["physical_package_id"]] = entry["content_group_ids"]
    for gross in book.case_gross:
        if gross.semantics != VERIFIED_GW or gross.gross_object != GROSS_OBJECT_PACKAGE:
            continue
        owners = [pid for pid, groups in groups_by_physical.items()
                  if gross.content_group_id in groups]
        if len(owners) == 1:
            gross.physical_package_id = owners[0]

    unmatched: list[str] = []
    for package_index, package in enumerate(packages):
        entry = by_package.get(package_index)
        if not entry or not entry.get("verified"):
            unmatched.append(str(getattr(package, "cargo_id", None)
                                 or getattr(package, "case_id", "")))
            continue
        pid = entry["physical_package_id"]
        package.physical_package_id = pid
        combined = _combined_content([contents.get(g) for g in entry["content_group_ids"]])
        if combined is not None:
            package.case_content_weight_kg = combined.content_weight_kg
            package.case_content_semantics = combined.semantics
            package.case_content_calc = combined.calc_expression
        eligible = [g for g in book.case_gross
                    if g.semantics == VERIFIED_GW
                    and g.gross_object == GROSS_OBJECT_PACKAGE
                    and g.physical_package_id == pid]
        if len(eligible) == 1:
            package.case_gross_semantics = eligible[0].semantics
            package.case_gross_estimation_method = eligible[0].estimation_method
            package.case_gross_evidence = eligible[0].evidence
        package.line_weight_fact_refs = list(entry.get("line_ids", []))
    book.unmatched_package_ids = unmatched
    return packages
