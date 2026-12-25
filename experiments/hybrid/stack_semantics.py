"""V5.1.1 TD9 — single tri-state stackability semantics for 2D and 3D.

The production data model already distinguishes three states, but the Hybrid
adapter used to collapse UNKNOWN into ALLOWED (``stackable=True,
stackable_known=True``) while the 3D solver collapsed it into FORBIDDEN.  This
module is the single authoritative interpretation used by both search paths.

    ALLOWED    explicit evidence that stacking is permitted
    FORBIDDEN  explicit evidence that stacking is not permitted (or fragile)
    UNKNOWN    insufficient evidence; MUST NOT be treated as ALLOWED or FORBIDDEN

Two policies share the same tri-state classification while allowing different
search algorithms:

    diagnostic  geometric exploration of UNKNOWN is permitted under an explicit
                policy, missing business evidence is preserved in full, results
                are CONDITIONAL_UNVERIFIED_STACK_DATA and never delivery eligible
                on geometric success alone.
    strict      no stacking on UNKNOWN or partial evidence; FORBIDDEN is refused
                in both modes; no Validator constraint is relaxed.

Nothing in this module edits ``validator.py``, ``n_layer.py`` or any customer
rule/profile data.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

StackState = Literal["ALLOWED", "FORBIDDEN", "UNKNOWN"]
EvidenceState = Literal["VERIFIED", "UNKNOWN"]
StackPolicyMode = Literal["diagnostic", "strict"]

_TRUE_TOKENS = {"true", "yes", "y", "1", "是", "可堆码", "允许", "allowed"}
_FALSE_TOKENS = {"false", "no", "n", "0", "否", "不可堆码", "禁止", "forbidden"}


@dataclass(frozen=True)
class StackPolicy:
    mode: StackPolicyMode
    stack_trial: bool
    require_verified_stack_data: bool
    allow_unknown_geometric_stack: bool

    def as_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "stack_trial": self.stack_trial,
            "require_verified_stack_data": self.require_verified_stack_data,
            "allow_unknown_geometric_stack": self.allow_unknown_geometric_stack,
            "delivery_eligible_on_geometry_alone": False,
        }


POLICIES: dict[str, StackPolicy] = {
    "diagnostic": StackPolicy(
        mode="diagnostic", stack_trial=True,
        require_verified_stack_data=False,
        allow_unknown_geometric_stack=True,
    ),
    "strict": StackPolicy(
        mode="strict", stack_trial=False,
        require_verified_stack_data=True,
        allow_unknown_geometric_stack=False,
    ),
}


def get_policy(mode: str | None) -> StackPolicy:
    key = str(mode or "diagnostic").strip().lower()
    if key not in POLICIES:
        raise ValueError(f"unknown stack_policy mode: {mode!r}; expected diagnostic|strict")
    return POLICIES[key]


def _get(obj: Any, *names: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        for n in names:
            if n in obj and obj[n] is not None:
                return obj[n]
        return default
    for n in names:
        if hasattr(obj, n):
            v = getattr(obj, n)
            if v is not None:
                return v
    return default


def classify_stack_state(raw: Any) -> StackState:
    """Classify stackability into ALLOWED / FORBIDDEN / UNKNOWN.

    ``stackable_known=False`` with ``stackable=False`` is the formal production
    encoding of UNKNOWN (see ``manifest.CargoPackage`` and
    ``simple_packing.models.from_cargo_package``); it is NOT a customer refusal.
    """
    fragile = bool(_get(raw, "fragile", default=False))
    known = _get(raw, "stackable_known", default=None)
    val = _get(raw, "stackable", "stackable_declared", default=None)

    if isinstance(val, str):
        tok = val.strip().lower()
        if tok in _TRUE_TOKENS:
            return "ALLOWED"
        if tok in _FALSE_TOKENS:
            return "FORBIDDEN"
        return "UNKNOWN"

    if known is False:
        # UNKNOWN by explicit "not known" marker; fragile still forbids support.
        return "FORBIDDEN" if fragile else "UNKNOWN"

    if val is None:
        return "FORBIDDEN" if fragile else "UNKNOWN"

    if known is True:
        return "FORBIDDEN" if (fragile or not bool(val)) else "ALLOWED"

    # Boolean without an explicit known flag: a positive declaration is an
    # explicit allowance; an implicit False is NOT a refusal.
    return "ALLOWED" if bool(val) else ("FORBIDDEN" if fragile else "UNKNOWN")


def classify_top_load_state(raw: Any) -> EvidenceState:
    val = _get(raw, "declared_top_load_kg", "max_top_load_kg", "max_top_load", default=None)
    try:
        return "VERIFIED" if val is not None and float(val) > 0 else "UNKNOWN"
    except (TypeError, ValueError):
        return "UNKNOWN"


def classify_layers_state(raw: Any) -> EvidenceState:
    val = _get(raw, "max_stack_layers", default=None)
    try:
        return "VERIFIED" if val is not None and int(val) > 0 else "UNKNOWN"
    except (TypeError, ValueError):
        return "UNKNOWN"


def evidence_record(raw: Any) -> dict[str, str]:
    return {
        "stack_state": classify_stack_state(raw),
        "top_load_state": classify_top_load_state(raw),
        "layers_state": classify_layers_state(raw),
    }


def evidence_profile(rows: list[Any]) -> dict[str, Any]:
    states = {"ALLOWED": 0, "FORBIDDEN": 0, "UNKNOWN": 0}
    top = {"VERIFIED": 0, "UNKNOWN": 0}
    layers = {"VERIFIED": 0, "UNKNOWN": 0}
    for row in rows:
        rec = evidence_record(row)
        states[rec["stack_state"]] += 1
        top[rec["top_load_state"]] += 1
        layers[rec["layers_state"]] += 1
    fully_verified = (
        states["UNKNOWN"] == 0 and top["UNKNOWN"] == 0 and layers["UNKNOWN"] == 0
    )
    return {
        "stack_states": states,
        "top_load_states": top,
        "layers_states": layers,
        "business_evidence_status": (
            "VERIFIED_EVIDENCE" if fully_verified else "UNKNOWN_OR_PARTIAL_EVIDENCE"
        ),
    }


def support_is_valid(support: Any, policy: StackPolicy) -> tuple[bool, str]:
    """Shared 2D/3D support legality check for a lower / supporting cargo."""
    state = classify_stack_state(support)
    if state == "FORBIDDEN":
        return False, "STACK_NOT_CONFIRMED"
    if policy.require_verified_stack_data:
        if state != "ALLOWED":
            return False, "STACK_NOT_CONFIRMED"
        if (classify_top_load_state(support) != "VERIFIED"
                or classify_layers_state(support) != "VERIFIED"):
            return False, "STACK_DATA_MISSING"
    return True, ""


def candidate_evidence_status(placements: list[Any],
                              boxes: dict[str, Any],
                              policy: StackPolicy) -> dict[str, Any]:
    """Business evidence status of an already validated geometric candidate."""
    stacked = 0
    unverified: list[str] = []
    forbidden: list[str] = []
    for p in placements:
        if float(getattr(p, "z", 0.0) or 0.0) <= 0.5:
            continue
        for sid in (getattr(p, "support_below", None) or []):
            sb = boxes.get(str(sid))
            if sb is None:
                continue
            stacked += 1
            state = classify_stack_state(sb)
            if state == "FORBIDDEN":
                forbidden.append(str(sid))
                continue
            if (state != "ALLOWED"
                    or classify_top_load_state(sb) != "VERIFIED"
                    or classify_layers_state(sb) != "VERIFIED"):
                unverified.append(str(sid))
    if forbidden:
        status = "ILLEGAL_FORBIDDEN_SUPPORT"
    elif unverified:
        status = "CONDITIONAL_UNVERIFIED_STACK_DATA" if policy.allow_unknown_geometric_stack else "STRICT_EVIDENCE_VIOLATION"
    else:
        status = "VERIFIED_EVIDENCE"
    return {
        "business_evidence_status": status,
        "stacked_support_links": stacked,
        "unverified_support_ids": sorted(set(unverified)),
        "forbidden_support_ids": sorted(set(forbidden)),
        "policy_mode": policy.mode,
        "delivery_eligible_on_geometry_alone": False,
    }
