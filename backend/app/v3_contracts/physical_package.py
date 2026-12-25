"""PhysicalPackage: a stable, typed physical-package view over legacy cargo dicts.

Key invariants (all enforced here, not merely documented):

* ``commodity_qty`` (SKU pieces), ``package_count`` (physical cartons/cases)
  and ``qty_per_package`` (pieces per carton) are THREE separate fields; one is
  never substituted for another.
* ``gross_weight_kg`` is the verified gross of ONE package or ``None``.  Net
  weight is never copied into it.
* A group/line total is retained in ``declared_line_total_gross_kg`` and is
  NEVER divided into ``gross_weight_kg``.
* Any unverifiable figure (``UNKNOWN`` / missing / unparsable) stays ``None``.

Pure and deterministic: no I/O, no clock, no database access.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping

from .enums import (
    Confidence,
    OrientationPolicy,
    ReviewStatus,
    StackingPolicy,
    WeightBasis,
    weight_basis_from_legacy,
)

_UNKNOWN_TOKENS = frozenset({"", "unknown", "n/a", "na", "none", "null", "-", "--", "nan", "inf", "-inf"})


def to_decimal_or_none(value: Any) -> Decimal | None:
    """Parse a business number into Decimal; UNKNOWN/missing -> ``None``.

    ``bool`` is rejected explicitly (it is an ``int`` subclass in Python and
    would otherwise silently become 0/1).
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        return Decimal(str(value))
    token = str(value).strip()
    if token.lower() in _UNKNOWN_TOKENS:
        return None
    try:
        return Decimal(token.replace(",", "").strip())
    except (InvalidOperation, ValueError):
        return None


def _to_int_or_none(value: Any) -> int | None:
    dec = to_decimal_or_none(value)
    if dec is None:
        return None
    try:
        return int(dec)
    except (ValueError, OverflowError):
        return None


@dataclass(frozen=True)
class DimensionsMM:
    length_mm: Decimal | None = None
    width_mm: Decimal | None = None
    height_mm: Decimal | None = None

    def as_tuple(self) -> tuple[Decimal | None, Decimal | None, Decimal | None]:
        return (self.length_mm, self.width_mm, self.height_mm)

    def is_complete(self) -> bool:
        return all(part is not None for part in self.as_tuple())


@dataclass(frozen=True)
class SourceEvidence:
    """Where a value was read from.  All fields optional; never invented."""

    file: str | None = None
    sheet: str | None = None
    row: int | None = None
    cell: str | None = None


def _blank_to_none(value: Any) -> str | None:
    if value is None:
        return None
    token = str(value).strip()
    return None if token == "" else token


def source_evidence_from_legacy(data: Mapping[str, Any]) -> SourceEvidence:
    """Extract provenance from a legacy cargo dict, preserving unknowns as None."""
    raw = data.get("source_evidence")
    if isinstance(raw, Mapping):
        return SourceEvidence(
            file=_blank_to_none(raw.get("file") or raw.get("source_file")),
            sheet=_blank_to_none(raw.get("sheet")),
            row=_to_int_or_none(raw.get("row")),
            cell=_blank_to_none(raw.get("cell")),
        )
    refs = data.get("source_refs") or []
    first: Mapping[str, Any] = refs[0] if refs and isinstance(refs[0], Mapping) else {}
    file_value = data.get("source_file") or data.get("file") or first.get("file")
    sheet = data.get("sheet") or first.get("sheet")
    row = (
        data.get("row") if "row" in data
        else data.get("row_index", first.get("row_index", first.get("row")))
    )
    cell = data.get("cell") or first.get("cell")
    return SourceEvidence(
        file=_blank_to_none(file_value),
        sheet=_blank_to_none(sheet),
        row=_to_int_or_none(row),
        cell=_blank_to_none(cell),
    )


def _stable_id(data: Mapping[str, Any], evidence: SourceEvidence, cargo_id: str, index: int | None) -> str:
    explicit = _blank_to_none(data.get("physical_package_id"))
    if explicit:
        return explicit
    if evidence.file or evidence.sheet or evidence.row is not None or evidence.cell:
        parts = [
            evidence.file or "",
            evidence.sheet or "",
            "" if evidence.row is None else str(evidence.row),
            evidence.cell or "",
            "" if index is None else str(index),
        ]
        return "#".join(parts)
    return f"{cargo_id}#{0 if index is None else index}"


@dataclass(frozen=True)
class PhysicalPackage:
    """One physical package.  Every business figure is Decimal or ``None``."""

    physical_package_id: str
    cargo_id: str
    commodity_qty: Decimal | None = None            # SKU pieces (a LINE quantity)
    package_count: Decimal | None = None            # physical cartons/cases
    qty_per_package: Decimal | None = None          # pieces per carton
    dims_mm: DimensionsMM = DimensionsMM()
    gross_weight_kg: Decimal | None = None          # verified gross of ONE package
    net_weight_kg: Decimal | None = None
    #: Group/line total as DECLARED.  Never divided into gross_weight_kg.
    declared_line_total_gross_kg: Decimal | None = None
    weight_basis: WeightBasis = WeightBasis.UNKNOWN
    orientation_policy: OrientationPolicy = OrientationPolicy.UNKNOWN
    stacking_policy: StackingPolicy = StackingPolicy.UNKNOWN
    description: str | None = None
    source_evidence: SourceEvidence = SourceEvidence()
    confidence: Confidence = Confidence.UNKNOWN
    review_status: ReviewStatus = ReviewStatus.UNREVIEWED

    def critical_fields_missing(self) -> tuple[str, ...]:
        """Fields that block confirmation, in a stable order."""
        missing: list[str] = []
        if not self.dims_mm.is_complete():
            missing.append("dims_mm")
        if self.gross_weight_kg is None:
            missing.append("gross_weight_kg")
        if self.package_count is None:
            missing.append("package_count")
        if not isinstance(self.weight_basis, WeightBasis) or not self.weight_basis.is_verified_gross:
            missing.append("weight_basis")
        return tuple(missing)

    def to_legacy_dict(self) -> dict[str, Any]:
        """Explicit reverse view for an adapter round-trip (no inference)."""
        return {
            "physical_package_id": self.physical_package_id,
            "cargo_id": self.cargo_id,
            "quantity": None if self.commodity_qty is None else str(self.commodity_qty),
            "package_count": None if self.package_count is None else str(self.package_count),
            "pieces_per_case": None if self.qty_per_package is None else str(self.qty_per_package),
            "length_mm": None if self.dims_mm.length_mm is None else str(self.dims_mm.length_mm),
            "width_mm": None if self.dims_mm.width_mm is None else str(self.dims_mm.width_mm),
            "height_mm": None if self.dims_mm.height_mm is None else str(self.dims_mm.height_mm),
            "gross_weight_kg": None if self.gross_weight_kg is None else str(self.gross_weight_kg),
            "net_weight_kg": None if self.net_weight_kg is None else str(self.net_weight_kg),
            "declared_gross_weight_kg": (
                None if self.declared_line_total_gross_kg is None else str(self.declared_line_total_gross_kg)
            ),
            "gross_weight_basis": self.weight_basis.value,
            "orientation_policy": self.orientation_policy.value,
            "stacking_policy": self.stacking_policy.value,
            "description": self.description,
            "source_evidence": asdict(self.source_evidence),
            "confidence": self.confidence.value,
            "review_status": self.review_status.value,
        }

    @classmethod
    def from_legacy_cargo_dict(
        cls,
        data: Mapping[str, Any],
        *,
        index: int | None = None,
    ) -> "PhysicalPackage":
        """Adapt a production ``CargoPackage``-shaped dict into this contract.

        ``index`` is the piece ordinal used only when the source does not carry
        an explicit ``physical_package_id``; it keeps IDs stable and unique for
        multiple physical packages that share one source row.
        """
        if not isinstance(data, Mapping):
            raise TypeError("data must be a mapping")

        evidence = source_evidence_from_legacy(data)
        cargo_id = _blank_to_none(data.get("cargo_id")) or _blank_to_none(data.get("case_id")) or "?"
        basis = weight_basis_from_legacy(data.get("gross_weight_basis") or data.get("weight_basis"))

        gross_raw = data.get("gross_weight_kg")
        net_raw = data.get("net_weight_kg")
        declared_raw = data.get("declared_gross_weight_kg")

        gross: Decimal | None = None
        net: Decimal | None = to_decimal_or_none(net_raw)

        # ``declared_gross_weight_kg`` is a declared group/line total.  Keep it
        # for audit even when the package basis is a verified per-package gross
        # (the real parser emits both: 260 kg per carton and 520 kg declared for
        # two cartons).  It is NEVER a fallback for a missing single-package
        # gross -- that would silently turn a group total into a carton weight.
        declared_total: Decimal | None = to_decimal_or_none(declared_raw)

        if basis is WeightBasis.PER_PACKAGE_GROSS:
            # Only the explicit per-package figure may populate this field.
            gross = to_decimal_or_none(gross_raw)
        elif basis is WeightBasis.CUSTOMER_DECLARED_GROSS:
            # A customer-rule gross is a Profile assumption, not a written G.W.
            # declaration.  ``services/loading/weight_semantics.py`` excludes it
            # from VERIFIED_GROSS, so it must NOT populate the verified field or
            # satisfy critical_fields_missing().  The source row remains the
            # audit record; nothing is divided or silently promoted here.
            gross = None
        elif basis is WeightBasis.LINE_TOTAL_GROSS:
            # Keep the declared TOTAL as-is.  Never divide it into one package.
            # When both fields exist, the basis-selected value is authoritative.
            gross_basis_total = to_decimal_or_none(gross_raw)
            if gross_basis_total is not None:
                declared_total = gross_basis_total
        elif basis is WeightBasis.NET_ONLY:
            # A net figure is not gross.  Retain it as net only.
            gross = None
            if net is None and gross_raw is not None:
                net = to_decimal_or_none(gross_raw)
        else:  # UNKNOWN
            gross = None

        # Orientation / stacking: only infer from a boolean when the source
        # explicitly states that the property is known.
        orientation = OrientationPolicy.UNKNOWN
        raw_orientation = data.get("orientation_policy")
        if raw_orientation is not None:
            try:
                orientation = OrientationPolicy(str(raw_orientation).strip().lower())
            except ValueError:
                orientation = OrientationPolicy.UNKNOWN
        elif "can_rotate_90" in data:
            orientation = (
                OrientationPolicy.ROTATE_90 if bool(data.get("can_rotate_90"))
                else OrientationPolicy.FIXED
            )

        stacking = StackingPolicy.UNKNOWN
        raw_stacking = data.get("stacking_policy")
        if raw_stacking is not None:
            try:
                stacking = StackingPolicy(str(raw_stacking).strip().lower())
            except ValueError:
                stacking = StackingPolicy.UNKNOWN
        elif bool(data.get("stackable_known")) and "stackable" in data:
            stacking = (
                StackingPolicy.STACKABLE if bool(data.get("stackable"))
                else StackingPolicy.NOT_STACKABLE
            )

        try:
            confidence = Confidence(str(data.get("confidence") or "UNKNOWN").strip().lower())
        except ValueError:
            confidence = Confidence.UNKNOWN
        try:
            review = ReviewStatus(str(data.get("review_status") or "unreviewed").strip().lower())
        except ValueError:
            review = ReviewStatus.UNREVIEWED

        dims = DimensionsMM(
            length_mm=to_decimal_or_none(data.get("length_mm")),
            width_mm=to_decimal_or_none(data.get("width_mm")),
            height_mm=to_decimal_or_none(data.get("height_mm")),
        )

        return cls(
            physical_package_id=_stable_id(data, evidence, cargo_id, index),
            cargo_id=cargo_id,
            commodity_qty=to_decimal_or_none(data.get("quantity") or data.get("commodity_qty")),
            package_count=to_decimal_or_none(data.get("package_count")),
            qty_per_package=to_decimal_or_none(data.get("qty_per_package") or data.get("pieces_per_case")),
            dims_mm=dims,
            gross_weight_kg=gross,
            net_weight_kg=net,
            declared_line_total_gross_kg=declared_total,
            weight_basis=basis,
            orientation_policy=orientation,
            stacking_policy=stacking,
            description=_blank_to_none(data.get("description")),
            source_evidence=evidence,
            confidence=confidence,
            review_status=review,
        )
