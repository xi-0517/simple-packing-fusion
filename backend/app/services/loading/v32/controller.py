"""Unified search controller — V3.2.

Search Controller → strategies → existing Solver → Candidate Pool →
independent Validator → layered ranking → formal Plan construction interface.

The controller NEVER writes to production Base, customer rules, container
presets or saved plans.  It only returns verified candidates + a shadow plan
projection.  The formal build_plan()/export chain remains the single data
source and must be invoked separately by an authorised caller.
"""

from __future__ import annotations

import time
from typing import Any

from ..manifest import CargoPackage
from .adapter import constraints_from_profile, solve_candidate
from .core import Candidate, CandidatePool, content_hash
from . import alns, beam, portfolio, space


def run_controller(
    *,
    packages: list[CargoPackage],
    profile: dict[str, Any],
    container_codes: list[str],
    rows: list[dict] | None = None,
    slots: list | None = None,
    weight_audit: dict | None = None,
    phases: list[str] | None = None,
    portfolio_budget: dict[str, Any] | None = None,
    beam_budget: dict[str, Any] | None = None,
    alns_budget: dict[str, Any] | None = None,
    space_probe: bool = True,
) -> dict[str, Any]:
    """Run selected phases under identical inputs and return layered ranking."""
    started = time.perf_counter()
    phases = list(phases or ["base", "portfolio", "beam", "alns"])
    constraints = constraints_from_profile(profile)
    pool = CandidatePool()
    phase_reports: dict[str, Any] = {}

    # BASE: production default, must remain byte-identical behaviour.
    base, _ = solve_candidate(
        name="BASE::production", method="production_base",
        packages=packages, profile=profile, container_codes=container_codes,
        rows=rows, slots=slots, weight_audit=weight_audit,
        config={"phase": "base", "search_seeds": None},
    )
    pool.add(base, constraints=constraints, stack_trial=True)
    phase_reports["base"] = {
        "placed_count": base.placed_count,
        "volume_m3": base.placed_volume_m3,
        "elapsed_seconds": base.elapsed_seconds,
        "evidence_codes": base.verification.evidence_codes,
    }

    if "portfolio" in phases:
        p_pool, p_report = portfolio.run_portfolio(
            packages=packages, profile=profile,
            container_codes=container_codes, constraints=constraints,
            rows=rows, slots=slots, weight_audit=weight_audit,
            **(portfolio_budget or {}),
        )
        pool.items.extend(p_pool.items)
        phase_reports["portfolio"] = p_report

    if "beam" in phases:
        b_pool, b_report = beam.run_beam(
            packages=packages, profile=profile,
            container_codes=container_codes, constraints=constraints,
            rows=rows, slots=slots, weight_audit=weight_audit,
            **(beam_budget or {}),
        )
        pool.items.extend(b_pool.items)
        phase_reports["beam"] = b_report

    if "alns" in phases:
        best_for_alns = pool.best_eligible() or base
        a_pool, a_report = alns.run_alns(
            packages=packages, profile=profile,
            container_codes=container_codes, constraints=constraints,
            base=best_for_alns, rows=rows, slots=slots,
            weight_audit=weight_audit, **(alns_budget or {}),
        )
        pool.items.extend(a_pool.items)
        phase_reports["alns"] = a_report

    ranked = pool.ranked()
    best = ranked[0] if ranked else None
    best_eligible = pool.best_eligible()

    # Space quality for the top candidates (detection only, never a hard gate).
    if space_probe and best:
        for cand in ranked[:3]:
            scores = []
            for c in cand.containers:
                analysis = space.analyze_space(c["placements"], c["profile"],
                                               require_900_square=True)
                frag = analysis["fragmentation_3d"]
                scores.append(1.0 - frag["fragmentation_index"])
            cand.space_quality = round(sum(scores) / max(1, len(scores)), 4)
            cand.verification.per_container_space = [
                space.analyze_space(c["placements"], c["profile"],
                                    require_900_square=True)
                for c in cand.containers
            ] if cand.verification else None
        # Re-sort after attaching layer-5 metric.
        ranked = pool.ranked()
        best = ranked[0] if ranked else None
        best_eligible = pool.best_eligible()

    elapsed = time.perf_counter() - started
    return {
        "module_version": "V3.2.0",
        "mode": "SHADOW_ONLY",
        "input_fingerprint": content_hash({
            "cargo_ids": sorted(p.cargo_id for p in packages),
            "container_codes": container_codes,
            "profile_sha": content_hash(profile),
            "rows": content_hash(rows or []),
        }),
        "constraints_fingerprint": content_hash(constraints),
        "phases": phases,
        "phase_reports": phase_reports,
        "pool_summary": pool.summary(),
        "ranking_layers": [
            "L1 physical safety hard constraints + door path",
            "L2 customer original rules",
            "L3 evidence sufficiency",
            "L4 placed volume then placed count",
            "L5 space quality",
            "L6 deterministic layout fingerprint then config hash (time is reported, not a tiebreaker)",
        ],
        "leaderboard": [{
            "name": c.name, "method": c.method,
            "placed_count": c.placed_count,
            "volume_m3": c.placed_volume_m3,
            "completeness": c.completeness,
            "space_quality": c.space_quality,
            "verification": c.verification.to_dict() if c.verification else None,
            "elapsed_seconds": c.elapsed_seconds,
            "fingerprint": c.fingerprint,
        } for c in ranked[:12]],
        "best": best.to_dict(include_placements=False) if best else None,
        "best_eligible": best_eligible.to_dict(include_placements=False)
        if best_eligible else None,
        "best_full": best.to_dict(include_placements=True) if best else None,
        "base": base.to_dict(include_placements=False),
        "elapsed_seconds": round(elapsed, 3),
        "production_behavior_changed": False,
        "delivery_eligible": bool(best and best.verification
                                  and best.verification.delivery_eligible),
        "warning": (
            "本控制器只产出影子候选与证据；不替代正式 build_plan / plan_hash / "
            "导出门禁。CONDITIONAL 不等于 PASS；STACK_DATA_MISSING 属源单证据问题，"
            "任何搜索提升都不自动消除。"
        ),
    }
