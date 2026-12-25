"""V4.7 · Hybrid Solver orchestrator and 5-strategy benchmark.

Architecture:
  Rule Center -> Hybrid Orchestrator -> 2D Seed -> 3D Destroy & Repair
  -> Candidate Pool -> Pareto Evaluator -> Solver Adapter
  -> Canonical Plan contract -> authoritative Validator

This module is additive and read-only with respect to the formal V351 path:
``is_authoritative_plan=False`` on every result.  It never replaces
``n_layer.py``, ``validator.py`` or Canonical Plan core.
"""
from __future__ import annotations

import random
import time
from typing import Any

from app.services.loading.container_specs import get_profile
from experiments.solver3d.constraints import box_from_package
from experiments.solver3d.models import CandidateSolution, Placement3D, SearchConfig
from experiments.solver3d.solver import _run_attempt, SOLVER3D_VERSION
from .candidate_pool import CandidatePool, candidate_id
from .operators import (
    DESTROY_OPERATORS, OperatorStats, _rebuild_state, blocker_removal,
    region_destroy, repair, stack_removal,
)
from .pareto import layered_rank
from .task_guard import check_cancelled
from app.services.rule_center.preferences import (
    PREFERENCE_RANKING_VERSION, preference_cost, preference_rules_from_compile,
)
from .seed_adapter import HYBRID_VERSION, normalize_rows, seed_from_2d, to_production_packages
from .shared_validation import (
    build_search_config, build_shared_constraints, derived_profile_from_constraints,
    evaluate_candidate, make_shared_validator, shared_validator_identity,
)

STRATEGIES = (
    "2d_baseline", "3d_ems", "3d_ep", "hybrid_add_only", "hybrid_destroy_repair",
    "hybrid_lns",
)


def load_rules(db: Any, ruleset_id: str | None,
               version: int | None = None) -> dict[str, Any] | None:
    """Single rule entry: read the Rule Center's compiled output.

    REVIEW / UNSUPPORTED rules are never placed in active_rule_ids; a disabled
    ruleset emits no solver_options / validator_constraints.
    """
    if not ruleset_id:
        return None
    from app.services.rule_center import service as rc

    loaded = rc.load_compiled_ruleset(db, ruleset_id, version=version)
    comp = loaded["compile"]
    keys_solver = sorted({k for st in comp["rule_statuses"]
                          for k in (st.get("execution_evidence") or {}).get("solver_options_keys", [])})
    keys_validator = sorted({k for st in comp["rule_statuses"]
                             for k in (st.get("execution_evidence") or {}).get("validator_constraints_keys", [])})
    return {
        "ruleset_id": loaded["ruleset_id"],
        "name": loaded["name"],
        "customer_name": loaded["customer_name"],
        "enabled": loaded["enabled"],
        "current_version": loaded["current_version"],
        "selected_version": loaded["selected_version"],
        "content_hash": loaded["content_hash"],
        "active_rule_ids": list(comp["active_rule_ids"]),
        "review_rule_ids": list(comp["review_rule_ids"]),
        "unsupported_rule_ids": list(comp["unsupported_rule_ids"]),
        "disabled_rule_ids": list(comp["disabled_rule_ids"]),
        "rule_statuses": list(comp["rule_statuses"]),
        "solver_options": dict(comp["solver_options"]),
        "validator_constraints": dict(comp["validator_constraints"]),
        "execution_evidence": {
            "passed_to_solver": bool(loaded["enabled"] and comp["active_rule_ids"]),
            "active_rule_ids": list(comp["active_rule_ids"]),
            "solver_options_keys": keys_solver,
            "validator_constraints_keys": keys_validator,
            "review_rules_withheld": list(comp["review_rule_ids"]),
            "unsupported_rules_withheld": list(comp["unsupported_rule_ids"]),
            "note": (
                "仅 ACTIVE 规则进入编译输入；REVIEW/UNSUPPORTED 不下发；"
                "PREFERENCE 规则经 solver_options['preference_rules'] 进入 Hybrid 候选评分（P2.5），"
                "不覆盖 HARD 或 Validator 裁决。"
            ),
        },
    }


def _make_pool(rows: list[dict[str, Any]], *, top_k: int,
               preference_rules: list[dict[str, Any]] | None = None,
               profile: Any = None) -> CandidatePool:
    return CandidatePool(
        top_k=top_k,
        priority_by_id={str(r["cargo_id"]): int(r.get("priority") or 0) for r in rows},
        preference_rules=preference_rules,
        rows_by_id={str(r["cargo_id"]): r for r in rows},
        profile=profile,
    )


def seed_options(budget_s: float) -> dict[str, Any]:
    """2D search controls bounded by the shared wall-clock budget.

    These are SEARCH controls only: they never change a customer rule, cabinet
    spec or Validator constraint.  ``search_restarts`` is the only known
    unbounded 2D hot spot, so it is scaled down with the budget.
    """
    b = max(0.2, float(budget_s))
    # Final-closeout fairness fix: the previous controls let the 2D seed run
    # 2.3-4.8s under a declared 2.0s shared budget.  All of these are SEARCH
    # controls only; the 800-restart hot spot is disabled because it adds no
    # item while consuming most of the wall clock.
    cap = round(min(1.0, max(0.15, b * 0.25)), 3)
    return {
        "shadow": {"enabled": False},
        "time_budget_seconds": cap,
        "alns_seconds": cap,
        "alns_iterations": max(2, int(min(8, b * 3))),
        "search_restarts": 0,
    }


def _seed_2d(rows: list[dict[str, Any]], profile: Any, container_code: str,
             constraints: dict[str, Any], validator_fn: Any,
             *, options: dict[str, Any] | None = None,
             rules: dict[str, Any] | None = None) -> Any:
    from app.services.simple_packing.full_load import solve_full_load

    opts = dict(options or seed_options(2.0))
    # ACTIVE Rule Center compiled inputs reach the 2D seed through a read-only
    # derived profile; no customer rule file or protected core is written.
    derived = derived_profile_from_constraints(constraints) if (
        rules and rules.get("active_rule_ids")) else None
    profile_id = "generic"
    db_profiles = None
    if derived is not None:
        profile_id = "db:" + derived["profile_id"]
        db_profiles = [derived]
        opts["prefer_same_container_same_name"] = bool(
            (rules or {}).get("solver_options", {}).get("prefer_same_container_same_name", True))
    t0 = time.monotonic()
    out = solve_full_load(rows, profile_id=profile_id,
                          container_codes=[container_code], options=opts,
                          db_profiles=db_profiles)
    elapsed = time.monotonic() - t0
    if out.get("stopped"):
        raise ValueError(f"2D seed stopped: {out.get('reason')}")
    seed = seed_from_2d(rows, out, profile, slot=0, container_code=container_code,
                        constraints=constraints, seed_elapsed_s=elapsed)
    from .stack_semantics import get_policy
    from .seed_adapter import strict_filter_seed
    strict_filter_seed(seed, get_policy((options or {}).get("stack_policy")))
    evaluate_candidate(seed.baseline_candidate, seed.packages, profile, validator_fn)
    return seed


def _run_add_only(seed: Any, profile: Any, config: SearchConfig,
                  constraints: dict[str, Any], validator_fn: Any,
                  stats: OperatorStats, deadline: float) -> CandidateSolution:
    strategy = "hybrid_add_only"
    state = _rebuild_state(seed.placements, seed.boxes, profile, config, strategy)
    to_insert = [seed.boxes[str(u["cargo_id"])] for u in seed.unplaced
                 if str(u.get("cargo_id")) in seed.boxes]
    new_unplaced = repair(state, seed.boxes, to_insert, profile, config, stats,
                          deadline, order_variant="volume_desc", seed=config.seed)
    cand = CandidateSolution(
        strategy=strategy, seed=config.seed, order_variant="add_only",
        placements=list(state.placements), unplaced=new_unplaced,
        elapsed_s=max(0.0, time.monotonic() - (deadline - config.time_limit_s)),
        nodes=stats.nodes, anchors_generated=stats.anchors_generated,
        search_meta={"operators": stats.as_dict(), "seed_2d_result_id": seed.metadata.get("2d_result_id")},
    )
    return evaluate_candidate(cand, seed.packages, profile, validator_fn)


def _run_destroy_repair(seed: Any, add_only: CandidateSolution,
                        profile: Any, config: SearchConfig,
                        constraints: dict[str, Any], validator_fn: Any,
                        stats: OperatorStats, deadline: float,
                        preference_context: dict[str, Any] | None = None) -> list[CandidateSolution]:
    produced = [add_only]
    current = add_only
    rng = random.Random(config.seed)
    n_total = len(seed.rows)
    while time.monotonic() < deadline and stats.iterations < max(4, int(config.max_attempts) * 3):
        check_cancelled()
        stats.iterations += 1
        op = DESTROY_OPERATORS[(stats.iterations - 1) % len(DESTROY_OPERATORS)]
        max_remove = 1 + (stats.iterations % 3)
        variant = "original" if stats.iterations % 3 == 0 else "volume_desc"
        st = _rebuild_state([Placement3D(**p.to_dict()) for p in current.placements],
                            seed.boxes, profile, config, "hybrid_destroy_repair")
        if op == "blocker_removal":
            kept, removed = blocker_removal(st.placements, list(current.unplaced), seed.boxes,
                                            profile, config, "hybrid_destroy_repair",
                                            rng, max_remove, stats)
        elif op == "stack_removal":
            kept, removed = stack_removal(st.placements, list(current.unplaced), seed.boxes,
                                          profile, config, "hybrid_destroy_repair",
                                          rng, max_remove, stats)
        else:
            kept, removed = region_destroy(st.placements, list(current.unplaced), seed.boxes,
                                           profile, config, "hybrid_destroy_repair",
                                           rng, max_remove, stats)
        if not removed:
            continue
        stats.operator_sequence.append(op)
        rebuilt = _rebuild_state(kept, seed.boxes, profile, config, "hybrid_destroy_repair")
        to_insert = [seed.boxes.get(p.cargo_id) or next(
            (b for b in seed.boxes.values() if b.cargo_id == p.cargo_id), None)
            for p in removed]
        to_insert = [b for b in to_insert if b is not None]
        to_insert += [seed.boxes[str(u["cargo_id"])] for u in current.unplaced
                      if str(u.get("cargo_id")) in seed.boxes]
        before_ids = {p.cargo_id for p in current.placements}
        new_unplaced = repair(rebuilt, seed.boxes, to_insert, profile, config, stats,
                              deadline, order_variant=variant, seed=config.seed + stats.iterations)
        cand = CandidateSolution(
            strategy="hybrid_destroy_repair", seed=config.seed,
            order_variant=f"{op}:{variant}",
            placements=list(rebuilt.placements), unplaced=new_unplaced,
            elapsed_s=max(0.0, time.monotonic() - (deadline - config.time_limit_s)),
            nodes=stats.nodes, anchors_generated=stats.anchors_generated,
            search_meta={"operators": stats.as_dict(), "destroy_operator": op,
                         "seed_2d_result_id": seed.metadata.get("2d_result_id")},
        )
        evaluate_candidate(cand, seed.packages, profile, validator_fn)
        produced.append(cand)
        pref_ctx = preference_context or {}
        rank_kwargs = {
            "preference_rules": pref_ctx.get("preference_rules"),
            "rows_by_id": pref_ctx.get("rows_by_id"),
            "profile": pref_ctx.get("profile"),
        }
        rank_new = layered_rank(cand, {str(r["cargo_id"]): int(r.get("priority") or 0) for r in seed.rows}, **rank_kwargs)
        rank_cur = layered_rank(current, {str(r["cargo_id"]): int(r.get("priority") or 0) for r in seed.rows}, **rank_kwargs)
        if rank_new <= rank_cur:
            stats.moves_accepted += 1
            stats.items_relocated += sum(1 for p in cand.placements
                                         if p.cargo_id in before_ids and any(
                                             q.cargo_id == p.cargo_id and
                                             (round(q.x, 1), round(q.y, 1), round(q.z, 1), q.rotated) !=
                                             (round(p.x, 1), round(p.y, 1), round(p.z, 1), p.rotated)
                                             for q in current.placements))
            # Count reinserted previously-unplaced items.
            stats.items_inserted += len(current.unplaced) - len(cand.unplaced)
            current = cand
        else:
            stats.moves_rejected += 1
    return produced


def solve_hybrid(
    packages: list[dict[str, Any]],
    *,
    container_code: str = "40GP",
    strategy: str = "hybrid_destroy_repair",
    rules: dict[str, Any] | None = None,
    budget_s: float = 2.0,
    top_k: int = 5,
    seed: int = 1,
    max_attempts: int = 8,
    max_nodes: int = 4000,
    options: dict[str, Any] | None = None,
    progress_cb: Any = None,
) -> dict[str, Any]:
    """Run one strategy on canonical rows with the shared Validator config."""
    if strategy not in STRATEGIES:
        raise ValueError(f"unknown hybrid strategy: {strategy}")
    rows = normalize_rows(packages)
    if not rows:
        raise ValueError("packages must not be empty")
    def _progress(phase: str, **details: Any) -> None:
        if progress_cb is not None:
            progress_cb(phase, details)
    _progress("validate_input", package_count=len(rows), strategy=strategy,
              container_code=container_code, budget_s=budget_s)
    check_cancelled()
    profile = get_profile(container_code)
    comp = rules or {}
    constraints = build_shared_constraints(None, comp)
    from .stack_semantics import get_policy
    opts_in = dict(options or {})
    policy = get_policy(opts_in.get("stack_policy"))
    opts_in["stack_policy"] = policy.mode
    raw_validator_fn = make_shared_validator(constraints, stack_trial=policy.stack_trial)
    val_clock = {"s": 0.0, "calls": 0}

    def _timed_validator(*args: Any, **kwargs: Any) -> Any:
        v0 = time.monotonic()
        try:
            return raw_validator_fn(*args, **kwargs)
        finally:
            val_clock["s"] += time.monotonic() - v0
            val_clock["calls"] += 1

    for attr in ("fingerprint", "shared_constraints", "stack_trial"):
        setattr(_timed_validator, attr, getattr(raw_validator_fn, attr))
    validator_fn = _timed_validator

    # V5.1.1 TD10: single monotonic clock, strict end-to-end wall-clock cap.
    # Reserve time for nested-search deadline granularity, final candidate
    # validation and result serialization so the FULL solve_hybrid call stays
    # within budget_s (never widened to budget_s + 1.5).
    t0 = time.monotonic()
    hard_deadline = t0 + max(0.2, float(budget_s))
    reserve = min(0.35, max(0.12, 0.10 * max(0.2, float(budget_s))))
    search_deadline = hard_deadline - reserve
    search_cfg = build_search_config(
        constraints, stack_policy=policy.mode, strategy="ems", seed=seed,
        time_limit_s=max(0.2, search_deadline - t0),
        max_attempts=max_attempts, top_k=top_k, max_nodes=max_nodes,
    )
    pref_rules = preference_rules_from_compile(comp)
    rows_by_id = {str(r["cargo_id"]): r for r in rows}
    pref_ctx = {"preference_rules": pref_rules, "rows_by_id": rows_by_id, "profile": profile}
    pool = _make_pool(rows, top_k=top_k, preference_rules=pref_rules, profile=profile)
    deadline = search_deadline
    t_search_start = t0
    stats = OperatorStats()
    produced: list[CandidateSolution] = []
    seed_info: dict[str, Any] = {}
    lns_meta: dict[str, Any] | None = None
    _progress("search_init", strategy=strategy, budget_s=budget_s,
              stack_policy=policy.mode)

    if strategy == "2d_baseline":
        seed_state = _seed_2d(rows, profile, container_code, constraints, validator_fn,
                              options={**seed_options(budget_s), **opts_in}, rules=comp)
        base = seed_state.baseline_candidate
        pool.add(base, protected=True, strategy=strategy)
        produced = [base]
        seed_info = {"strategy": "2d_baseline", "elapsed_s": round(seed_state.seed_elapsed_s, 4),
                     "result_id": seed_state.metadata.get("2d_result_id")}
    elif strategy in ("3d_ems", "3d_ep"):
        pkgs = to_production_packages(rows, constraints=constraints)
        cfg = build_search_config(
            constraints, stack_policy=policy.mode,
            strategy="ems" if strategy == "3d_ems" else "extreme_points",
            seed=seed, time_limit_s=max(0.2, float(budget_s)),
            max_attempts=max_attempts, top_k=top_k, max_nodes=max_nodes,
        )
        boxes = [box_from_package(p) for p in pkgs]
        res = _run_attempt(boxes, profile, cfg, cfg.strategy, "volume_desc", seed,
                           deadline=deadline)
        cand, _ = res
        evaluate_candidate(cand, pkgs, profile, validator_fn)
        produced = [cand]
        pool.add(cand, strategy=strategy)
        seed_info = {"strategy": "no_2d_seed", "elapsed_s": 0.0}
    elif strategy == "hybrid_lns":
        from .lns import (
            FUSION_VERSION, build_seed_pool, cargo_rows_fingerprint,
            lns_optimize, layout_fingerprint,
        )
        seed_budget = min(2.0, max(0.2, float(budget_s) * 0.25))
        seed_states, seed_cands = build_seed_pool(
            rows, profile, container_code, constraints, validator_fn,
            budget_s=seed_budget, rules=comp, variants=3, seed=seed,
            stack_policy=policy.mode)
        seed_state = seed_states[0]
        for idx, cand in enumerate(seed_cands):
            pool.add(cand, strategy="2d_seed", protected=(idx == 0))
        seed_info = {"strategy": "2d_seed_pool", "variants": len(seed_cands),
                     "elapsed_s": round(sum(float(c.elapsed_s) for c in seed_cands), 4),
                     "result_id": seed_state.metadata.get("2d_result_id")}
        remaining = max(0.05, search_deadline - time.monotonic())
        cfg = build_search_config(
            constraints, stack_policy=policy.mode, strategy="ems", seed=seed,
            time_limit_s=remaining,
            max_attempts=max_attempts, top_k=top_k, max_nodes=0,
        )
        stats.seed_pool_variants = len(seed_cands)
        history = lns_optimize(
            seed_state, pool, profile, cfg, constraints, validator_fn,
            stats, search_deadline, seed=seed, max_iterations=80,
            preference_context=pref_ctx)
        for c in pool.all:
            if c.search_meta.get("budget_s") is not None:
                c.search_meta["remaining_search_budget_s"] = c.search_meta["budget_s"]
            c.search_meta.setdefault("input_rows_fingerprint", cargo_rows_fingerprint(rows))
            c.search_meta.setdefault("constraints_fingerprint",
                                     getattr(validator_fn, "fingerprint", ""))
            c.search_meta["budget_s"] = round(float(budget_s), 4)
        produced = pool.all
        lns_meta = {
            "fusion_version": FUSION_VERSION,
            "input_rows_fingerprint": cargo_rows_fingerprint(rows),
            "constraints_fingerprint": getattr(validator_fn, "fingerprint", ""),
            "budget_s": round(float(budget_s), 4),
            "seed_pool_variants": len(seed_cands),
            "history": history,
            "best_layout_fingerprint": layout_fingerprint(pool.ranked()[0]) if pool.all else None,
        }
    else:
        seed_budget = min(2.0, max(0.2, float(budget_s) * 0.25))
        seed_state = _seed_2d(rows, profile, container_code, constraints, validator_fn,
                              options={**seed_options(seed_budget), **opts_in}, rules=comp)
        pool.add(seed_state.baseline_candidate, protected=True, strategy="2d_seed")
        seed_info = {"strategy": "2d_seed", "elapsed_s": round(seed_state.seed_elapsed_s, 4),
                     "result_id": seed_state.metadata.get("2d_result_id")}
        # Each 3D strategy (pure 3D, Add-only, Destroy & Repair) receives the
        # SAME 3D search budget.  The 2D seed is a shared prerequisite and is
        # reported separately in seed.elapsed_s, so total elapsed is honest.
        remaining = max(0.05, search_deadline - time.monotonic())
        cfg = build_search_config(
            constraints, stack_policy=policy.mode, strategy="ems", seed=seed,
            time_limit_s=remaining,
            max_attempts=max_attempts, top_k=top_k, max_nodes=max_nodes,
        )
        repair_deadline = search_deadline
        add_only = _run_add_only(seed_state, profile, cfg, constraints, validator_fn, stats, repair_deadline)
        pool.add(add_only, strategy="hybrid_add_only")
        produced.append(add_only)
        if strategy == "hybrid_destroy_repair":
            dr = _run_destroy_repair(seed_state, add_only, profile, cfg, constraints,
                                     validator_fn, stats, repair_deadline,
                                     preference_context=pref_ctx)
            for c in dr:
                pool.add(c, strategy=strategy)
            produced.extend(dr[1:])

    t_search_end = time.monotonic()
    search_elapsed_s = t_search_end - t_search_start
    # Uniform candidate contract (§6.1): every strategy's candidate records the
    # input rows fingerprint, shared constraints fingerprint, total budget and
    # layout fingerprint, not just the hybrid_lns branch.
    from .lns import cargo_rows_fingerprint, layout_fingerprint
    from .stack_semantics import candidate_evidence_status, evidence_profile

    rows_fp = cargo_rows_fingerprint(rows)
    cons_fp = getattr(validator_fn, "fingerprint", "")
    evidence_boxes = {
        p.cargo_id: p for p in to_production_packages(rows, constraints=constraints)
    }
    for idx, c in enumerate(pool.all):
        if idx % 5 == 0:
            check_cancelled()
            _progress("validating_candidates", candidate_count=idx + 1,
                      total_candidates=len(pool.all))
        c.search_meta.setdefault("input_rows_fingerprint", rows_fp)
        c.search_meta.setdefault("constraints_fingerprint", cons_fp)
        c.search_meta.setdefault("budget_s", round(float(budget_s), 4))
        c.search_meta.setdefault("layout_fingerprint", layout_fingerprint(c))
        ev = candidate_evidence_status(c.placements, evidence_boxes, policy)
        c.search_meta["business_evidence_status"] = ev["business_evidence_status"]
        c.search_meta["stack_policy"] = policy.mode
        c.search_meta["unverified_support_ids"] = ev["unverified_support_ids"]
        # TD9: geometric success alone never grants formal delivery eligibility.
        if isinstance(c.validator, dict) and ev["business_evidence_status"] != "VERIFIED_EVIDENCE":
            c.validator["delivery_eligible"] = False

    elapsed = time.monotonic() - t0
    validation_time_s = val_clock["s"]
    validation_calls = val_clock["calls"]
    check_cancelled()
    _progress("ranking", candidate_count=len(pool.all),
              validation_calls=validation_calls)
    ranked = pool.ranked()
    best = ranked[0] if ranked else None
    preference_evidence: dict[str, Any] = {
        "ranking_version": PREFERENCE_RANKING_VERSION,
        "active_rules": pref_rules,
        "layer": "P2.5 (after P0 hard legality and P1 placed count/priority)",
        "scope": "SELECTION_PREFERENCE_ONLY",
        "authority_note": "偏好只影响合法候选的选择，不能覆盖 HARD 规则或 Validator 裁决。",
    }
    if pref_rules:
        plain_rank = sorted(pool.all, key=lambda c: layered_rank(
            c, {str(r["cargo_id"]): int(r.get("priority") or 0) for r in rows}))
        plain_best = plain_rank[0] if plain_rank else None
        baseline_id = candidate_id(plain_best) if plain_best else None
        chosen_id = candidate_id(best) if best else None
        _, best_details = (preference_cost(best, pref_rules, rows_by_id, profile)
                           if best else (0.0, []))
        preference_evidence.update({
            "baseline_top1_candidate_id": baseline_id,
            "preference_top1_candidate_id": chosen_id,
            "changed_top1": bool(baseline_id and chosen_id and baseline_id != chosen_id),
            "best_candidate_rule_evaluation": best_details,
            "evaluated_candidate_count": len(ranked),
        })
    best_v = (best.validator or {}) if best else {}
    best_m = (best.metrics or {}) if best else {}
    summary = {
        "placed": best.placed_count if best else 0,
        "total": len(rows),
        "completion_rate": round((best.placed_count if best else 0) / max(1, len(rows)), 4),
        "unplaced_codes": sorted({str(u.get("code")) for u in ((best.unplaced if best else []) or []) if u.get("code")}),
        "floor_utilization": best_m.get("floor_utilization"),
        "volume_utilization": best_m.get("volume_utilization"),
        "total_mass_kg": best_m.get("total_mass_kg"),
        "payload_within_limit": best_m.get("payload_within_limit"),
        "weight_distribution": best_m.get("weight_distribution"),
        "max_height_mm": best_m.get("max_height_mm"),
        "stack_layers": best_m.get("stack_layers"),
        "validator_status": best_v.get("status"),
        "validator_passed": best_v.get("passed"),
        "hard_error_codes": best_v.get("hard_error_codes"),
        "customer_error_codes": best_v.get("customer_error_codes"),
        "evidence_codes": best_v.get("evidence_codes"),
        "fill_codes": best_v.get("fill_codes"),
        "delivery_eligible": best_v.get("delivery_eligible"),
        "stack_policy": policy.mode,
        "input_evidence_profile": evidence_profile(rows),
        "business_evidence_status": (best.search_meta.get("business_evidence_status")
                                     if best else None),
        "legal_candidate_count": len(pool.all),
        "elapsed_s": round(elapsed, 4),
        "search_budget_s": round(float(budget_s), 4),
        "search_elapsed_s": round(search_elapsed_s, 4),
        "validation_time_s": round(validation_time_s, 4),
        "serialization_time_s": None,
        "end_to_end_wall_clock_s": None,
    }
    best_dict = (dict(best.to_dict(include_placements=False), candidate_id=candidate_id(best))
                 if best else None)
    pool_dict = pool.to_dict(include_placements=False)
    serialization_time_s = time.monotonic() - t_search_end
    end_to_end_wall_clock_s = time.monotonic() - t0
    summary["serialization_time_s"] = round(serialization_time_s, 4)
    summary["end_to_end_wall_clock_s"] = round(end_to_end_wall_clock_s, 4)
    return {
        "module": "simple_packing_hybrid",
        "hybrid_version": HYBRID_VERSION,
        "solver3d_version": SOLVER3D_VERSION,
        "strategy": strategy,
        "container_code": container_code,
        "package_count": len(rows),
        "budget_s": round(float(budget_s), 4),
        "elapsed_s": round(elapsed, 4),
        "search_budget_s": round(float(budget_s), 4),
        "search_elapsed_s": round(search_elapsed_s, 4),
        "validation_time_s": round(validation_time_s, 4),
        "validation_calls": validation_calls,
        "serialization_time_s": round(serialization_time_s, 4),
        "end_to_end_wall_clock_s": round(end_to_end_wall_clock_s, 4),
        "strict_budget_respected": end_to_end_wall_clock_s <= float(budget_s),
        "stack_policy": policy.mode,
        "seed": seed_info,
        "ruleset": rules,
        "validator_identity": shared_validator_identity(validator_fn),
        "search_config": search_cfg.public_dict(),
        "operation_stats": stats.as_dict(),
        "summary": summary,
        "best": best_dict,
        "candidate_pool": pool_dict,
        "preference_evidence": preference_evidence,
        "fusion_meta": lns_meta,
        "is_authoritative_plan": False,
        "authority_note": "Hybrid Solver 只产出候选；合法性由生产 Validator 裁决，正式方案仍走 V351 生命周期。",
        "_produced": produced,
    }


def _as_row(result: dict[str, Any]) -> dict[str, Any]:
    """Compact benchmark row from a solve_hybrid result."""
    out = {k: v for k, v in result.items() if k != "_produced"}
    best = out.get("best") or {}
    v = best.get("validator") or {}
    m = best.get("metrics") or {}
    out["summary"] = {
        "placed": best.get("placed_count", 0),
        "total": result["package_count"],
        "completion_rate": round(best.get("placed_count", 0) / max(1, result["package_count"]), 4),
        "unplaced_codes": sorted({str(u.get("code")) for u in (best.get("unplaced") or []) if u.get("code")}),
        "floor_utilization": m.get("floor_utilization"),
        "volume_utilization": m.get("volume_utilization"),
        "total_mass_kg": m.get("total_mass_kg"),
        "payload_within_limit": m.get("payload_within_limit"),
        "weight_distribution": m.get("weight_distribution"),
        "max_height_mm": m.get("max_height_mm"),
        "stack_layers": m.get("stack_layers"),
        "validator_status": v.get("status"),
        "validator_passed": v.get("passed"),
        "hard_error_codes": v.get("hard_error_codes"),
        "customer_error_codes": v.get("customer_error_codes"),
        "evidence_codes": v.get("evidence_codes"),
        "fill_codes": v.get("fill_codes"),
        "delivery_eligible": v.get("delivery_eligible"),
        "stack_policy": result.get("stack_policy"),
        "business_evidence_status": result.get("summary", {}).get("business_evidence_status"),
        "legal_candidate_count": result["candidate_pool"]["legal_unique_count"],
        "elapsed_s": result["elapsed_s"],
        "search_budget_s": result["search_budget_s"],
        "search_elapsed_s": result["search_elapsed_s"],
        "validation_time_s": result["validation_time_s"],
        "serialization_time_s": result["serialization_time_s"],
        "end_to_end_wall_clock_s": result["end_to_end_wall_clock_s"],
        "strict_budget_respected": result["strict_budget_respected"],
    }
    return out


def run_benchmark(
    datasets: dict[str, dict[str, Any]],
    *,
    strategies: tuple[str, ...] = STRATEGIES,
    rules: dict[str, Any] | None = None,
    budget_s: float = 2.0,
    top_k: int = 5,
    seed: int = 1,
    max_attempts: int = 8,
) -> dict[str, Any]:
    """Five-strategy comparison on identical cargo/evidence/rules/Validator/budget.

    ``datasets`` maps name -> {"container_code": str, "packages": [dict, ...]}.
    All strategies in one dataset receive the same ``budget_s`` wall-clock cap.
    """
    from .shared_validation import constraints_fingerprint

    constraints = build_shared_constraints(None, rules)
    out: dict[str, Any] = {
        "benchmark_version": "v4.7-hybrid-benchmark-1",
        "hybrid_version": HYBRID_VERSION,
        "solver3d_version": SOLVER3D_VERSION,
        "strategies": list(strategies),
        "shared_budget_s": float(budget_s),
        "seed": seed,
        "top_k": top_k,
        "validator_identity": shared_validator_identity(make_shared_validator(constraints)),
        "ruleset": (rules or {}).get("ruleset_id"),
        "ruleset_version": (rules or {}).get("selected_version"),
        "fairness": {
            "identical_cargo_rows": True,
            "identical_top_load_evidence": True,
            "identical_rules_compile": True,
            "identical_validator_config": True,
            "identical_wall_clock_budget": True,
            "constraints_fingerprint": constraints_fingerprint(constraints),
            "note": "所有策略共用同一 normalize_rows、同一 shared_validator_fn 与同一预算；2D 种子耗时计入混合策略预算。",
        },
        "datasets": {},
    }
    for name, ds in datasets.items():
        code = ds["container_code"]
        pkgs = ds["packages"]
        entry: dict[str, Any] = {"container_code": code, "package_count": len(pkgs),
                                 "strategies": {}}
        for st in strategies:
            res = solve_hybrid(
                pkgs, container_code=code, strategy=st, rules=rules,
                budget_s=budget_s, top_k=top_k, seed=seed,
                max_attempts=max_attempts,
            )
            entry["strategies"][st] = _as_row(res)
        out["datasets"][name] = entry
    return out
