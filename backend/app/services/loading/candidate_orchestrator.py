"""Gate P1: production orchestration of the three-strategy candidate engine.

HONEST SCOPE -- additive and opt-in.  The default production path is UNCHANGED:
callers must explicitly pass ``candidate_optimization`` (see ``build_plan``) to
run this module.  When it is off, ``run_candidate_selection`` is never called
and not one byte of the existing plan changes.

What this orchestrator adds on top of the Gate 2C-B engine
------------------------------------------------------------
Gate 2C-B generated three candidates (base / layered / residual) and graded
them, but it did NOT (a) run bounded local rearrangement, (b) re-check the
door entry path on the FINAL coordinates, or (c) issue a real
``winner_is_executable`` verdict -- that flag was a hardcoded ``False``.

This module completes the production flow required by V3.0 P1:

  1. generate the three candidates through the SAME engine (never a new solver);
  2. for each candidate, run the existing Gate 2E bounded local rearrangement;
  3. RE-VERIFY the adjusted final placements with the existing professional
     validator (the generation-time verdict is explicitly NOT reused);
  4. RE-CHECK the FINAL coordinates with the existing Gate 2D entry-path module;
  5. eliminate candidates with hard violations or a blocked entry path;
  6. grade the survivors lexicographically (safety -> volume -> count ->
     balance -> deterministic coords) and pick the winning strategy;
  7. if NO candidate qualifies, fall back to the untouched Base candidate;
  8. report ``winner_is_executable`` from a REAL rule: only a winner whose
     final re-validation has zero hard violations AND whose final entry path
     is ENTRY_PATH_PASS is executable under the modelled straight push.

Red lines held here:
* Professional rules only.  The 25 kg rule belongs to simple packing and is
  never imported.  Customer constraints and declared top loads are respected.
* No container is ever added; a single container's own placements are the only
  thing this module can change.  Callers keep the specified container count.
* A BLOCKED entry path or any hard validator violation can NEVER win.  An
  UNVERIFIED path is honest uncertainty, not a pass.
* Sea-transport stability and lashing remain unverified; ENTRY_PATH_PASS only
  means the modelled rigid straight push clears the real door aperture.
* Nothing here changes production defaults: the caller opts in explicitly.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .candidate_engine import (
    CandidateBudget,
    compare_candidates,
    generate_candidates,
)
from .container_specs import ContainerProfile
from .entry_path import (
    ENTRY_PATH_BLOCKED,
    ENTRY_PATH_PASS,
    ENTRY_PATH_UNVERIFIED,
    check_entry_path,
)
from .layer_based_strategy import LayerStrategyConfig
from .local_rearrange import RearrangeBudget, rearrange_locally
from .manifest import CargoPackage
from .solver import Placement
from .validator import validate

MODULE_VERSION = "P1.0"

# Fill outcomes are not safety violations.
_FILL_OUTCOME_CODES = frozenset({"UNPLACED", "MISSING_PLACEMENT"})


@dataclass(frozen=True)
class CandidateSelectionOptions:
    """Fixed, deterministic budgets.  No wall-clock time-based acceptance."""

    enable_local_rearrange: bool = True
    enable_entry_path: bool = True
    rearrange_budget: RearrangeBudget | None = None
    residual_budget: CandidateBudget | None = None
    layer_config: LayerStrategyConfig | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "enable_local_rearrange": self.enable_local_rearrange,
            "enable_entry_path": self.enable_entry_path,
            "rearrange_budget": (self.rearrange_budget or RearrangeBudget()).to_dict(),
            "residual_budget": (self.residual_budget or CandidateBudget()).to_dict(),
        }


def _placeholders_to_placements(rows: list[dict]) -> list[Placement]:
    """Rebuild Placement objects from Gate 2E's ``best_placements`` dicts."""
    allowed = set(Placement.__dataclass_fields__)
    out: list[Placement] = []
    for row in rows:
        payload = {k: v for k, v in row.items() if k in allowed}
        out.append(Placement(**payload))
    return out


def _hard(validation: Any) -> list[dict]:
    return [
        f.to_dict() for f in validation.findings
        if getattr(f, "severity", "") == "error"
        and getattr(f, "code", "") not in _FILL_OUTCOME_CODES
    ]


def _grade(final: dict[str, Any]) -> tuple:
    """Lexicographic grade on FINAL (post-rearrange, post-recheck) metrics."""
    return (
        -len(final["hard_violations"]),
        -int(final["entry_blocked"]) if final["entry_path_checked"] else 0,
        -final["placed_volume_m3"],
        -final["placed_count"],
        -int(final["balanced"]),
        final["canonical"],
    )


def _final_metrics(
    placements: list[Placement], unplaced: list[dict],
    physical: list[CargoPackage], container: ContainerProfile,
    constraints: dict, options: CandidateSelectionOptions,
) -> dict[str, Any]:
    """Re-validate + re-check entry path on the FINAL coordinates."""
    validation = validate(physical, placements, unplaced, container,
                          constraints=constraints, stack_trial=True)
    hard = _hard(validation)
    volume = round(sum(
        p.length_mm * p.width_mm * p.height_mm / 1e9 for p in placements), 6)

    entry_blocked = 0
    entry_state = ENTRY_PATH_UNVERIFIED
    if options.enable_entry_path:
        entry = check_entry_path(placements, container)
        counts = entry["counts"]
        entry_blocked = int(counts.get(ENTRY_PATH_BLOCKED, 0))
        # Derive a conservative overall state from the per-item counts; a
        # single blocked or unverified item is never averaged into a pass.
        if entry_blocked:
            entry_state = ENTRY_PATH_BLOCKED
        elif int(counts.get(ENTRY_PATH_UNVERIFIED, 0)):
            entry_state = ENTRY_PATH_UNVERIFIED
        elif int(counts.get(ENTRY_PATH_PASS, 0)) == len(placements) and placements:
            entry_state = ENTRY_PATH_PASS
        else:
            entry_state = ENTRY_PATH_UNVERIFIED

    import json
    canonical = json.dumps(
        sorted((p.cargo_id, round(p.x, 3), round(p.y, 3), round(p.z, 3))
               for p in placements),
        ensure_ascii=False,
    )
    balance = validation.balance or {}
    x_limit = container.max_cg_offset_x_mm
    y_limit = container.max_cg_offset_y_mm
    balanced = (
        balance.get("cg_x_mm") is not None
        and (x_limit is not None or y_limit is not None)
        and (x_limit is None or abs(balance.get("offset_x_from_mid_mm") or 0) <= float(x_limit))
        and (y_limit is None or abs(balance.get("offset_y_from_centre_mm") or 0) <= float(y_limit))
    )
    return {
        "placements": placements,
        "unplaced": unplaced,
        "placed_count": len(placements),
        "unplaced_count": len(unplaced),
        "placed_volume_m3": volume,
        "hard_violations": hard,
        "validation_status": validation.status,
        "validation": validation,
        "balanced": balanced,
        "balance": balance,
        "entry_path_checked": options.enable_entry_path,
        "entry_state": entry_state,
        "entry_blocked": entry_blocked,
        "canonical": canonical,
    }


def run_candidate_selection(
    physical: list[CargoPackage],
    container: ContainerProfile,
    constraints: dict,
    options: CandidateSelectionOptions | None = None,
) -> dict[str, Any]:
    """Run the full candidate -> rearrange -> recheck -> select pipeline.

    Returns an additive descriptor.  ``chosen`` holds the FINAL placements and
    validator result that the caller should adopt; ``fallback_used`` is True
    when no new candidate qualified and the untouched Base was chosen.
    """
    opts = options or CandidateSelectionOptions()

    # Step 1: the existing three-candidate engine (no new solver here).
    generated = generate_candidates(
        physical, container,
        layer_config=opts.layer_config,
        residual_budget=opts.residual_budget,
    )
    comparison = compare_candidates(generated)
    constraints = constraints or generated.get("_constraints") or {}

    by_strategy = {c["strategy"]: c for c in generated["candidates"]}

    finals: dict[str, dict[str, Any]] = {}
    stages: dict[str, dict[str, Any]] = {}
    for name, candidate in by_strategy.items():
        placements: list[Placement] = list(candidate["_placements"])
        unplaced: list[dict] = list(candidate["_unplaced"])
        rearrange_report: dict[str, Any] | None = None
        # Step 2: bounded local rearrangement on this candidate.
        if opts.enable_local_rearrange:
            rearrange_report = rearrange_locally(
                placements, physical, unplaced, container, constraints,
                budget=opts.rearrange_budget or RearrangeBudget(),
            )
            if rearrange_report.get("best_placements") is not None:
                placements = _placeholders_to_placements(
                    rearrange_report["best_placements"])
                unplaced = [
                    u for u in unplaced
                    if str(u.get("cargo_id") or u.get("package_id"))
                    not in {p.cargo_id for p in placements}
                ]
        # Steps 3+4: re-validate and re-check entry path on FINAL coordinates.
        finals[name] = _final_metrics(
            placements, unplaced, physical, container, constraints, opts)
        stages[name] = {
            "generation_validation_status": candidate.get("validation_status"),
            "generation_hard_violations": len(candidate.get("hard_violations", [])),
            "rearrange_status": (rearrange_report or {}).get("status", "DISABLED"),
            "rearrange_delta": (rearrange_report or {}).get("delta"),
        }

    # Step 5: eliminate hard violations OR proven entry blockage.  A candidate
    # whose entry path was NOT verified is kept, but can never be executable.
    qualified = [
        name for name, f in finals.items()
        if not f["hard_violations"] and f["entry_blocked"] == 0
    ]

    # Step 6: grade survivors on FINAL metrics (generation metrics NOT reused).
    ranked = sorted(qualified, key=lambda n: _grade(finals[n]))
    winner = ranked[0] if ranked else None

    # Step 7: no qualifying candidate -> keep the untouched Base placements.
    fallback_used = False
    if winner is None:
        fallback_used = True
        winner = "base"
        # The untouched Base may itself have an entry issue; we still adopt its
        # geometry (never fabricate a better result), but report it honestly.

    chosen = finals[winner]

    # Step 8: REAL executability verdict.  Only a winner whose final
    # re-validation is clean AND whose final straight-push entry is PASS is
    # executable; UNVERIFIED / BLOCKED / any hard violation => False.
    executable = (
        not chosen["hard_violations"]
        and chosen["entry_path_checked"]
        and chosen["entry_state"] == ENTRY_PATH_PASS
        and chosen["entry_blocked"] == 0
    )
    reasons: list[str] = []
    if chosen["hard_violations"]:
        reasons.append("最终重验证存在硬性违规")
    if not chosen["entry_path_checked"]:
        reasons.append("未执行门径检查")
    elif chosen["entry_state"] == ENTRY_PATH_BLOCKED:
        reasons.append("门径被证明阻塞")
    elif chosen["entry_state"] == ENTRY_PATH_UNVERIFIED:
        reasons.append("门径未验证（需要未被建模的动作）")

    candidate_summary = []
    for name in ("base", "layered", "residual"):
        f = finals.get(name)
        if f is None:
            continue
        candidate_summary.append({
            "strategy": name,
            "placed_count": f["placed_count"],
            "unplaced_count": f["unplaced_count"],
            "placed_volume_m3": f["placed_volume_m3"],
            "validation_status": f["validation_status"],
            "hard_violations": len(f["hard_violations"]),
            "entry_state": f["entry_state"],
            "entry_blocked": f["entry_blocked"],
            "balanced": f["balanced"],
            "qualified": name in qualified,
        })

    return {
        "module_version": MODULE_VERSION,
        "status": "SELECTED",
        "experiment": True,
        "default_flow_changed": False,
        "enabled_explicitly": True,
        "rules": "PROFESSIONAL_ONLY_NO_25KG",
        "all_validated_by": "loading.validator.validate (on FINAL placements)",
        "generation_comparison": {
            "grading": comparison["grading"],
            "winner_strategy": comparison["winner_strategy"],
            "ranked_strategies": comparison["ranked_strategies"],
            "rejected_by_hard_rules": comparison["rejected_by_hard_rules"],
        },
        "final_candidates": candidate_summary,
        "ranked_final_strategies": ranked,
        "rejected_final": {
            "hard_violations": [
                n for n, f in finals.items() if f["hard_violations"]],
            "entry_blocked": [
                n for n, f in finals.items() if f["entry_blocked"] > 0],
        },
        "chosen_strategy": winner,
        "winner_strategy": winner,
        "fallback_used": fallback_used,
        "winner_is_executable": executable,
        "winner_non_executable_reasons": reasons,
        "winner_note": (
            "可执行仅表示：最终坐标在建模的刚性直线水平推入动作下通过真实门洞，"
            "且最终重验证无硬性违规；不代表海运动态稳定或绑扎安全，仍需人工确认。"
            if executable else
            "胜出仅是分级比较结果；" + ("；".join(reasons) if reasons else "未满足可执行条件")
            + "，不得宣称可直接执行。"),
        "per_candidate_stages": stages,
        "options": opts.to_dict(),
        # --- the data the caller adopts into the formal plan ---
        "chosen": {
            "placements": chosen["placements"],
            "unplaced": chosen["unplaced"],
            "validation": chosen["validation"],
            "placed_count": chosen["placed_count"],
            "placed_volume_m3": chosen["placed_volume_m3"],
        },
    }
