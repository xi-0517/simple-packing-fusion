"""Additive business gate over Rule Compiler diagnostics (Stage D closeout).

The compiler deliberately never says PASS.  This module converts its
diagnostics into an explicit, auditable *gate decision* so that an unresolved
REVIEW item can never be silently skipped and an unsupported HARD rule can
never be reported as executed.

Design rules enforced here
--------------------------
1. No silent skip: every REVIEW-worthy diagnostic becomes a ReviewItem that is
   carried into the decision, resolved or not.
2. No fabricated capability: an effect whose solver+validator support is
   unsupported/unknown, or a HARD rule in REVIEW, is surfaced explicitly.
3. Human handling is evidence-bearing: a resolution is complete only when it
   carries BOTH a non-empty ``operator`` and a non-empty ``evidence``.
4. No full compliance PASS from the gate: even a fully handled review set can
   at best reach ``CLEARED_WITH_DEVIATIONS``.  ``full_compliance_allowed`` is
   True only when there was never any review item or deviation, and even then
   the independent Validator remains the final authority.
5. SOFT unmet effects are recorded as deviations, never as HARD violations.

This module is read-only with respect to production: it imports the compiler's
pure helpers and changes nothing upstream.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from .capabilities import UNKNOWN, UNSUPPORTED, capability_of, effect_for_action
from .compiler import canonical_hash, summary_of

GATE_VERSION = "v3-stageD-review-gate-1"

NEEDS_HUMAN_REVIEW = "NEEDS_HUMAN_REVIEW"
BLOCKED_BY_REVIEW = "BLOCKED_BY_REVIEW"
UNSUPPORTED_HARD_RULE = "UNSUPPORTED_HARD_RULE"
CLEARED_WITH_DEVIATIONS = "CLEARED_WITH_DEVIATIONS"
CLEARED = "CLEARED"
GATE_STATUSES = (
    UNSUPPORTED_HARD_RULE,
    BLOCKED_BY_REVIEW,
    NEEDS_HUMAN_REVIEW,
    CLEARED_WITH_DEVIATIONS,
    CLEARED,
)

# Root causes that always require a human decision.  Consequential codes
# (EFFECT_WITHHELD, PARTIAL_CAPABILITY, VALIDATOR_ONLY_EFFECT, ...) are
# intentionally excluded: they are consequences, not independent review items.
REVIEW_CODES = frozenset({
    "REVIEW_EVIDENCE",
    "REVIEW_SEVERITY",
    "UNKNOWN_CONDITION_FIELD",
    "UNKNOWN_ACTION",
    "UNKNOWN_CONDITION_OPERATOR",
    "UNSUPPORTED_EFFECT",
    "VALIDATION_ERROR",
    "HARD_RULE_CONFLICT",
    "PRIORITY_INVERSION",
    "INVALID_RULE_SHAPE",
})

# Diagnostics that name a HARD rule explicitly.
_HARD_CODES = frozenset({"HARD_RULE_CONFLICT", "PRIORITY_INVERSION"})

# Effects whose presence forces REVIEW in classify_rules because no authority
# can actually honour them.  These count as capability gaps, not mere evidence.
_GAP_REVIEW_EFFECTS = frozenset({
    "unknown_action",
    "unknown_attribute_constraints",
    "no_upside_down",
    "heavy_at_bottom",
})

_VALID_DECISIONS = frozenset({"accept", "waive", "reject", "escalate"})


def _text(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _capability_gap(effect: str) -> bool:
    cap = capability_of(effect)
    return (cap["solver_support"] in {UNSUPPORTED, UNKNOWN}
            and cap["validator_support"] in {UNSUPPORTED, UNKNOWN})


@dataclass(frozen=True)
class Resolution:
    """A human decision with mandatory provenance."""

    operator: str
    evidence: str
    decision: str = "accept"

    @property
    def is_complete(self) -> bool:
        return (bool(self.operator) and bool(self.evidence)
                and self.decision in _VALID_DECISIONS)

    def to_dict(self) -> dict[str, Any]:
        return {"operator": self.operator, "evidence": self.evidence,
                "decision": self.decision, "complete": self.is_complete}


def _parse_resolutions(resolutions: Mapping[str, Any] | None) -> dict[str, Resolution]:
    out: dict[str, Resolution] = {}
    for raw_key, raw in (resolutions or {}).items():
        key = _text(raw_key)
        if not key:
            continue
        if isinstance(raw, Resolution):
            out[key] = raw
            continue
        if not isinstance(raw, Mapping):
            # An ad-hoc value can never satisfy the evidence requirement.
            out[key] = Resolution("", "", "invalid")
            continue
        out[key] = Resolution(
            operator=_text(raw.get("operator")),
            evidence=_text(raw.get("evidence")),
            decision=_text(raw.get("decision")) or "accept",
        )
    return out


def _rule_ids(diag_rule_id: str) -> tuple[str, ...]:
    parts = {_text(p) for p in str(diag_rule_id or "").split(",")}
    return tuple(sorted(p for p in parts if p))


@dataclass(frozen=True)
class ReviewItem:
    """One diagnostic that a human must acknowledge, with its disposition."""

    rule_id: str
    rule_ids: tuple[str, ...]
    code: str
    message: str
    severity: str
    capability_gap: bool
    resolved: bool
    resolution: tuple[tuple[str, str], ...]  # sorted key/value, hashable

    def resolution_dict(self) -> dict[str, str]:
        return {k: v for k, v in self.resolution}

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "rule_ids": list(self.rule_ids),
            "code": self.code,
            "message": self.message,
            "severity": self.severity,
            "capability_gap": self.capability_gap,
            "resolved": self.resolved,
            "resolution": self.resolution_dict(),
        }


@dataclass(frozen=True)
class GateDecision:
    """Deterministic, serialisable outcome of the review gate."""

    gate_version: str
    status: str
    decision_hash: str
    review_items: tuple[ReviewItem, ...]
    unsupported_hard_rules: tuple[str, ...]
    blocked_hard_rules: tuple[str, ...]
    deviations: tuple[tuple[str, str], ...]
    execution_allowed: bool
    full_compliance_allowed: bool
    notes: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "gate_version": self.gate_version,
            "status": self.status,
            "decision_hash": self.decision_hash,
            "review_items": [item.to_dict() for item in self.review_items],
            "unsupported_hard_rules": list(self.unsupported_hard_rules),
            "blocked_hard_rules": list(self.blocked_hard_rules),
            "deviations": [
                {"rule_id": rid, "kind": kind} for rid, kind in self.deviations],
            "unresolved_review_count": sum(
                1 for item in self.review_items if not item.resolved),
            "resolved_review_count": sum(
                1 for item in self.review_items if item.resolved),
            "execution_allowed": self.execution_allowed,
            "full_compliance_allowed": self.full_compliance_allowed,
            "notes": list(self.notes),
        }


def _classified_index(summary: dict[str, Any]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for item in summary.get("classified_rules") or []:
        rid = _text(item.get("rule_id"))
        if rid and rid not in out:
            out[rid] = dict(item)
    return out


def _source_hard_ids(ruleset: Mapping[str, Any] | None) -> dict[str, bool]:
    """Map rule_id -> original constraint_type == HARD, when source is supplied."""
    out: dict[str, bool] = {}
    if not isinstance(ruleset, Mapping):
        return out
    for raw in ruleset.get("rules") or []:
        if not isinstance(raw, Mapping):
            continue
        rid = _text(raw.get("rule_id"))
        if rid:
            out[rid] = _text(raw.get("constraint_type")).upper() == "HARD"
    return out


def _is_hard(rid: str, *, source: dict[str, bool],
             classified: dict[str, dict[str, Any]],
             codes: set[str]) -> bool:
    if rid in source:
        return source[rid]
    item = classified.get(rid)
    if item and _text(item.get("severity")).upper() == "HARD":
        return True
    return bool(codes & _HARD_CODES)


def _rule_has_gap(rid: str, *, unsupported: tuple[str, ...],
                  classified: dict[str, dict[str, Any]],
                  items: list[ReviewItem]) -> bool:
    for label in unsupported:
        if not label.startswith(rid + ":"):
            continue
        action = label.split(":", 1)[1]
        if _capability_gap(effect_for_action(action)):
            return True
    item = classified.get(rid)
    if item:
        for reason in item.get("reasons") or []:
            if str(reason).startswith("unsupported_effect:"):
                return True
            if str(reason).startswith("review_effect:"):
                effect = str(reason).split(":", 1)[1]
                if effect in _GAP_REVIEW_EFFECTS:
                    return True
    for review in items:
        if rid in review.rule_ids and review.code in {
                "UNKNOWN_ACTION", "UNSUPPORTED_EFFECT",
                "UNKNOWN_CONDITION_FIELD", "UNKNOWN_CONDITION_OPERATOR"}:
            return True
    return False


def _match_resolution(ids: tuple[str, ...], code: str,
                      resolutions: dict[str, Resolution]) -> Resolution | None:
    """Key may be a rule_id or 'rule_id:code'; any participant may resolve it."""
    candidates = [*[f"{rid}:{code}" for rid in ids], *ids]
    found: list[Resolution] = []
    for key in candidates:
        resolution = resolutions.get(key)
        if resolution is not None and resolution.is_complete:
            found.append(resolution)
    if not found:
        return None
    # Deterministic: highest-ranked decision, then operator, then evidence.
    return sorted(found, key=lambda r: (r.decision, r.operator, r.evidence))[0]


def _resolution_tuple(resolution: Resolution | None) -> tuple[tuple[str, str], ...]:
    if resolution is None:
        return ()
    return tuple(sorted({
        "operator": resolution.operator,
        "evidence": resolution.evidence,
        "decision": resolution.decision,
    }.items()))


def evaluate_gate(compiled: Any, *, resolutions: Mapping[str, Any] | None = None,
                  ruleset: Mapping[str, Any] | None = None) -> GateDecision:
    """Turn compiler diagnostics into an explicit, evidence-bearing gate decision.

    ``resolutions`` maps a rule_id (or ``rule_id:code``) to a mapping with
    ``operator`` and ``evidence`` (and optionally ``decision``).  A record
    missing either field is treated as incomplete and the item stays
    unresolved.  ``ruleset`` is optional; when supplied it lets the gate honour
    the *original* HARD/SOFT designation that classify_rules may have relaxed
    to REVIEW.
    """
    summary = summary_of(compiled)
    classified = _classified_index(summary)
    source_hard = _source_hard_ids(ruleset)
    parsed = _parse_resolutions(resolutions)
    raw_diagnostics = summary.get("diagnostic_records") or []

    items: list[ReviewItem] = []
    for diag in raw_diagnostics:
        code = _text(diag.get("code"))
        if code not in REVIEW_CODES:
            continue
        ids = _rule_ids(diag.get("rule_id"))
        details = diag.get("details")
        if isinstance(details, Mapping):
            ids = tuple(sorted(set(ids) | set(_rule_ids(
                details.get("conflicting_rule_ids")))))
        display_id = ids[0] if ids else ""
        severity_source = classified.get(display_id) or {}
        severity = _text(severity_source.get("severity")).upper() or (
            "HARD" if code in _HARD_CODES else "REVIEW")
        codes_for_rule = {_text(d.get("code")) for d in raw_diagnostics
                          if display_id in _rule_ids(d.get("rule_id"))}
        hard = _is_hard(display_id, source=source_hard,
                        classified={display_id: severity_source} if severity_source else {},
                        codes=codes_for_rule)
        gap = code in {"UNKNOWN_ACTION", "UNSUPPORTED_EFFECT",
                       "UNKNOWN_CONDITION_FIELD", "UNKNOWN_CONDITION_OPERATOR"}
        if gap is False:
            gap = any(
                str(r).startswith("unsupported_effect:")
                or (str(r).startswith("review_effect:")
                    and str(r).split(":", 1)[1] in _GAP_REVIEW_EFFECTS)
                for r in (severity_source.get("reasons") or []))
        resolution = _match_resolution(ids, code, parsed)
        items.append(ReviewItem(
            rule_id=display_id,
            rule_ids=ids,
            code=code,
            message=_text(diag.get("message")),
            severity="HARD" if hard else severity,
            capability_gap=bool(gap),
            resolved=resolution is not None,
            resolution=_resolution_tuple(resolution),
        ))

    unsupported = tuple(_text(x) for x in (getattr(compiled, "unsupported", ()) or ()))
    all_ids = sorted({rid for item in items for rid in item.rule_ids}
                     | {label.split(":", 1)[0] for label in unsupported if ":" in label})

    gap_by_rule: dict[str, bool] = {}
    hard_by_rule: dict[str, bool] = {}
    codes_by_rule: dict[str, set[str]] = {}
    for rid in all_ids:
        coded = {item.code for item in items if rid in item.rule_ids}
        codes_by_rule[rid] = coded
        hard_by_rule[rid] = _is_hard(rid, source=source_hard, classified=classified,
                                     codes=coded)
        gap_by_rule[rid] = _rule_has_gap(
            rid, unsupported=unsupported, classified=classified, items=items)

    unsupported_hard = tuple(sorted(
        rid for rid in all_ids if hard_by_rule[rid] and gap_by_rule[rid]))

    unresolved_by_rule: dict[str, bool] = {}
    for rid in all_ids:
        relevant = [item for item in items if rid in item.rule_ids]
        unresolved_by_rule[rid] = bool(relevant) and any(
            not item.resolved for item in relevant)

    blocked_hard = tuple(sorted(
        rid for rid in all_ids
        if hard_by_rule[rid] and unresolved_by_rule[rid] and rid not in unsupported_hard))

    unresolved_items = [item for item in items if not item.resolved]

    # SOFT effects that the compiler withheld are deviations, not HARD breaches.
    deviations: set[tuple[str, str]] = set()
    for rid in all_ids:
        soft = not hard_by_rule[rid]
        withheld = any(label.startswith(rid + ":") for label in unsupported)
        if soft and withheld and rid not in unsupported_hard:
            deviations.add((rid, "SOFT_EFFECT_WITHHELD"))
    for key, resolution in parsed.items():
        if resolution.decision == "reject" and resolution.is_complete:
            rid = key.split(":", 1)[0]
            if rid and not hard_by_rule.get(rid, False):
                deviations.add((rid, "HUMAN_REJECTED_SOFT"))
    for label in summary.get("partial_effects") or []:
        rid = str(label).split(":", 1)[0]
        if rid and not hard_by_rule.get(rid, True) and rid in all_ids:
            deviations.add((rid, "PARTIAL_SOFT_EFFECT"))

    had_review = bool(items)
    if unsupported_hard:
        status = UNSUPPORTED_HARD_RULE
    elif blocked_hard:
        status = BLOCKED_BY_REVIEW
    elif unresolved_items:
        status = NEEDS_HUMAN_REVIEW
    elif had_review or deviations:
        status = CLEARED_WITH_DEVIATIONS
    else:
        status = CLEARED

    notes = (
        "Gate never issues a compliance PASS; only the independent Validator does.",
        "REVIEW items are carried explicitly and are never silently skipped."
        if had_review else
        "No REVIEW items were emitted by the compiler.",
        "Unresolved HARD REVIEW items block execution." if blocked_hard else
        "No unresolved HARD REVIEW item blocks execution.",
        "SOFT unmet effects are deviations, not HARD violations.",
    )
    execution_allowed = status not in {UNSUPPORTED_HARD_RULE, BLOCKED_BY_REVIEW}
    # A PARTIAL capability is not a full implementation of the declared rule,
    # so it must not be mistaken for a gate-cleared full-compliance claim.
    has_partial = bool(summary.get("partial_effects") or [])
    full_compliance_allowed = (status == CLEARED and not deviations
                               and not had_review and not has_partial)

    base = {
        "gate_version": GATE_VERSION,
        "status": status,
        "review_items": [item.to_dict() for item in items],
        "unsupported_hard_rules": list(unsupported_hard),
        "blocked_hard_rules": list(blocked_hard),
        "deviations": [{"rule_id": rid, "kind": kind}
                       for rid, kind in sorted(deviations)],
        "execution_allowed": execution_allowed,
        "full_compliance_allowed": full_compliance_allowed,
        "notes": list(notes),
    }
    decision_hash = canonical_hash(base)
    return GateDecision(
        gate_version=GATE_VERSION,
        status=status,
        decision_hash=decision_hash,
        review_items=tuple(items),
        unsupported_hard_rules=unsupported_hard,
        blocked_hard_rules=blocked_hard,
        deviations=tuple(sorted(deviations)),
        execution_allowed=execution_allowed,
        full_compliance_allowed=full_compliance_allowed,
        notes=notes,
    )
