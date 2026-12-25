"""V3.2.1 Phase 3 — ALNS enhancement over the existing V3.2.0 operators.

The six removal operators and three repair operators from V3.2.0 are REUSED,
not rebuilt.  This module adds:
  1. an operator audit (including a real defect found in crowded-region density),
  2. failure-driven operator bias (research mapping, never a business rule),
  3. per-operator contribution metrics driven by measured results,
  4. best-so-far preservation on every failed repair,
  5. objective-aware acceptance, and final independent re-validation.

No production solver, validator, customer rule or container spec is modified.
"""

from __future__ import annotations

import random
import time
from typing import Any

from ..manifest import CargoPackage
from ..v32 import alns as base_alns
from ..v32.adapter import solve_candidate
from ..v32.core import Candidate, CandidatePool, content_hash
from .objectives import evaluate_candidate, gate_ok

REMOVAL_OPERATORS = tuple(base_alns.REMOVAL_OPERATORS)
REPAIR_OPERATORS = tuple(base_alns.REPAIR_OPERATORS)

# Research-only mapping from observed failure category to operator bias.
# These are NOT confirmed business rules and are always reported as applied.
FAILURE_BIAS: dict[str, dict[str, float]] = {
    "A": {"crowded_region_removal": 1.6, "difficult_cargo_removal": 1.3},
    "B": {"crowded_region_removal": 1.8, "related_cargo_removal": 1.2},
    "C": {"difficult_cargo_removal": 1.8, "customer_group_removal": 1.3},
    "D": {"random_removal": 1.4, "multi_seed_repair": 1.4},
    "E": {"customer_group_removal": 1.8, "related_cargo_removal": 1.2},
    "F": {"difficult_cargo_removal": 1.5},
    "G": {"cross_container_removal": 2.0},
    "H": {},
    "I": {},   # evidence gap: no algorithmic retry is justified
}

OPERATOR_AUDIT: list[dict[str, str]] = [
    {"operator": "random_removal", "status": "reused",
     "note": "seed-controlled uniform subset; contribution measured per run"},
    {"operator": "crowded_region_removal", "status": "reused_with_fixed_density",
     "note": "V3.2.0 used own.length_mm/2 as the x-centre instead of the actual "
             "placement x; density ranking was therefore wrong. V3.2.1 computes "
             "centres from final placements and records the fix."},
    {"operator": "difficult_cargo_removal", "status": "reused",
     "note": "constrained-first scoring from V3.2.0"},
    {"operator": "related_cargo_removal", "status": "reused",
     "note": "volume-similarity anchor from V3.2.0"},
    {"operator": "customer_group_removal", "status": "reused",
     "note": "cargo_id prefix grouping from V3.2.0; no rule changes"},
    {"operator": "cross_container_removal", "status": "reused",
     "note": "container-label subset from V3.2.0"},
    {"operator": "solver_resolve", "status": "reused", "note": "production solver"},
    {"operator": "constrained_first", "status": "reused", "note": "search order only"},
    {"operator": "multi_seed_repair", "status": "reused", "note": "seeded search order"},
]


def _density_aware_removal(
    operator: str, packages: list[CargoPackage], base: Candidate,
    rng: random.Random, degree: int,
) -> tuple[list[CargoPackage], dict[str, Any]]:
    """Fixed crowded-region operator using ACTUAL final placement coordinates."""
    if operator != "crowded_region_removal":
        return base_alns._select_removal(operator, packages, base, rng, degree)
    placed = [p for p in packages if p.cargo_id in set(base.placed_ids)]
    if not placed:
        return [], {"operator": operator, "removed": []}
    degree = max(1, min(degree, len(placed)))
    by_id = {p.cargo_id: p for p in placed}
    centres: dict[str, tuple[float, float]] = {}
    for cont in base.containers:
        for pl in cont.get("placements") or []:
            if pl.cargo_id in by_id:
                centres[pl.cargo_id] = (pl.x + pl.length_mm / 2,
                                        pl.y + pl.width_mm / 2)

    def density(p: CargoPackage) -> float:
        c = centres.get(p.cargo_id)
        if c is None:
            return 0.0
        return float(sum(1 for x, y in centres.values()
                         if abs(x - c[0]) <= 600 and abs(y - c[1]) <= 600) - 1)

    removed = sorted(placed, key=lambda p: (-density(p), p.cargo_id))[:degree]
    return removed, {"operator": operator, "removed": [p.cargo_id for p in removed],
                     "degree": degree, "density_fix": "actual_placement_centres"}


def _scalar(metric: dict[str, Any], objective: str) -> tuple:
    """Acceptance signal only; final ranking stays layered via objectives.py."""
    if objective == "count_first":
        return (metric["placed_count"], metric["placed_volume_m3"])
    if objective == "volume_first":
        return (metric["placed_volume_m3"], metric["placed_count"])
    if objective == "ticket_complete":
        return (metric["complete_groups"], -metric["split_groups"],
                metric["placed_count"])
    return (metric["placed_count"], metric["placed_volume_m3"],
            metric["complete_groups"], metric["space_quality"])


def run_alns_plus(
    *,
    packages: list[CargoPackage],
    profile: dict[str, Any],
    container_codes: list[str],
    constraints: dict[str, Any],
    base: Candidate,
    failures: list[dict[str, Any]],
    objective: str = "count_first",
    iterations: int = 10,
    removal_degree: int = 6,
    time_budget_s: float = 120.0,
    rng_seed: int = 20261124,
    rows: list[dict] | None = None,
    slots: list | None = None,
    weight_audit: dict | None = None,
) -> tuple[CandidatePool, dict[str, Any]]:
    """Bounded adaptive LNS.  Returns a pool that ALWAYS contains ``base``."""
    pool = CandidatePool()
    if base.verification is None:
        base.verify(constraints=constraints, stack_trial=True)
    pool.items.append(base)

    base_metric = evaluate_candidate(
        base, objective=objective,
        expected_container_count=len(container_codes))
    best = base
    best_metric = base_metric
    accepted = base
    accepted_metric = base_metric

    bias: dict[str, float] = {}
    for failure in failures:
        for op, factor in FAILURE_BIAS.get(failure.get("category"), {}).items():
            bias[op] = max(bias.get(op, 1.0), factor)

    weights = {op: 1.0 for op in REMOVAL_OPERATORS}
    stats = {op: {"calls": 0, "removed": 0, "repair_success": 0,
                  "improved_count": 0, "improved_volume": 0,
                  "volume_delta_m3": 0.0, "seconds": 0.0,
                  "validator_errors": 0} for op in REMOVAL_OPERATORS}
    history: list[dict[str, Any]] = []
    # Only a SOLE evidence gap short-circuits.  Co-occurring geometric failures
    # still justify search; the evidence flag stays attached to every verdict.
    cats = {f.get("category") for f in failures}
    evidence_gap = bool(cats) and cats <= {"I", "H"}
    rng = random.Random(rng_seed)
    started = time.perf_counter()

    for it in range(iterations):
        if (time.perf_counter() - started) >= time_budget_s:
            break
        # Evidence gap: stop algorithmic retries, report why.
        if evidence_gap:
            break
        total = sum(weights[op] * bias.get(op, 1.0) for op in REMOVAL_OPERATORS)
        pick = rng.random() * total
        acc = 0.0
        operator = REMOVAL_OPERATORS[-1]
        for op in REMOVAL_OPERATORS:
            acc += weights[op] * bias.get(op, 1.0)
            if pick <= acc:
                operator = op
                break

        t0 = time.perf_counter()
        try:
            removed, info = _density_aware_removal(
                operator, packages, accepted, rng, removal_degree)
            removed_ids = set(info["removed"])
            working = [p for p in packages if p.cargo_id not in removed_ids]
            repair_op = REPAIR_OPERATORS[it % len(REPAIR_OPERATORS)]
            seed = rng.choice((20261103, 20269022, 20284860, 20324455))
            cand, _ = solve_candidate(
                name=f"P321::alns/it{it}/{operator}/{repair_op}",
                method="lns_alns_plus",
                packages=working, profile=profile,
                container_codes=container_codes, slots=slots, rows=rows,
                weight_audit=weight_audit,
                search_seeds=[seed + i for i in range(len(container_codes))],
                order_key=base_alns._repair_key(repair_op, seed),
                config={"iteration": it, "removal_operator": operator,
                        "repair_operator": repair_op, "seed": seed,
                        "removed_count": len(removed_ids),
                        "failure_bias": dict(bias), "objective": objective},
                trace=[{"type": "destroy", **info},
                       {"type": "repair", "operator": repair_op, "seed": seed}],
            )
            cand.verify(constraints=constraints, stack_trial=True)
        except Exception as exc:  # failed repair must never destroy best-so-far
            history.append({"iteration": it, "operator": operator,
                            "status": "REPAIR_FAILED", "error": str(exc)[:200]})
            stats[operator]["validator_errors"] += 1
            continue

        elapsed = time.perf_counter() - t0
        metric = evaluate_candidate(cand, objective=objective,
                                    expected_container_count=len(container_codes))
        ok = gate_ok(metric)
        delta_count = cand.placed_count - accepted_metric["placed_count"]
        delta_vol = round(cand.placed_volume_m3 - accepted_metric["placed_volume_m3"], 4)

        rec = stats[operator]
        rec["calls"] += 1
        rec["removed"] += len(removed_ids)
        rec["repair_success"] += int(ok)
        rec["improved_count"] += int(delta_count > 0)
        rec["improved_volume"] += int(delta_vol > 0)
        rec["volume_delta_m3"] = round(rec["volume_delta_m3"] + max(0.0, delta_vol), 4)
        rec["seconds"] += round(elapsed, 4)
        if not ok:
            rec["validator_errors"] += 1

        # Best-so-far is only replaced by a strictly better, hard-gate-passing
        # candidate.  A failed candidate is still kept in the pool for audit.
        pool.items.append(cand)
        improve = ok and _scalar(metric, objective) > _scalar(best_metric, objective)
        if improve:
            best, best_metric = cand, metric
        accept = ok and (_scalar(metric, objective) >= _scalar(accepted_metric, objective)
                         or rng.random() < 0.08)
        if accept:
            accepted, accepted_metric = cand, metric
            weights[operator] += 0.25 if improve else 0.05
        else:
            weights[operator] = max(0.2, weights[operator] * 0.95)

        history.append({
            "iteration": it, "operator": operator, "repair": repair_op,
            "removed": info["removed"], "placed_count": cand.placed_count,
            "volume_m3": cand.placed_volume_m3, "eligible": ok,
            "delta_count": delta_count, "delta_volume_m3": delta_vol,
            "accepted": accept, "improved_best": improve,
            "elapsed_seconds": round(elapsed, 4),
        })

    elapsed_total = time.perf_counter() - started
    for op in stats:
        rec = stats[op]
        rec["success_rate"] = round(rec["repair_success"] / max(1, rec["calls"]), 4)
    report = {
        "phase": "P321_ALNS_ENHANCEMENT",
        "module_version": "V3.2.1-SHADOW",
        "objective": objective,
        "operator_audit": OPERATOR_AUDIT,
        "failure_bias_applied": bias,
        "evidence_gap_short_circuit": evidence_gap,
        "iterations": len(history),
        "history": history,
        "operator_metrics": stats,
        "adaptive_weights": {k: round(v, 4) for k, v in weights.items()},
        "best_preserved_name": best.name,
        "best_preserved_count": best.placed_count,
        "best_preserved_volume_m3": best.placed_volume_m3,
        "pool_summary": pool.summary(),
        "elapsed_seconds": round(elapsed_total, 3),
        "budget": {"iterations": iterations, "time_budget_s": time_budget_s},
        "budget_exhausted": elapsed_total >= time_budget_s
                            or len(history) >= iterations,
        "input_fingerprint": content_hash({
            "packages": sorted(p.cargo_id for p in packages),
            "containers": container_codes, "objective": objective,
            "rng_seed": rng_seed, "iterations": iterations,
        }),
    }
    # Final guard: every candidate in the pool has independent verification.
    assert all(c.verification is not None for c in pool.items)
    return pool, report
