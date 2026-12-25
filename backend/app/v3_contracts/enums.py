"""Explicit, closed vocabularies for the additive V3 contract layer.

Values are strings (``str, Enum``) so they serialise cleanly through the
canonical JSON helper and remain comparable with production string fields.
These enums ADD a typed view; they do not replace or mutate production enums.
"""

from __future__ import annotations

from enum import Enum

try:  # Reuse the production authority where available; do not redefine it.
    from ..services.loading.customer_rules import CONSTRAINT_TYPES as _PROD_CONSTRAINT_TYPES
    from ..services.loading.customer_rules import ACTIONS as _PROD_ACTIONS
except Exception:  # pragma: no cover - keeps the adapter importable in isolation
    _PROD_CONSTRAINT_TYPES = frozenset({"HARD", "SOFT", "DEFAULT"})
    _PROD_ACTIONS = frozenset()

CONSTRAINT_TYPES = frozenset(_PROD_CONSTRAINT_TYPES)
KNOWN_ACTIONS = frozenset(_PROD_ACTIONS)


class WeightBasis(str, Enum):
    """How a weight figure was obtained.  Net is NEVER a gross basis."""

    PER_PACKAGE_GROSS = "per_package_gross"       # declared gross of one package
    LINE_TOTAL_GROSS = "line_total_gross"         # declared total for the group (not divided)
    CUSTOMER_DECLARED_GROSS = "customer_declared_gross"  # customer rule, not a written column
    NET_ONLY = "net_only"                         # only a net figure exists -> gross unknown
    UNKNOWN = "UNKNOWN"                           # unverified / missing

    @property
    def is_verified_gross(self) -> bool:
        # Keep this aligned with services.loading.weight_semantics.VERIFIED_GROSS:
        # a customer-rule gross is a profile assumption, not a written G.W.
        # column, so it can never satisfy the verified-gross gate.
        return self in {
            WeightBasis.PER_PACKAGE_GROSS,
            WeightBasis.LINE_TOTAL_GROSS,
        }


#: Basis strings that may be treated as a *per-package* gross.  A line total is
#: deliberately excluded: it is retained separately and never divided.
_PER_PACKAGE_GROSS_BASIS = frozenset({
    "per_package", "package_gross", "unit", "unit_weight",
    "gross", "gross_per_package", "per_package_gross",
    # Production cargo_parser emits ``per_package_declared`` at
    # cargo_parser.py:1715 when the sheet declares a per-package gross
    # (gross_per_package).  It is a verified gross of ONE carton, not a
    # group total -- mapping it to UNKNOWN dropped real G.W. and blocked
    # every real workbook at the confirmation gate.  Group-total bases
    # ("group_total_manual"/"group_total_declared"/"sum_of_rows_declared")
    # are deliberately NOT listed: they must never be divided into a
    # per-package gross.
    "per_package_declared",
})
_LINE_TOTAL_GROSS_BASIS = frozenset({
    "line_total", "total_divided", "line_total_gross", "total_gross",
})
_CUSTOMER_GROSS_BASIS = frozenset({
    "customer_rule_gross", "gross_customer_rule_gross", "customer_declared_gross",
})
_NET_BASIS = frozenset({"net", "net_only", "line_total_net", "net_only_declared"})


def weight_basis_from_legacy(raw: object | None) -> WeightBasis:
    """Map a production ``gross_weight_basis`` string onto the typed enum.

    Unknown / missing input stays UNKNOWN (no silent inference).
    """
    if raw is None:
        return WeightBasis.UNKNOWN
    token = str(raw).strip().lower()
    if token in _PER_PACKAGE_GROSS_BASIS:
        return WeightBasis.PER_PACKAGE_GROSS
    if token in _LINE_TOTAL_GROSS_BASIS:
        return WeightBasis.LINE_TOTAL_GROSS
    if token in _CUSTOMER_GROSS_BASIS:
        return WeightBasis.CUSTOMER_DECLARED_GROSS
    if token in _NET_BASIS:
        return WeightBasis.NET_ONLY
    return WeightBasis.UNKNOWN


class OrientationPolicy(str, Enum):
    FIXED = "fixed"           # no rotation allowed
    ROTATE_90 = "rotate_90"   # 90-degree rotation allowed
    UNKNOWN = "UNKNOWN"


class StackingPolicy(str, Enum):
    STACKABLE = "stackable"
    NOT_STACKABLE = "not_stackable"
    UNKNOWN = "UNKNOWN"


class Confidence(str, Enum):
    SOURCE = "source"             # written in the source document
    INFERRED = "inferred"         # derived, flagged as such
    USER_OVERRIDE = "user_override"
    UNKNOWN = "UNKNOWN"


class ReviewStatus(str, Enum):
    UNREVIEWED = "unreviewed"
    REVIEWED = "reviewed"
    REJECTED = "rejected"
    AUTO_ACCEPTED = "auto_accepted"


class Severity(str, Enum):
    """Rule severity view: HARD/SOFT come from CONSTRAINT_TYPES, REVIEW is added
    by evidence status (unverified evidence is downgraded to a review item)."""

    HARD = "HARD"
    SOFT = "SOFT"
    REVIEW = "REVIEW"


def severity_from(constraint_type: object | None, evidence_status: object | None) -> Severity:
    """Deterministic mapping from production constraint type + evidence status.

    ``DEFAULT`` is treated as a soft preference.  Any unresolved evidence
    (``unverified`` / ``needs_review`` / ``unknown`` / ``None`` for a rule that
    is not explicitly ``verified``) is downgraded to REVIEW so an unconfirmed
    rule can never silently act as a hard constraint.
    """
    raw = str(constraint_type or "SOFT").strip().upper()
    if raw not in CONSTRAINT_TYPES:
        raw = "SOFT"
    evidence = str(evidence_status or "").strip().lower()
    unresolved = evidence in {"", "unverified", "unknown", "needs_review", "pending"}
    if unresolved:
        return Severity.REVIEW
    if raw == "HARD":
        return Severity.HARD
    return Severity.SOFT
