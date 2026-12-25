"""V3.2.1 Phase 2 — Adaptive Search Controller (unified orchestration).

Order Analyzer -> Search Controller -> existing V3.2 strategies -> production
Solver -> Candidate Pool -> independent Validator -> multi-objective ranking
-> best VALID candidate.

Design rules:
- Production Base is always run first and reported byte-for-byte as observed.
- Strategy choice is driven by measured features and evidence-backed failures.
- Evidence gaps stop algorithmic retries (no meaningless search).
- Budgets are hard; on exhaustion the best already-validated candidate is
  returned with SEARCH_BUDGET_EXHAUSTED.  Never discard a valid result on timeout.
- SHADOW_ONLY.  No formal Plan, hash, export, database or source file is touched.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from ..manifest import CargoPackage
from ..v32 import alns as base_alns, beam as base_beam, portfolio as base_portfolio
from ..v32 import space as base_space
from ..v32.adapter import constraints_from_profile, solve_candidate
from ..v32.core import Candidate, CandidatePool, content_hash
from . import alns_plus
from .analyzer import OrderFeatures, analyze_order, classify_failure
from .objectives import OBJECTIVES, ObjectiveSpec, evaluate_candidate, rank_metrics
from .space_plus import analyze_space_plus, cross_container_summary

BUDGET_EXHAUSTED = "SEARCH_BUDGET_EXHAUSTED"
EVIDENCE_STOP = "SEARCH_STOPPED_EVIDENCE_GAP"
FULL_STOP = "SEARCH_STOPPED_FULLY_LOADED"


@dataclass
class SearchBudget:
    """All limits are explicit, configurable and reported."""

    max_candidates: int = 40
    max_restarts: int = 24
    max_total_seconds: float = 300.0
    max_single_solve_seconds: float = 120.0
    max_memory_mb: int | None = None
    early_stop_on_full: bool = True
    portfolio_attempts: int = 12
    portfolio_seconds: float = 150.0
    alns_iterations: int = 8
    alns_seconds: float = 120.0
    beam_enabled: bool = True
    beam_width: int = 3
    beam_depth: int = 1
    beam_seconds: float = 90.0

    def to_dict(self) -> dict[str, Any]:
        return {k: v for k, v in self.__dict__.items()}


def _peak_memory_mb() -> float | None:
    try:
        import resource  # type: ignore
        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        # Linux reports KiB; macOS reports bytes.  Windows Python reports bytes.
        return round(rss / (1024 * 1024), 2) if rss > 1 << 20 else round(rss / 1024, 2)
    except Exception:
        return None


def _space_reports(pool: CandidatePool, constraints: dict[str, Any],
                   packages: list[CargoPackage], limit: int = 1) -> list[dict[str, Any]]:
    """Measure residual space on final placements of the best eligible candidate."""
    out: list[dict[str, Any]] = []
    best = pool.best_eligible()
    if best is None:
        return out
    for c in best.containers[:limit]:
        try:
            enhanced = analyze_space_plus(
                c["placements"], c["profile"],
                cargo_for_fit=[p for p in packages
                               if p.cargo_id in set(best.unplaced_ids)][:6],
            )
            out.append({"label": c.get("label"), **enhanced})
        except Exception as exc:  # detection must never break the search
            out.append({"label": c.get("label"), "error": str(exc)[:200]})
    return out


def _choose_next(
    *,
    features: OrderFeatures,
    failures: list[dict[str, Any]],
    pool: CandidatePool,
    budget: SearchBudget,
    objective: str,
) -> dict[str, Any]:
    """Evidence-driven strategy decision.  Returned rationale is always recorded."""
    cats = {f.get("category") for f in failures}
    base = pool.items[0] if pool.items else None
    fully_loaded = bool(base and base.placed_count == base.total_count
                        and base.total_count > 0)
    # A/I are context signals, not automatic vetoes: V3.2.0 evidence proved
    # that evidence gaps (STACK_DATA_MISSING / TOP_LOAD_UNVERIFIED) coexist with
    # real geometric improvements.  Only when they are the ONLY observed
    # categories is further algorithm search meaningless.
    actionable = cats & {"A", "B", "C", "D", "E", "F", "G"}

    if not actionable and "I" in cats:
        return {"action": "stop", "reason": EVIDENCE_STOP,
                "detail": "仅观察到源数据/证据不足；算法重试不会消除证据缺口，转入资料补全。"}
    if not actionable and "H" in cats:
        return {"action": "stop", "reason": BUDGET_EXHAUSTED,
                "detail": "仅观察到搜索预算耗尽标记，返回已有最佳有效候选。"}
    if fully_loaded and budget.early_stop_on_full:
        objective_gain = objective in ("volume_first", "balanced")
        if not objective_gain:
            return {"action": "stop", "reason": FULL_STOP,
                    "detail": "已全部装入且目标不要求继续优化体积/空间质量。"}

    if "D" in cats:
        return {"action": "portfolio_diversity",
                "reason": "FAILURE_D_ORDER_SENSITIVE",
                "detail": "存在实际更优的替代解，扩大 Multi-Start 多样性。"}
    if cats & {"A", "B", "C", "E", "F", "G"}:
        return {"action": "alns_plus", "reason": "FAILURE_" + ",".join(sorted(cats)),
                "detail": "按已观测失败类别对 ALNS 算子施加研究性偏置。"}

    heterogeneity = (features.dimension_mm.get("length", {}).get("pstdev") or 0) / \
        max(1.0, features.dimension_mm.get("length", {}).get("mean") or 1.0)
    distinct = pool.summary().get("distinct_layouts", 0)
    if budget.beam_enabled and heterogeneity >= 0.25 and distinct <= 3 \
            and base and base.placed_count < base.total_count:
        return {"action": "beam", "reason": "HETEROGENEOUS_CONVERGED",
                "detail": f"尺寸差异比={heterogeneity:.3f}，不同布局={distinct}，"
                          "_portfolio 收敛，按需尝试 Beam。"}
    return {"action": "stop", "reason": "NO_ACTIONABLE_FAILURE",
            "detail": "未观察到可支撑额外搜索的实际失败证据。"}


def run_adaptive_search(
    *,
    packages: list[CargoPackage],
    profile: dict[str, Any],
    container_codes: list[str],
    objective: str = "count_first",
    rows: list[dict] | None = None,
    slots: list | None = None,
    weight_audit: dict | None = None,
    budget: SearchBudget | None = None,
    phases: list[str] | None = None,
    history: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run one adaptive search.  Returns a full, traceable shadow report."""
    ObjectiveSpec(objective)
    budget = budget or SearchBudget()
    phases = list(phases or ["base", "portfolio", "alns", "beam"])
    started = time.perf_counter()
    constraints = constraints_from_profile(profile)
    pool = CandidatePool()
    trace: list[dict[str, Any]] = []
    phase_reports: dict[str, Any] = {}
    stop_reason: str | None = None

    from ..container_specs import get_profile

    # Feature extraction needs the authoritative container geometry, not the
    # customer rule defaults.  container_specs is the single source of truth.
    spec_profile = get_profile(container_codes[0]) if container_codes else None
    features = analyze_order(packages, container_codes=container_codes,
                             profile=spec_profile, history=history)
    trace.append({"step": "analyze_order", "features": features.to_dict()})

    # 1) BASE — always first, always unchanged.
    base, _ = solve_candidate(
        name="BASE::production", method="production_base",
        packages=packages, profile=profile, container_codes=container_codes,
        rows=rows, slots=slots, weight_audit=weight_audit,
        config={"phase": "base", "search_seeds": None, "objective": objective},
    )
    pool.add(base, constraints=constraints, stack_trial=True)
    phase_reports["base"] = {
        "placed_count": base.placed_count, "volume_m3": base.placed_volume_m3,
        "elapsed_seconds": base.elapsed_seconds,
        "evidence_codes": base.verification.evidence_codes,
        "budget_exhausted": False,
    }
    trace.append({"step": "base", "placed_count": base.placed_count,
                  "volume_m3": base.placed_volume_m3,
                  "evidence_codes": base.verification.evidence_codes})

    # 2) First-round Multi-Start Portfolio.
    if "portfolio" in phases:
        p_pool, p_report = base_portfolio.run_portfolio(
            packages=packages, profile=profile, container_codes=container_codes,
            constraints=constraints, rows=rows, slots=slots,
            weight_audit=weight_audit,
            max_attempts=min(budget.portfolio_attempts, budget.max_restarts),
            time_budget_s=budget.portfolio_seconds,
        )
        pool.items.extend(p_pool.items)
        phase_reports["portfolio"] = p_report
        trace.append({"step": "portfolio",
                      "attempts": p_report.get("attempt_count"),
                      "distinct_layouts": p_report.get("pool_summary", {}).get(
                          "distinct_layouts"),
                      "budget_exhausted": p_report.get("budget_exhausted")})

    # 3) Failure analysis with measured space evidence.
    space_reports = _space_reports(pool, constraints, packages) \
        if ("space" in phases or "alns" in phases) else []
    alternative = pool.best_eligible()
    failures = classify_failure(
        base, features, phase_reports=phase_reports,
        space_reports=space_reports,
        alternative_best=alternative if alternative is not base else None,
        expected_container_count=len(container_codes),
    )
    failure_dicts = [f.to_dict() for f in failures]
    trace.append({"step": "classify_failure", "failures": failure_dicts,
                  "space_report_count": len(space_reports)})

    # 4) Adaptive decision.
    decision = _choose_next(features=features, failures=failure_dicts,
                            pool=pool, budget=budget, objective=objective)
    trace.append({"step": "decide", "decision": decision})
    if decision["action"] == "stop":
        stop_reason = decision["reason"]

    # 5) Follow-up strategies under the same budgets.
    if decision["action"] == "portfolio_diversity" and "portfolio" in phases:
        extra, extra_report = base_portfolio.run_portfolio(
            packages=packages, profile=profile, container_codes=container_codes,
            constraints=constraints, rows=rows, slots=slots,
            weight_audit=weight_audit,
            strategies=list(base_portfolio.ORDER_STRATEGIES) + ["randomized"],
            seeds=[20284860, 20324455, 20332374, 20340293, 20348212,
                   20269022, 20261103],
            max_attempts=min(8, max(0, budget.max_restarts - 8)),
            time_budget_s=min(budget.portfolio_seconds,
                              budget.max_total_seconds - (time.perf_counter() - started)),
        )
        pool.items.extend(extra.items)
        phase_reports["portfolio_diversity"] = extra_report
        trace.append({"step": "portfolio_diversity",
                      "attempts": extra_report.get("attempt_count")})

    if decision["action"] == "alns_plus" and "alns" in phases:
        best_for_alns = pool.best_eligible() or base
        a_pool, a_report = alns_plus.run_alns_plus(
            packages=packages, profile=profile, container_codes=container_codes,
            constraints=constraints, base=best_for_alns,
            failures=failure_dicts, objective=objective,
            iterations=budget.alns_iterations, time_budget_s=budget.alns_seconds,
            rows=rows, slots=slots, weight_audit=weight_audit,
        )
        pool.items.extend(a_pool.items)
        phase_reports["alns_plus"] = a_report
        trace.append({"step": "alns_plus",
                      "iterations": a_report.get("iterations"),
                      "bias": a_report.get("failure_bias_applied")})

    if decision["action"] == "beam" and "beam" in phases and budget.beam_enabled:
        b_pool, b_report = base_beam.run_beam(
            packages=packages, profile=profile, container_codes=container_codes,
            constraints=constraints, rows=rows, slots=slots,
            weight_audit=weight_audit, beam_width=budget.beam_width,
            max_depth=budget.beam_depth, time_budget_s=budget.beam_seconds,
        )
        pool.items.extend(b_pool.items)
        phase_reports["beam"] = b_report
        trace.append({"step": "beam", "node_count": b_report.get("node_count"),
                      "distinct_layouts": b_report.get("distinct_layouts")})

    # 6) Budget accounting — best valid candidate is NEVER discarded.
    elapsed = time.perf_counter() - started
    over_budget = (elapsed >= budget.max_total_seconds
                   or len(pool.items) >= budget.max_candidates
                   or any(rep.get("budget_exhausted") for rep in phase_reports.values()))
    if over_budget and not stop_reason:
        stop_reason = BUDGET_EXHAUSTED
        trace.append({"step": "budget_exhausted", "elapsed_seconds": round(elapsed, 3),
                      "candidates": len(pool.items)})

    # 7) Evaluate all candidates under the requested objective.
    metrics = [evaluate_candidate(c, objective=objective,
                                  expected_container_count=len(container_codes))
               for c in pool.items]
    ranked = rank_metrics(metrics, objective=objective, eligible_only=True)
    best_metric = ranked[0] if ranked else None
    best_candidate = next((c for c in pool.items if best_metric
                           and c.name == best_metric["name"]), None)

    return {
        "module_version": "V3.2.1-SHADOW",
        "mode": "SHADOW_ONLY",
        "objective": objective,
        "objective_spec": ObjectiveSpec(objective).describe(),
        "budget": budget.to_dict(),
        "features": features.to_dict(),
        "failure_analysis": failure_dicts,
        "search_trace": trace,
        "stop_reason": stop_reason,
        "phase_reports": phase_reports,
        "space_reports": [{k: v for k, v in sr.items() if k not in ("base",)}
                          for sr in space_reports],
        "cross_container_space": cross_container_summary(space_reports),
        "leaderboard": ranked,
        "all_candidates": metrics,
        "best_valid": best_metric,
        "best_valid_placements": best_candidate.to_dict(include_placements=True)
        if best_candidate else None,
        "base": evaluate_candidate(base, objective=objective,
                                   expected_container_count=len(container_codes)),
        "pool_summary": pool.summary(),
        "elapsed_seconds": round(elapsed, 3),
        "peak_memory_mb": _peak_memory_mb(),
        "production_behavior_changed": False,
        "delivery_eligible": bool(best_metric and best_metric["validator_status"][
            "delivery_eligible"]),
        "warning": (
            "本控制器只产出影子候选与证据；不替代正式 build_plan / plan_hash / "
            "导出门禁。CONDITIONAL 不等于 PASS；STACK_DATA_MISSING 属源单证据问题，"
            "搜索提升不自动消除。研究性阈值与算子偏置已在 trace 中登记。"
        ),
        "input_fingerprint": content_hash({
            "cargo_ids": sorted(p.cargo_id for p in packages),
            "container_codes": container_codes,
            "profile": content_hash(profile), "objective": objective,
            "budget": budget.to_dict(), "rows": content_hash(rows or []),
        }),
    }
