"""V4.7 H4 · Layered lexicographic ranking and Pareto non-dominated filter.

Objective hierarchy (strictly layered; NO weighted sum can offset a HARD
violation):
  P0 hard legality : validator hard/customer errors == 0
  P1 load & priority: placed count, then business priority of placed cargo
  P2 space quality  : floor / volume utilisation, stack quality, weight balance
  P3 handling cost  : handling convenience and elapsed time
"""
from __future__ import annotations

from typing import Any

from experiments.solver3d.models import CandidateSolution
from app.services.rule_center.preferences import preference_cost

PARETO_VERSION = "v5.2-pareto-preference-1"


def hard_legality(candidate: CandidateSolution) -> tuple[int, int]:
    """P0: (blocking_flag, blocking_code_count)."""
    v = candidate.validator or {}
    hard = list(v.get("hard_error_codes") or [])
    customer = list(v.get("customer_error_codes") or [])
    return (0 if (v.get("passed") and not hard and not customer) else 1, len(hard) + len(customer))


def layered_rank(candidate: CandidateSolution,
                 priority_by_id: dict[str, int] | None = None,
                 *, preference_rules: list[dict[str, Any]] | None = None,
                 rows_by_id: dict[str, Any] | None = None,
                 profile: Any = None) -> tuple[Any, ...]:
    """Full lexicographic key (smaller is better).

    Strict layer order: P0 hard legality -> P1 placed count / priority ->
    P2.5 preference cost (only when rules exist) -> P2 space quality -> P3 handling.
    A preference can never compensate for a P0 violation or a lost cargo item.
    """
    m = candidate.metrics or {}
    v = candidate.validator or {}
    checks = candidate.constraint_checks or {}
    wd = m.get("weight_distribution") or {}
    placed_ids = {p.cargo_id for p in candidate.placements}
    priority = sum(int((priority_by_id or {}).get(cid, 0)) for cid in placed_ids)
    stack_quality = 0 if checks.get("support_and_layers_code") is None else 1
    p0 = hard_legality(candidate)
    p1 = (-len(candidate.placements), -priority)
    p2 = (
        -float(m.get("floor_utilization") or 0.0),
        -float(m.get("volume_utilization") or 0.0),
        stack_quality,
        0 if wd.get("within_limits") is not False else 1,
    )
    # Handling convenience: fewer distinct tiers and lower max height are easier
    # to load; elapsed time is last.
    tiers = max((int(p.tier or 0) for p in candidate.placements), default=0)
    p3 = (tiers, -float(m.get("max_height_mm") or 0.0), round(float(candidate.elapsed_s), 4))
    if preference_rules:
        p_pref, _ = preference_cost(candidate, preference_rules, rows_by_id or {}, profile)
        return (p0, p1, (p_pref,), p2, p3, candidate.layout_signature())
    return (p0, p1, p2, p3, candidate.layout_signature())


def objective_vector(candidate: CandidateSolution) -> tuple[float, ...]:
    """Maximisation objectives for Pareto dominance (after the P0 gate)."""
    m = candidate.metrics or {}
    checks = candidate.constraint_checks or {}
    return (
        float(len(candidate.placements)),
        float(m.get("floor_utilization") or 0.0),
        float(m.get("volume_utilization") or 0.0),
        0.0 if checks.get("support_and_layers_code") is None else -1.0,
        -round(float(candidate.elapsed_s), 4),
    )


def dominates(a: CandidateSolution, b: CandidateSolution,
              *, priority_by_id: dict[str, int] | None = None,
              preference_rules: list[dict[str, Any]] | None = None,
              rows_by_id: dict[str, Any] | None = None,
              profile: Any = None) -> bool:
    """A dominates B only when both are P0-legal (or A is legal and B is not)."""
    pa, pb = hard_legality(a), hard_legality(b)
    if pa[0] != pb[0]:
        return pa[0] == 0
    if pa[0] != 0:
        return False
    va, vb = objective_vector(a), objective_vector(b)
    if all(x >= y - 1e-9 for x, y in zip(va, vb)) and any(x > y + 1e-9 for x, y in zip(va, vb)):
        return True
    # Tie on numeric objectives: business priority breaks the tie.
    if va == vb:
        return layered_rank(a, priority_by_id, preference_rules=preference_rules,
                            rows_by_id=rows_by_id, profile=profile)[:3] < layered_rank(
                                b, priority_by_id, preference_rules=preference_rules,
                                rows_by_id=rows_by_id, profile=profile)[:3]
    return False


def pareto_front(candidates: list[CandidateSolution],
                 *, priority_by_id: dict[str, int] | None = None,
                 preference_rules: list[dict[str, Any]] | None = None,
                 rows_by_id: dict[str, Any] | None = None,
                 profile: Any = None) -> list[CandidateSolution]:
    """Non-dominated set among P0-legal candidates only."""
    legal = [c for c in candidates if hard_legality(c)[0] == 0]
    front = []
    for c in legal:
        if not any(dominates(other, c, priority_by_id=priority_by_id,
                             preference_rules=preference_rules,
                             rows_by_id=rows_by_id, profile=profile)
                   for other in legal if other is not c):
            front.append(c)
    return sorted(front, key=lambda c: layered_rank(
        c, priority_by_id, preference_rules=preference_rules,
        rows_by_id=rows_by_id, profile=profile))
