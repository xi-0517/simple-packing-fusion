"""Phase 1 — Multi-Start Portfolio (search-control only).

Eight deterministic ordering strategies are combined with a bounded seed pool.
None of them changes a customer rule, container dimension or the production
Base.  Every produced candidate goes through the shared independent Validator
via CandidatePool.add().  Time and attempt budgets are hard limits.
"""

from __future__ import annotations

import time
from typing import Any, Callable

from ..manifest import CargoPackage
from .adapter import solve_candidate
from .core import Candidate, CandidatePool, content_hash


def _volume(p: CargoPackage) -> float:
    return (p.length_mm or 0) * (p.width_mm or 0) * (p.height_mm or 0)


def _footprint(p: CargoPackage) -> float:
    return (p.length_mm or 0) * (p.width_mm or 0)


def _mass(p: CargoPackage) -> float:
    return p.planning_mass_kg or p.gross_weight_kg or 0.0


def _constrained_score(p: CargoPackage) -> tuple:
    """More constrained first: no rotation, no stackability, fragile, strict layers."""
    return (
        -int(not p.can_rotate_90),
        -int(not p.stackable),
        -int(p.fragile),
        -int(bool(p.exact_stack_layers)),
        -int(bool(p.p_sales_exact_two_layers)),
        -max(p.length_mm or 0, p.width_mm or 0),
        -_volume(p),
        p.cargo_id,
    )


def _group_key(p: CargoPackage) -> tuple:
    prefix = (p.cargo_id or "").split("-")[0]
    return (prefix, -_volume(p), p.cargo_id)


def _customer_rule_key(p: CargoPackage) -> tuple:
    rules = p.rule_constraints or {}
    return (-len(rules), -int(bool(rules)), _constrained_score(p))


ORDER_STRATEGIES: dict[str, Callable[[CargoPackage], tuple]] = {
    "volume_first": lambda p: (-_volume(p), p.cargo_id),
    "footprint_first": lambda p: (-_footprint(p), p.cargo_id),
    "height_first": lambda p: (-(p.height_mm or 0), p.cargo_id),
    "weight_first": lambda p: (-_mass(p), p.cargo_id),
    "most_constrained_first": _constrained_score,
    "group_aware": _group_key,
    "customer_rule_priority": _customer_rule_key,
}
RANDOM_STRATEGY = "randomized"

DEFAULT_SEED_POOL = (
    20261103,   # production default (must remain reproducible)
    20269022,   # known-good C3 seed from V3.1
    20284860,
    20324455,
    20332374,
    20340293,
    20348212,
)


def _randomized_key(seed: int) -> Callable[[CargoPackage], tuple]:
    """Deterministic seeded ordering — reproducible from (seed, cargo_id)."""
    import hashlib

    def key(p: CargoPackage) -> tuple:
        digest = hashlib.sha256(f"{seed}|{p.cargo_id}".encode("utf-8")).hexdigest()
        return (digest, p.cargo_id)

    return key


def run_portfolio(
    *,
    packages: list[CargoPackage],
    profile: dict[str, Any],
    container_codes: list[str],
    constraints: dict[str, Any],
    strategies: list[str] | None = None,
    seeds: list[int] | None = None,
    max_attempts: int = 16,
    time_budget_s: float = 240.0,
    rows: list[dict] | None = None,
    slots: list | None = None,
    weight_audit: dict | None = None,
) -> tuple[CandidatePool, dict[str, Any]]:
    """Run a bounded portfolio and return a verified, ranked candidate pool."""
    strategies = list(strategies or list(ORDER_STRATEGIES) + [RANDOM_STRATEGY])
    seeds = list(seeds or DEFAULT_SEED_POOL)
    pool = CandidatePool()
    started = time.perf_counter()
    attempts: list[dict[str, Any]] = []
    count = 0
    for strategy in strategies:
        for seed in seeds:
            if count >= max_attempts or (time.perf_counter() - started) >= time_budget_s:
                break
            if strategy == RANDOM_STRATEGY:
                order_key: Callable | None = _randomized_key(seed)
            else:
                order_key = ORDER_STRATEGIES.get(strategy)
                if order_key is None:
                    continue
            # Two mappings are valid search controls:
            #  * offset  — seed+i per slot (diversify all slots)
            #  * targeted— same seed on every slot; required to reproduce the
            #    V3.1 finding where seed 20269022 on C3 yields 80/80 for DEMO2026001.
            # Otherwise the known-good C3 seed is never actually tried on C3.
            slot_mode = "offset"
            if seed in (20269022, 20284860, 20324455):
                slot_mode = "targeted"
            slot_seeds = ([seed] * len(container_codes) if slot_mode == "targeted"
                          else [seed + i for i in range(len(container_codes))])
            cfg = {
                "order_strategy": strategy,
                "seed": seed,
                "slot_seeds": slot_seeds,
                "slot_mode": slot_mode,
                "time_budget_s": time_budget_s,
                "max_attempts": max_attempts,
                "budget_exhausted": False,
            }
            cand, _ = solve_candidate(
                name=f"P1::{strategy}/{seed}",
                method="multi_start_portfolio",
                packages=packages, profile=profile,
                container_codes=container_codes, slots=slots, rows=rows,
                weight_audit=weight_audit,
                search_seeds=slot_seeds,
                order_key=order_key,
                config=cfg,
                trace=[{"type": "order", "strategy": strategy, "seed": seed}],
            )
            pool.add(cand, constraints=constraints, stack_trial=True)
            attempts.append({
                "strategy": strategy, "seed": seed,
                "placed_count": cand.placed_count,
                "volume_m3": cand.placed_volume_m3,
                "physical_ok": cand.verification.physical_safety_ok,
                "customer_ok": cand.verification.customer_rules_ok,
                "evidence_codes": cand.verification.evidence_codes,
                "elapsed_seconds": cand.elapsed_seconds,
            })
            count += 1
        if count >= max_attempts or (time.perf_counter() - started) >= time_budget_s:
            break
    elapsed = time.perf_counter() - started
    contribution: dict[str, dict[str, Any]] = {}
    for a in attempts:
        s = a["strategy"]
        rec = contribution.setdefault(s, {"attempts": 0, "best_placed": 0,
                                          "best_volume": 0.0})
        rec["attempts"] += 1
        rec["best_placed"] = max(rec["best_placed"], a["placed_count"])
        rec["best_volume"] = max(rec["best_volume"], a["volume_m3"])
    report = {
        "phase": "P1_MULTI_START_PORTFOLIO",
        "strategies": strategies,
        "seed_pool": seeds,
        "attempts": attempts,
        "contribution": contribution,
        "elapsed_seconds": round(elapsed, 3),
        "attempt_count": count,
        "budget": {"max_attempts": max_attempts, "time_budget_s": time_budget_s},
        "budget_exhausted": count >= max_attempts or elapsed >= time_budget_s,
        "pool_summary": pool.summary(),
        "input_fingerprint": content_hash({
            "packages": sorted(p.cargo_id for p in packages),
            "containers": container_codes,
            "strategies": strategies, "seeds": seeds,
        }),
    }
    return pool, report
