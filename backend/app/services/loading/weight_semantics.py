"""What a weight number actually is, in one place.

The parser stores a weight and a *source basis* (``per_package``,
``line_total``, ``package_total``, ``net_only`` …).  Before this module, every
consumer decided for itself what that meant, and the usual shortcut was "the
field is not null, therefore it is gross weight".  That shortcut is wrong for a
packing list whose only weight column is headed ``TOTAL.W``.

The classes below are the vocabulary the rest of the system uses.  Two rules:

* A value is only *gross* when the source said gross (or gave a line gross total
  that was divided by the package count).  An unlabelled package total is
  ``package_total_unlabelled`` — it may be net, it may be gross, and until
  something proves it, it may not be used for a formal payload verdict.
* Nothing here changes a magnitude.  Classification is about the label, so a
  number that was being used for planning keeps being used for planning; it just
  stops claiming to be something it is not.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

#: Mass-unit factors to kg.  Shared with ``manifest._convert_mass`` so the
#: unified line-weight layer and the solver manifest cannot disagree about what
#: a ton or a pound means.  Unlike the legacy helper, the strict normaliser
#: below refuses unknown units instead of silently treating them as kg.
MASS_FACTORS_TO_KG: dict[str, float] = {
    "kg": 1.0, "kgs": 1.0, "千克": 1.0, "公斤": 1.0,
    "g": 0.001, "gram": 0.001, "grams": 0.001, "克": 0.001,
    "t": 1000.0, "ton": 1000.0, "tons": 1000.0, "tonne": 1000.0,
    "tonnes": 1000.0, "吨": 1000.0,
    "lb": 0.45359237, "lbs": 0.45359237, "pound": 0.45359237,
    "pounds": 0.45359237, "磅": 0.45359237,
}

_MASS_UNIT_CANONICAL: dict[str, str] = {}
for _canonical, _aliases in {
    "kg": ("kg", "kgs", "千克", "公斤"),
    "g": ("g", "gram", "grams", "克"),
    "t": ("t", "ton", "tons", "tonne", "tonnes", "吨"),
    "lb": ("lb", "lbs", "pound", "pounds", "磅"),
}.items():
    for _alias in _aliases:
        _MASS_UNIT_CANONICAL[_alias] = _canonical

#: Canonical unit names used by the weight provenance layer.
WEIGHT_UNIT_KG = "kg"
WEIGHT_UNIT_G = "g"
WEIGHT_UNIT_T = "t"
WEIGHT_UNIT_LB = "lb"
WEIGHT_UNIT_UNKNOWN = "UNKNOWN_UNIT"

#: Per-package gross weight declared by the source.
GROSS = "gross"
#: Gross total for the line, divided by the package count.
LINE_TOTAL_GROSS = "line_total_gross"
#: Per-package net weight declared by the source.
NET = "net"
#: Net total for the line, divided by the package count.
LINE_TOTAL_NET = "line_total_net"
#: One package's total weight with no declaration of net or gross.
UNLABELLED = "package_total_unlabelled"
#: A derived or assumed value; never a measurement.
ESTIMATED = "estimated"
#: No usable weight.
MISSING = "missing"

#: The customer states, in their own profile, that the single weight column on
#: their packing list is a gross weight.  It is a real reading of their document,
#: but it is not a written G.W. declaration on that sheet, so it may not back a
#: formal payload verdict on its own.
CUSTOMER_DECLARED_GROSS = "customer_rule_gross"

#: The only classes that may back a formal gross-payload conclusion.
VERIFIED_GROSS = frozenset({GROSS, LINE_TOTAL_GROSS})
#: Classes that describe a net-of-packaging (or unknown, therefore not gross) mass.
NET_LIKE = frozenset({NET, LINE_TOTAL_NET, UNLABELLED})
#: Every class, in the order they should be displayed.
ALL_CLASSES = (GROSS, LINE_TOTAL_GROSS, CUSTOMER_DECLARED_GROSS, NET, LINE_TOTAL_NET,
               UNLABELLED, ESTIMATED, MISSING)

#: Source basis -> class.  Old records carry the left-hand values, so this is
#: the compatibility layer: a stored ``package_total`` must keep reading as
#: "unlabelled", not become gross just because the field is populated.
_SOURCE_BASIS: dict[str, str] = {
    "per_package": GROSS,
    # cargo_parser.py:1715 emits ``per_package_declared`` when the workbook
    # actually wrote a per-carton G.W. column.  Without this closed-vocabulary
    # entry a written gross silently degraded to UNLABELLED and the operator's
    # confirmed parse could not pass a real gross gate.
    "per_package_declared": GROSS,
    "per_package_gross": GROSS,
    "gross_per_package": GROSS,
    "package_gross": GROSS,
    "unit": GROSS,
    "unit_weight": GROSS,
    "gross": GROSS,
    "line_total": LINE_TOTAL_GROSS,
    "total_divided": LINE_TOTAL_GROSS,
    "line_total_gross": LINE_TOTAL_GROSS,
    "customer_rule_gross": CUSTOMER_DECLARED_GROSS,
    "gross_customer_rule_gross": CUSTOMER_DECLARED_GROSS,
    "net": NET,
    "net_only": NET,
    "line_total_net": LINE_TOTAL_NET,
    "package_total": UNLABELLED,
    "package_total_unlabelled": UNLABELLED,
    "unknown": UNLABELLED,
    "": UNLABELLED,
    "estimated": ESTIMATED,
    "estimated_gross": ESTIMATED,
    "missing": MISSING,
}

_LABELS_ZH: dict[str, str] = {
    GROSS: "单件毛重（来源声明）",
    LINE_TOTAL_GROSS: "行毛重合计分摊到单件",
    CUSTOMER_DECLARED_GROSS: "毛重（客户口径，非表内书面声明）",
    NET: "单件净重（不含包装）",
    LINE_TOTAL_NET: "行净重合计分摊到单件",
    UNLABELLED: "单件总重（来源未标明净重/毛重）",
    ESTIMATED: "估算重量",
    MISSING: "无重量",
}

#: Short labels for columns and diagram captions.
_SHORT_ZH: dict[str, str] = {
    GROSS: "毛重",
    LINE_TOTAL_GROSS: "毛重(行合计)",
    CUSTOMER_DECLARED_GROSS: "毛重(客户口径)",
    NET: "净重",
    LINE_TOTAL_NET: "净重(行合计)",
    UNLABELLED: "总重未标口径",
    ESTIMATED: "估算",
    MISSING: "缺失",
}

#: Labels for the aggregated word (``aggregate()`` returns these four keys).
_AGGREGATE_ZH: dict[str, str] = {
    GROSS: "毛重（来源声明）",
    CUSTOMER_DECLARED_GROSS: "毛重（客户口径，非表内书面声明）",
    NET: "净重或未标明毛重（非正式毛重）",
    "mixed": "毛重与净重混合（不能作为正式毛重结论）",
    "none": "无可用重量",
}


def normalise_mass_unit(value_unit: Any, header_unit: Any = None) -> tuple[str, float | None, str]:
    """Return ``(canonical_unit, factor_to_kg, method)`` without guessing.

    A unit written in the cell wins over the unit in the column header.  When
    neither names a known mass unit the result is ``UNKNOWN_UNIT`` with no
    factor; callers must keep the raw number and must not fill a ``*_kg`` field.
    """
    raw = str(value_unit or "").strip().lower()
    header = str(header_unit or "").strip().lower()
    if raw and raw in MASS_FACTORS_TO_KG:
        return _MASS_UNIT_CANONICAL.get(raw, raw), MASS_FACTORS_TO_KG[raw], "cell_unit"
    # ``manifest._header_unit`` has already turned "毛重(t)" into the canonical
    # "t" before calling here, so a bare canonical unit in the header position
    # must convert.  Without this branch a metric-tonne column was read as
    # kilograms -- a 1000x error that no downstream check catches, because the
    # number stays plausible.  Only exact canonical spellings match; anything
    # else still falls through to UNKNOWN_UNIT.
    if header and header in MASS_FACTORS_TO_KG:
        return _MASS_UNIT_CANONICAL.get(header, header), MASS_FACTORS_TO_KG[header], "header_unit"
    # Headers such as "kg/pc" and "NET WEIGHT (KG)" still name a mass unit.
    for token, unit in (("kgs", "kg"), ("kg", "kg"), ("千克", "kg"), ("公斤", "kg"),
                        ("tonnes", "t"), ("tonne", "t"), ("tons", "t"),
                        ("ton", "t"), ("吨", "t"), ("lbs", "lb"), ("lb", "lb"),
                        ("磅", "lb"), ("grams", "g"), ("gram", "g"), ("克", "g")):
        if token in header:
            return unit, MASS_FACTORS_TO_KG[unit], "header_unit"
    if raw or header:
        return WEIGHT_UNIT_UNKNOWN, None, "unrecognised_unit"
    return WEIGHT_UNIT_UNKNOWN, None, "unit_missing"


def normalise_mass(value: float | None, value_unit: Any = None,
                   header_unit: Any = None, *,
                   allow_unknown_as_kg: bool = False) -> tuple[float | None, str, str]:
    """Convert one mass to kg, recording the unit and the conversion method.

    ``allow_unknown_as_kg`` exists only so the legacy ``manifest._convert_mass``
    keeps its historical numbers; every new caller must leave it False.
    """
    if value is None:
        return None, WEIGHT_UNIT_UNKNOWN, "value_missing"
    unit, factor, method = normalise_mass_unit(value_unit, header_unit)
    if factor is None:
        if allow_unknown_as_kg:
            return float(value), str(value_unit or header_unit or "kg").lower(), "legacy_default_kg"
        return None, WEIGHT_UNIT_UNKNOWN, method
    return round(float(value) * factor, 9), unit, method


def normalise_basis(basis: Any) -> str:
    """Map a stored source basis to its weight class."""
    key = str(basis or "").strip().lower()
    return _SOURCE_BASIS.get(key, UNLABELLED)


def classify(package) -> str:
    """The weight class of one package, based on value *and* declared basis.

    A populated ``gross_weight_kg`` is not enough on its own: when the source
    basis says the column was net, the class is net even though the number sits
    in the gross field (FIX-1 moves it; FIX-2 stops mislabelling it).
    """
    basis = normalise_basis(getattr(package, "gross_weight_basis", None))
    gross = getattr(package, "gross_weight_kg", None)
    net = getattr(package, "net_weight_kg", None)
    if gross is not None and gross > 0:
        return basis
    if net is not None and net > 0:
        if basis in (LINE_TOTAL_NET, LINE_TOTAL_GROSS):
            return LINE_TOTAL_NET if basis == LINE_TOTAL_NET else NET
        return NET
    return MISSING


def proven_line_total(piece_value: float | None, pieces: float | None,
                      declared_total: float | None,
                      ratio: float = 1e-4) -> float | None:
    """Return ``declared_total`` when it is provably ``piece_value * pieces``.

    A packing list headed ``N.W. KG/PC`` states a *per-piece* weight; the carton
    weight is that number times ``QTY.PER CASE``.  Rather than trusting the
    header wording, the declared line total is used as the witness: only when
    the multiplication reproduces it is the column read as per-piece.  The value
    itself is never rescaled by guesswork, so a sheet whose weight column really
    is a carton weight keeps its number.
    """
    if piece_value is None or not pieces or declared_total is None:
        return None
    expected = piece_value * pieces
    if abs(expected - declared_total) <= max(0.05, abs(declared_total) * ratio):
        return declared_total
    return None


def planning_mass(package) -> float | None:
    """The magnitude used for ordering, balancing and CG.

    ``planning_mass_kg`` when the parser set it (FIX-1 and later), otherwise the
    populated gross field, otherwise the net field — so a package that predates
    the split keeps working, and a package whose only weight is net still
    contributes its real mass instead of zero.
    """
    explicit = getattr(package, "planning_mass_kg", None)
    if explicit is not None:
        return explicit
    gross = getattr(package, "gross_weight_kg", None)
    if gross is not None:
        return gross
    net = getattr(package, "net_weight_kg", None)
    return net


#: Works for both a ``CargoPackage`` and a ``Placement``.
mass_of = planning_mass


def is_verified_gross(weight_class: Any) -> bool:
    """True only for a gross weight the source actually declared."""
    return str(weight_class or "") in VERIFIED_GROSS


def is_net_like(weight_class: Any) -> bool:
    return str(weight_class or "") in NET_LIKE


def label(weight_class: Any, short: bool = False) -> str:
    table = _SHORT_ZH if short else _LABELS_ZH
    return table.get(str(weight_class or ""), str(weight_class or ""))


def aggregate_label(aggregate_value: Any) -> str:
    return _AGGREGATE_ZH.get(str(aggregate_value or ""), str(aggregate_value or ""))


def aggregate(classes: list[str]) -> str:
    """Collapse per-package classes into the one word a summary can show.

    ``gross`` only when every weighed package is a declared gross weight;
    ``net`` when none of them is; ``mixed`` when both occur; ``none`` when
    nothing has a weight.
    """
    real = [c for c in classes if c and c != MISSING]
    if not real:
        return "none"
    gross = sum(1 for c in real if c in VERIFIED_GROSS)
    if gross == len(real):
        return GROSS
    if all(c in VERIFIED_GROSS or c == CUSTOMER_DECLARED_GROSS for c in real):
        return CUSTOMER_DECLARED_GROSS
    if gross == 0:
        return NET
    return "mixed"


def formal_payload_ok(classes: list[str], *, require_all: bool = True) -> bool:
    """Whether the classes support a formal gross-payload verdict."""
    real = [c for c in classes if c]
    if not real:
        return False
    if require_all and any(c == MISSING for c in real):
        return False
    return all(c in VERIFIED_GROSS for c in real)


def counts(classes: list[str]) -> dict[str, int]:
    out: dict[str, int] = {}
    for weight_class in classes:
        out[weight_class] = out.get(weight_class, 0) + 1
    return out


# ---------------------------------------------------------------------------
# Customer-declared weight basis
# ---------------------------------------------------------------------------
#: Where the shipped customer profiles live.  The rule is data, not code: a
#: profile lists the company names its documents carry and what the single
#: weight column on those documents actually is.
RESOURCE_DIR = Path(__file__).resolve().parents[2] / "resources"


def _norm_text(value: Any) -> str:
    return re.sub(r"\s+", "", str(value or "")).upper()


def load_basis_rules(resource_dir: Path | None = None) -> list[dict]:
    """Every customer profile that declares a weight-basis rule.

    A profile says what its own documents mean; nothing here is inferred from a
    shipment.  Reading them all keeps this a lookup rather than a special case
    for one file name.
    """
    directory = resource_dir or RESOURCE_DIR
    rules: list[dict] = []
    if not directory.exists():
        return rules
    for path in sorted(directory.glob("*customer_profile.json")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        spec = ((payload.get("defaults") or {}).get("weight_semantics") or {})
        if not isinstance(spec, dict) or not spec.get("labeled_weight_is"):
            continue
        rule = dict(spec)
        rule.setdefault("customer_name", payload.get("name"))
        rule.setdefault("customer_aliases", payload.get("aliases") or [])
        rule["_source_file"] = path.name
        rules.append(rule)
    return rules


def match_basis_rule(company_text: Any, *, customer_id: str | None = None,
                     headers: list[str] | None = None,
                     resource_dir: Path | None = None) -> dict | None:
    """The rule that applies to this document, or ``None``.

    Matching is deliberately narrow: the *company the sheet names itself* (or an
    explicit customer id) has to match, so one customer's habit can never leak
    into another's shipment.  The headers are returned as evidence, not used to
    widen the match.
    """
    text = _norm_text(company_text)
    headers_norm = {_norm_text(header) for header in (headers or []) if str(header or "").strip()}
    for rule in load_basis_rules(resource_dir):
        matched_by = None
        if customer_id and customer_id in (rule.get("customer_ids") or []):
            matched_by = "customer_id"
        elif text:
            for marker in rule.get("detect_company_text") or []:
                key = _norm_text(marker)
                if key and key in text:
                    matched_by = f"company_text:{marker}"
                    break
        if matched_by is None:
            continue
        markers = [m for m in rule.get("header_markers") or []
                   if _norm_text(m) in headers_norm]
        receipt = dict(rule)
        receipt["matched_by"] = matched_by
        receipt["matched_headers"] = markers
        receipt["headers_confirmed"] = bool(markers)
        return receipt
    return None


def apply_declared_gross_basis(shipment, rule: dict) -> dict:
    """Re-label the parsed case weight as gross, as this customer writes it.

    The number does not move and does not change: 890 kg was 890 kg before and
    after.  What changes is which question it answers.  Net weight becomes
    unknown, because this document set never stated one, and an empty field is
    the honest reading -- not a copy of the gross.

    Nothing is apportioned here either: the declared footer G.W. is left where
    the audit found it, and the difference between the two remains a finding.
    """
    basis = str(rule.get("basis_tag") or "customer_rule_gross")
    moved_groups = 0
    for group in getattr(shipment, "groups", []) or []:
        if group.net_weight_total_kg is None:
            continue
        group.gross_weight_total_kg = group.net_weight_total_kg
        group.net_weight_total_kg = None
        group.gross_weight_basis = basis
        # ``gross_`` prefix is what the package builder keys on when it decides
        # whether a package may carry a gross value.
        if group.planning_mass_kg is not None:
            group.planning_mass_basis = "gross_" + basis
        moved_groups += 1
    receipt = {
        "basis": str(rule.get("labeled_weight_is") or "gross"),
        "applied": moved_groups > 0,
        "customer": rule.get("customer_name"),
        "matched_by": rule.get("matched_by"),
        "matched_headers": rule.get("matched_headers") or [],
        "headers_confirmed": bool(rule.get("headers_confirmed")),
        "groups_relabelled": moved_groups,
        "basis_tag": basis,
        "fields": rule.get("fields") or [],
        "source_file": rule.get("_source_file"),
        "note": rule.get("_basis"),
        "conflict": rule.get("_conflict"),
    }
    shipment.weight_basis = receipt["basis"] if moved_groups else None
    shipment.weight_basis_receipt = receipt
    return receipt

