"""Phase 4 — LNS / ALNS over package subsets (research only).

Destroy operators remove a subset from the *working* package list; repair
re-solves with the existing production solver using a constrained-first order
and a bounded seed.  No saved formal Plan is ever opened or modified — every
iteration builds a fresh candidate from the in-memory input packages.

Adaptive operator weights (ALNS) and a simulated-annealing-like acceptance
rule are implemented with a fixed integer RNG seed for reproducibility.
"""

from __future__ import annotations

import math
import random
import time
from typing import Any, Callable

from ..manifest import CargoPackage
from .adapter import solve_candidate
from .core import Candidate, CandidatePool, content_hash

REMOVAL_OPERATORS = (
    "random_removal",
    "crowded_region_removal",
    "difficult_cargo_removal",
    "related_cargo_removal",
    "customer_group_removal",
    "cross_container_removal",
)
REPAIR_OPERATORS = ("solver_resolve", "constrained_first", "multi_seed_repair")


def _volume(p: CargoPackage) -> float:
    return (p.length_mm or 0) * (p.width_mm or 0) * (p.height_mm or 0)


def _constrained(p: CargoPackage) -> float:
    score = 0.0
    score += 0 if p.can_rotate_90 else 4
    score += 0 if p.stackable else 4
    score += 2 if p.fragile else 0
    score += 2 if p.exact_stack_layers else 0
    score += max(p.length_mm or 0, p.width_mm or 0) / 500.0
    return score


def _group(p: CargoPackage) -> str:
    return (p.cargo_id or "").split("-")[0]


def _select_removal(
    operator: str, packages: list[CargoPackage], base: Candidate,
    rng: random.Random, degree: int,
) -> tuple[list[CargoPackage], dict[str, Any]]:
    """Return the subset to REMOVE from the working package list."""
    placed = [c for c in packages if c.cargo_id in set(base.placed_ids)]
    if not placed:
        return [], {"operator": operator, "removed": []}
    degree = max(1, min(degree, len(placed)))
    if operator == "random_removal":
        removed = rng.sample(placed, degree)
    elif operator == "crowded_region_removal":
        # Rank by local placement density (neighbouring placed centres within 600mm)
        centres = [(p.cargo_id, p.x + p.length_mm / 2, p.y + p.width_mm / 2)
                   for c in base.containers for p in c["placements"]]
        def density(pkg: CargoPackage) -> float:
            own = [q for q in placed if q.cargo_id == pkg.cargo_id]
            if not own:
                return 0.0
            cx = own[0].length_mm / 2
            cy = own[0].width_mm / 2
            return float(sum(1 for _, x, y in centres
                             if abs(x - cx) <= 600 and abs(y - cy) <= 600))
        removed = sorted(placed, key=lambda p: (-density(p), p.cargo_id))[:degree]
    elif operator == "difficult_cargo_removal":
        removed = sorted(placed, key=lambda p: (-_constrained(p), -_volume(p), p.cargo_id))[:degree]
    elif operator == "related_cargo_removal":
        anchor = rng.choice(sorted(placed, key=lambda p: (-_constrained(p), p.cargo_id))[:5])
        removed = [anchor] + sorted(
            [p for p in placed if p.cargo_id != anchor.cargo_id],
            key=lambda p: (abs(_volume(p) - _volume(anchor)), p.cargo_id),
        )[:degree - 1]
    elif operator == "customer_group_removal":
        groups = sorted({_group(p) for p in placed})
        chosen = rng.choice(groups) if groups else None
        removed = [p for p in placed if _group(p) == chosen][:degree]
    elif operator == "cross_container_removal":
        labels = sorted({c.get("label") for c in base.containers})
        chosen_label = rng.choice(labels) if labels else None
        removed = [p for p in placed
                   if any(any(pl.cargo_id == p.cargo_id for pl in c["placements"])
                          for c in base.containers if c.get("label") == chosen_label)][:degree]
    else:
        raise ValueError(f"unknown removal operator: {operator}")
    return removed, {
        "operator": operator,
        "removed": [p.cargo_id for p in removed],
        "degree": degree,
    }


def _repair_key(operator: str, seed: int) -> Callable[[CargoPackage], tuple] | None:
    if operator == "constrained_first":
        return lambda p: (-_constrained(p), -_volume(p), p.cargo_id)
    if operator == "multi_seed_repair":
        import hashlib
        return lambda p: (hashlib.sha256(f"{seed}|{p.cargo_id}".encode()).hexdigest(),)
    return None


def run_alns(
    *,
    packages: list[CargoPackage],
    profile: dict[str, Any],
    container_codes: list[str],
    constraints: dict[str, Any],
    base: Candidate,
    iterations: int = 12,
    removal_degree: int = 6,
    time_budget_s: float = 300.0,
    rng_seed: int = 20261124,
    rows: list[dict] | None = None,
    slots: list | None = None,
    weight_audit: dict | None = None,
) -> tuple[CandidatePool, dict[str, Any]]:
    """Bounded LNS/ALNS.  Returns ALL evaluated candidates in a ranked pool."""
    pool = CandidatePool()
    # Seed pool with the starting solution so the best-so-far is never lost.
    if base.verification is None:
        base.verify(constraints=constraints, stack_trial=True)
    pool.items.append(base)
    rng = random.Random(rng_seed)
    started = time.perf_counter()
    weights = {op: 1.0 for op in REMOVAL_OPERATORS}
    scores = {op: 0.0 for op in REMOVAL_OPERATORS}
    uses = {op: 0 for op in REMOVAL_OPERATORS}
    history: list[dict[str, Any]] = []
    best = base
    accepted = base

    def objective(c: Candidate) -> tuple:
        # Same layered ranking as the unified controller, with a numeric scalar
        # used only for the accept criterion (never for final ranking).
        v = c.verification
        safety = 10000 if (v and (v.hard_error_codes or v.entry_blocked)) else 0
        customer = 1000 if (v and v.customer_error_codes) else 0
        evidence = 10 if (v and v.evidence_codes) else 0
        return safety + customer + evidence + round(c.placed_volume_m3, 4) + c.placed_count / 1000

    for it in range(iterations):
        if (time.perf_counter() - started) >= time_budget_s:
            break
        total = sum(weights.values())
        pick = rng.random() * total
        acc = 0.0
        operator = REMOVAL_OPERATORS[-1]
        for op in REMOVAL_OPERATORS:
            acc += weights[op]
            if pick <= acc:
                operator = op
                break
        removed_packages, removed_info = _select_removal(
            operator, packages, accepted, rng, removal_degree)
        removed_ids = set(removed_info["removed"])
        working = [p for p in packages if p.cargo_id not in removed_ids]
        repair_op = REPAIR_OPERATORS[it % len(REPAIR_OPERATORS)]
        seed = rng.choice((20261103, 20269022, 20284860, 20324455))
        cand, _ = solve_candidate(
            name=f"P4::alns/it{it}/{operator}/{repair_op}",
            method="lns_alns",
            packages=working, profile=profile,
            container_codes=container_codes, slots=slots, rows=rows,
            weight_audit=weight_audit,
            search_seeds=[seed + i for i in range(len(container_codes))],
            order_key=_repair_key(repair_op, seed),
            config={"iteration": it, "removal_operator": operator,
                    "repair_operator": repair_op, "seed": seed,
                    "removed_count": len(removed_ids)},
            trace=[{"type": "destroy", **removed_info},
                   {"type": "repair", "operator": repair_op, "seed": seed}],
        )
        cand.verify(constraints=constraints, stack_trial=True)
        pool.items.append(cand)
        uses[operator] += 1
        delta = objective(cand) - objective(accepted)
        # accept improving moves, or worsening moves with small fixed probability
        accept = delta > 0 or rng.random() < 0.08
        record = {
            "iteration": it, "operator": operator, "repair": repair_op,
            "removed": removed_info["removed"],
            "placed_count": cand.placed_count,
            "volume_m3": cand.placed_volume_m3,
            "physical_ok": cand.verification.physical_safety_ok,
            "customer_ok": cand.verification.customer_rules_ok,
            "delta": round(delta, 4), "accepted": accept,
            "elapsed_seconds": cand.elapsed_seconds,
        }
        history.append(record)
        if accept:
            accepted = cand
            if objective(cand) > objective(best):
                best = cand
            scores[operator] += 2.0 if delta > 0 else 0.5
        else:
            scores[operator] -= 0.1
        if objective(cand) > objective(best) + 1.0:
            pass  # keep exploring; budget bounds the loop
    # adaptive weight update with floor
    for op in REMOVAL_OPERATORS:
        weights[op] = max(0.2, weights[op] * 0.6 + scores[op] / max(1, uses[op]))
    elapsed = time.perf_counter() - started
    return pool, {
        "phase": "P4_LNS_ALNS",
        "iterations": len(history),
        "removal_operators": list(REMOVAL_OPERATORS),
        "repair_operators": list(REPAIR_OPERATORS),
        "removal_degree": removal_degree,
        "rng_seed": rng_seed,
        "history": history,
        "adaptive_weights": {k: round(v, 4) for k, v in weights.items()},
        "operator_uses": uses,
        "best_placed": best.placed_count,
        "elapsed_seconds": round(elapsed, 3),
        "budget": {"time_budget_s": time_budget_s, "iterations": iterations},
        "budget_exhausted": elapsed >= time_budget_s or len(history) >= iterations,
        "stagnation_rule": "accept non-improving with p=0.08; best-so-far preserved",
        "pool_summary": pool.summary(),
        "input_fingerprint": content_hash({
            "packages": sorted(p.cargo_id for p in packages),
            "containers": container_codes, "rng_seed": rng_seed,
            "iterations": iterations, "removal_degree": removal_degree,
        }),
    }
