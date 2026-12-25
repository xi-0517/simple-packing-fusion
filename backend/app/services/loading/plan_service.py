"""Orchestration: build the canonical loading plan from inputs.

This ties the manifest, quality checks, solver, weight balance and validator
into one canonical plan object.  The same object is the source of truth for the
text summary, the diagrams, persistence and the API.

Line-level manifest records are expanded to physical packages **before** the
solver runs, so a line with 12 cartons is twelve separate placements, never one
oversized box.  The quality report continues to work from the line records so
that declared package counts and line totals stay visible.
"""

from __future__ import annotations

from dataclasses import replace

from .compact import balance_choice, surplus_report
from .infeasibility import floor_area_bound
from .container_specs import ContainerProfile, apply_overrides, get_profile
from . import loading_preferences as lprefs
from . import preference_optimizer
from . import weight_semantics as wsem
from .manifest import (CargoPackage, CargoRow, build_packages, expand_packages,
                       read_cargo_rows)
from .quality import run_quality_checks
from .one_side import config_from_options, strategy_block
from .n_layer import (STRATEGY_CODE as N_LAYER_CODE, LayerConfig, density_report,
                      same_size_report, solve_layers,
                      strategy_block as n_layer_strategy_block)
from .solver import Placement, SolveResult, expand_with_buffer, solve_floor
from .two_layer import (STRATEGY_CODE as TWO_LAYER_CODE, TwoLayerConfig,
                        solve_two_layer, strategy_block as two_layer_strategy_block)
from .validator import ValidationFinding, validate


def _loading_order(placements: list[Placement]) -> list[dict]:
    """Front-to-door order with every support placed before the package on it.

    A plain sort by x would put a floor package at the far end before the top of
    a front stack; this respects the support graph while still preferring the
    front (lower x) whenever several packages are ready.
    """
    by_id = {p.cargo_id: p for p in placements}
    ordered: list[Placement] = []
    placed_ids: set[str] = set()
    remaining = list(placements)
    while remaining:
        ready = [
            p for p in remaining
            if all((sid in placed_ids) for sid in p.support_below if sid in by_id)
        ]
        if not ready:  # defensive: a malformed support cycle
            ready = list(remaining)
        ready.sort(key=lambda p: (p.x, p.y, p.z, p.tier, p.cargo_id))
        chosen = ready[0]
        ordered.append(chosen)
        placed_ids.add(chosen.cargo_id)
        remaining.remove(chosen)
    return [
        {
            "sequence": i + 1,
            "cargo_id": p.cargo_id,
            "x": p.x, "y": p.y, "z": p.z,
            "tier": p.tier,
            "support_below": list(p.support_below),
            "mass_kg": wsem.mass_of(p),
        }
        for i, p in enumerate(ordered)
    ]


def _stack_groups(placements: list[Placement]) -> list[dict]:
    """Describe stacks (packages with anything above them)."""
    by_id = {p.cargo_id: p for p in placements}
    children: dict[str, list[str]] = {p.cargo_id: [] for p in placements}
    for p in placements:
        for support in p.support_below:
            if support in children:
                children[support].append(p.cargo_id)

    groups: list[dict] = []
    for p in placements:
        if not children.get(p.cargo_id):
            continue
        members: list[str] = []
        stack = [p.cargo_id]
        while stack:
            current = stack.pop()
            members.append(current)
            stack.extend(children.get(current, []))
        groups.append({
            "base": p.cargo_id,
            "members": members,
            "layers": max((by_id[m].tier for m in members), default=p.tier) + 1,
            "mass_kg": round(sum((wsem.mass_of(by_id[m]) or 0) for m in members), 3),
            "height_mm": round(max((by_id[m].z + by_id[m].height_mm) for m in members), 1),
            "stack_id": next((by_id[m].stack_id for m in members if by_id[m].stack_id), None),
            "support_relations": [
                {"cargo_id": m, "supported_by": list(by_id[m].support_below)}
                for m in members if by_id[m].support_below
            ],
        })
    return groups


def same_size_settings(options: dict | None) -> dict:
    """Read the same-size rule from either the structured block or the old string.

    The condition library writes ``same_size`` (mode / tolerance / orientation);
    callers that predate it write ``same_size_stacking``.  Both are accepted, the
    structured block wins, and an unknown mode raises instead of being coerced to
    "off" -- a rule that was asked for must never become a rule that was not.
    """
    options = options or {}
    block = options.get("same_size") or {}
    mode = str(block.get("mode") or options.get("same_size_stacking") or "off")
    if mode not in ("off", "preferred", "only"):
        raise ValueError(
            f"UNKNOWN_SAME_SIZE_MODE: 同尺寸叠放模式「{mode}」未定义；"
            "只能是 off / preferred / only")
    tolerance = int(block.get("tolerance_mm") or 0)
    compare_orientation = bool(block.get("compare_orientation", True))
    return {"mode": mode, "tolerance_mm": tolerance,
            "compare_orientation": compare_orientation}


# P4 control keys describe HOW the caller wants to run the strategy comparison.
# They are not a strategy configuration and must not turn the default solve path
# into the generic "strategy_options present" branch just by being present.
_P4_CONTROL_KEYS = frozenset({
    "candidate_optimization", "candidate_optimization_options", "strategy_mode",
})


def build_plan(rows: list[CargoRow], packages: list[CargoPackage],
               container: ContainerProfile,
               allow_stacking: bool = False,
               strategy_options: dict | None = None,
               weight_audit: dict | None = None,
               packages_are_subset: bool = False,
               *,
               search_seed: int | None = None,
               search_restarts: int | None = None) -> dict:
    """Build the canonical plan.

    ``search_seed`` / ``search_restarts`` are additive, opt-in SEARCH CONTROLS
    only.  They are forwarded exclusively to ``LayerConfig.random_seed`` and
    ``LayerConfig.random_restarts``; no customer constraint, physical rule or
    default behaviour changes when they are omitted.
    """
    physical = expand_packages(packages)
    quality = run_quality_checks(rows, packages, container, weight_audit=weight_audit,
                                 packages_are_subset=packages_are_subset)
    code = str((strategy_options or {}).get("strategy_code")
               or (strategy_options or {}).get("code") or "").upper()
    same_size = same_size_settings(strategy_options)
    dense_arrangement = bool((strategy_options or {}).get("dense_arrangement"))
    # ---- optional operator preferences -----------------------------------
    # Off unless the caller sent a ``loading_preferences`` block.  Nothing is
    # inferred from the customer name and nothing is defaulted: an absent block
    # leaves every byte of this function's behaviour as it was.  The block is
    # read here, once, so the single-container, multi-container and option-search
    # paths cannot each read it a different way.
    preference_bias = None
    raw_preferences = (strategy_options or {}).get("loading_preferences")
    if raw_preferences:
        resolved_preferences = lprefs.resolve_preferences(
            (strategy_options or {}).get("customer_loading_preferences"),
            raw_preferences)
        preference_bias = preference_optimizer.prepare(
            resolved_preferences, physical, container, already_expanded=True)
    # These two are only executed by the N-layer solver.  Saying so is the whole
    # difference between "the condition changed nothing because it did not apply"
    # and "the condition was ticked and silently dropped".
    if code != N_LAYER_CODE:
        unsupported = []
        if same_size["mode"] != "off":
            unsupported.append(f"同尺寸叠放（{same_size['mode']}）")
        if dense_arrangement:
            unsupported.append("密集排列")
        if unsupported:
            raise ValueError(
                "CONDITION_STRATEGY_MISMATCH: "
                + "、".join(unsupported)
                + f" 只由 {N_LAYER_CODE} 策略执行，本次策略是 {code or '默认'}；"
                "请改用该策略，或去掉这些条件。")
    strategy_config = None
    bounds = None
    two_layer_config = None
    customer_constraints = {
        "hard_height_limit_mm": (strategy_options or {}).get("hard_height_limit_mm"),
        "preferred_height_mm": (strategy_options or {}).get("preferred_height_mm"),
        "stack_compatibility": (strategy_options or {}).get("stack_compatibility") or {},
        "group_prefixes": (strategy_options or {}).get("group_prefixes") or [],
        "enforce_exact_layers": (strategy_options or {}).get("enforce_exact_layers", True),
        # The validator judges "same size only" on its own, from the placements.
        "same_size": same_size,
    }
    centring = {"applied": False, "dx_mm": 0.0, "dy_mm": 0.0}
    if code == TWO_LAYER_CODE:
        two_layer_config = TwoLayerConfig(
            target_layers=int((strategy_options or {}).get("target_layers", 2)),
            max_stack_layers=int((strategy_options or {}).get("max_stack_layers", 2)),
            allow_rotation=bool((strategy_options or {}).get("allow_rotation", True)),
            min_support_ratio=float((strategy_options or {}).get("min_support_ratio", 1.0)),
            trial_mode=bool((strategy_options or {}).get("trial_mode", True)),
            backtrack_nodes=int((strategy_options or {}).get("backtrack_nodes", 300_000)),
            hard_height_limit_mm=(
                float(strategy_options["hard_height_limit_mm"])
                if (strategy_options or {}).get("hard_height_limit_mm") is not None else None),
            preferred_height_mm=(
                float(strategy_options["preferred_height_mm"])
                if (strategy_options or {}).get("preferred_height_mm") is not None else None),
            stack_compatibility=(strategy_options or {}).get("stack_compatibility") or {},
            group_prefixes=tuple((strategy_options or {}).get("group_prefixes") or ()),
            enforce_exact_layers=bool((strategy_options or {}).get("enforce_exact_layers", True)),
        )
        solve = solve_two_layer(physical, container, two_layer_config)
        solve, centring = balance_choice(solve, container)
        validation = validate(
            physical, solve.placements, solve.unplaced, container,
            stack_trial=two_layer_config.trial_mode,
            constraints=customer_constraints,
        )
        strategy_data = two_layer_strategy_block(two_layer_config, container)
        strategy_data["validation"] = {
            "status": validation.status,
            "placed_count": len(solve.placements),
            "unplaced_count": len(solve.unplaced),
            "verification_mode": "TRIAL" if two_layer_config.trial_mode else "FORMAL",
            "formal_ready": (validation.status == "FEASIBLE" and not two_layer_config.trial_mode),
        }
    elif code == N_LAYER_CODE:
        layer_config = LayerConfig(
            target_layers=int((strategy_options or {}).get("target_layers", 4)),
            allow_rotation=bool((strategy_options or {}).get("allow_rotation", True)),
            min_support_ratio=float((strategy_options or {}).get("min_support_ratio", 1.0)),
            trial_mode=bool((strategy_options or {}).get("trial_mode", True)),
            backtrack_nodes=int((strategy_options or {}).get("backtrack_nodes", 60_000)),
            hard_height_limit_mm=(
                float(strategy_options["hard_height_limit_mm"])
                if (strategy_options or {}).get("hard_height_limit_mm") is not None else None),
            preferred_height_mm=(
                float(strategy_options["preferred_height_mm"])
                if (strategy_options or {}).get("preferred_height_mm") is not None else None),
            stack_compatibility=(strategy_options or {}).get("stack_compatibility") or {},
            group_prefixes=tuple((strategy_options or {}).get("group_prefixes") or ()),
            enforce_exact_layers=bool((strategy_options or {}).get("enforce_exact_layers", True)),
            merge_singles=bool((strategy_options or {}).get("merge_singles", True)),
            top_off_singles=bool((strategy_options or {}).get("top_off_singles", True)),
            same_size_stacking=same_size["mode"],
            same_size_tolerance_mm=same_size["tolerance_mm"],
            same_size_compare_orientation=same_size["compare_orientation"],
            dense_arrangement=dense_arrangement,
            mass_inversion_tolerance_pct=float(
                (strategy_options or {}).get("mass_inversion_tolerance_pct") or 0.0),
            enforce_volume_monotonic=bool(
                (strategy_options or {}).get("enforce_volume_monotonic", True)),
            oversize_base_area_ratio=(
                float(strategy_options["oversize_base_area_ratio"])
                if (strategy_options or {}).get("oversize_base_area_ratio") is not None
                else None),
            stack_fill_strategy=str(
                (strategy_options or {}).get("stack_fill_strategy") or "even"),
            # Pairing is a per-shipment choice until the customer confirms the
            # numbering rule applies to every order; the default keeps the
            # historical mass-first grouping.
            pairing_mode=str(
                (strategy_options or {}).get("pairing_mode") or "mass_first"),
            pairing_footprint_ratio=float(
                (strategy_options or {}).get("pairing_footprint_ratio") or 1.5),
        )
        # V3.1 additive search controls.  These two fields are the ONLY values
        # a Multi-Start run may change; they never touch a customer constraint.
        if search_seed is not None or search_restarts is not None:
            layer_config = replace(
                layer_config,
                random_seed=(layer_config.random_seed
                             if search_seed is None else int(search_seed)),
                random_restarts=(layer_config.random_restarts
                                 if search_restarts is None else int(search_restarts)),
            )
        solve = solve_layers(physical, container, layer_config,
                             preference=(preference_bias.solver_bias()
                                         if preference_bias else None))
        solve, centring = balance_choice(solve, container)
        validation = validate(
            physical, solve.placements, solve.unplaced, container,
            stack_trial=layer_config.trial_mode,
            constraints=customer_constraints,
        )
        strategy_data = n_layer_strategy_block(layer_config, container)
        if search_seed is not None or search_restarts is not None:
            strategy_data["search_control"] = {
                "random_seed": layer_config.random_seed,
                "random_restarts": layer_config.random_restarts,
                "scope": "SEARCH_ONLY_NO_RULE_CHANGE",
            }
        strategy_data["validation"] = {
            "status": validation.status,
            "placed_count": len(solve.placements),
            "unplaced_count": len(solve.unplaced),
            "verification_mode": "TRIAL" if layer_config.trial_mode else "FORMAL",
            "formal_ready": (validation.status == "FEASIBLE" and not layer_config.trial_mode),
        }
    elif any(key not in _P4_CONTROL_KEYS for key in (strategy_options or {})):
        strategy_config = config_from_options(strategy_options)
        bounds = strategy_config.bounds(container.internal_width_mm) if strategy_config else None
        if bounds:
            # First try the 50% main band only.  The buffer is a fallback, never a
            # way to spread cargo that already fits in the main band.
            solve = solve_floor(
                physical, container, allow_stacking=allow_stacking,
                width_limit_mm=bounds["target_end_mm"],
            )
            if solve.unplaced and bounds["allow_expansion"]:
                solve = expand_with_buffer(
                    solve, physical, container,
                    bounds["target_end_mm"], bounds["allowed_end_mm"],
                )
        else:
            solve = solve_floor(physical, container, allow_stacking=allow_stacking)
        validation = validate(
            physical, solve.placements, solve.unplaced, container,
            strategy_bounds=bounds,
            constraints=customer_constraints,
        )
        strategy_data = strategy_block(strategy_config, container.internal_width_mm) if strategy_config else None
        if strategy_data:
            used_right = max((p.y + p.width_mm for p in solve.placements), default=0.0)
            strategy_data["actual_expansion_width_mm"] = round(
                max(0.0, used_right - bounds["target_end_mm"]), 1) if bounds else 0.0
            strategy_data["validation"] = {
                "status": validation.status,
                "placed_count": len(solve.placements),
                "unplaced_count": len(solve.unplaced),
            }
    else:
        solve = solve_floor(physical, container, allow_stacking=allow_stacking)
        solve, centring = balance_choice(solve, container)
        validation = validate(physical, solve.placements, solve.unplaced, container,
                              constraints=customer_constraints)
        strategy_data = None

    # ---- V3.0 P1: opt-in multi-strategy candidate optimization ------------
    # Default OFF.  Nothing above changes unless the caller explicitly sets
    # strategy_options["candidate_optimization"] to a truthy value.  When on,
    # the existing three-candidate engine + local rearrangement + final
    # re-validation + entry-path check pick a qualifying winner, and ONLY the
    # placements / validation / solve are swapped; every downstream derivation
    # (coordinates, loading order, quality, diagrams, exports) keeps reading
    # the same `solve` / `validation` variables and is therefore single-source.
    candidate_selection = None
    raw_mode = str((strategy_options or {}).get("strategy_mode") or "production").lower()
    if raw_mode not in {"production", "shadow", "experiment"}:
        raise ValueError(
            f"UNKNOWN_STRATEGY_MODE: 策略运行模式「{raw_mode}」未定义；"
            "只能是 production / shadow / experiment")
    # P4: ``candidate_optimization`` is the legacy P1 flag and maps to
    # "experiment". The explicit "shadow" mode runs the SAME comparison but
    # never adopts its coordinates. "production" remains byte-for-byte old.
    experiment_enabled = (
        bool((strategy_options or {}).get("candidate_optimization"))
        or raw_mode in {"shadow", "experiment"})
    if experiment_enabled:
        mode = raw_mode if raw_mode in {"shadow", "experiment"} else "experiment"
        from .candidate_orchestrator import (
            CandidateSelectionOptions,
            run_candidate_selection,
        )
        # Keep the untouched production result.  If no candidate qualifies the
        # orchestrator reports fallback_used=True and we MUST revert to exactly
        # this result -- not to the candidate engine's own 'base' candidate,
        # which uses allow_stacking=True and is not the production Base.
        production_solve = solve
        production_validation = validation
        raw_opts = (strategy_options or {}).get("candidate_optimization_options") or {}
        sel_opts = CandidateSelectionOptions(
            enable_local_rearrange=bool(raw_opts.get("enable_local_rearrange", True)),
            enable_entry_path=bool(raw_opts.get("enable_entry_path", True)),
        )
        candidate_selection = run_candidate_selection(
            physical, container, customer_constraints, sel_opts)
        candidate_selection["strategy_mode"] = mode.upper()
        candidate_selection["shadow_comparison"] = mode == "shadow"
        if mode == "shadow":
            # Shadow mode is a READ-ONLY comparison: the operator gets the full
            # candidate verdict, but the official plan stays byte-identical to
            # the production solve above. No experimental coordinate is adopted.
            solve = production_solve
            validation = production_validation
            candidate_selection["adopted"] = False
            candidate_selection["adopted_note"] = (
                "影子比较模式：仅展示候选对比，不采用任何实验坐标；正式方案与生产 Base 完全一致。")
        elif candidate_selection["fallback_used"]:
            # No qualifying candidate: keep the ORIGINAL production Base plan.
            solve = production_solve
            validation = production_validation
            candidate_selection["adopted"] = False
            candidate_selection["adopted_note"] = (
                "无候选通过硬性规则与门径门槛，已保留原有生产 Base 方案，未采用任何实验坐标。")
        else:
            chosen = candidate_selection["chosen"]
            # Rebuild a SolveResult so all downstream projections read the winner.
            final_placements = chosen["placements"]
            solve = SolveResult(
                placements=final_placements,
                unplaced=chosen["unplaced"],
                occupied_length_mm=max((p.x + p.length_mm for p in final_placements), default=0.0),
                occupied_width_mm=max((p.y + p.width_mm for p in final_placements), default=0.0),
                used_volume_m3=round(sum(
                    p.length_mm * p.width_mm * p.height_mm / 1e9
                    for p in final_placements), 6),
                heuristic="CANDIDATE_ENGINE:" + str(candidate_selection["chosen_strategy"]),
                stacking_requested=bool(allow_stacking
                                        or any(p.tier > 0 for p in final_placements)),
                stacked_count=sum(1 for p in final_placements if p.tier > 0),
            )
            # The generation-time verdict is NOT reused: adopt the FINAL
            # re-validated result produced by the orchestrator.
            validation = chosen["validation"]
            candidate_selection["adopted"] = True

    # Data-quality findings are part of the verdict.  A duplicate identifier or
    # an invalid weight must not produce a FEASIBLE badge merely because the
    # geometry happened to pass; a source-total discrepancy is a conditional
    # result until it is resolved.
    quality_issues = [issue.to_dict() for issue in quality.issues]
    quality_errors = [issue for issue in quality_issues if issue["severity"] == "error"]
    critical_warnings = {
        "WEIGHT_TOTAL_MISMATCH", "VOLUME_TOTAL_MISMATCH", "PACKAGE_COUNT_MISMATCH",
        "TIGHT_CLEARANCE", "IMPLAUSIBLE_DIMENSION", "IMPLAUSIBLE_WEIGHT",
        "FORMULA_CACHE_MISSING", "NET_ONLY_WEIGHT", "MISSING_WEIGHT",
    }
    if allow_stacking:
        critical_warnings |= {"STACK_TOP_LOAD_MISSING", "STACK_LAYERS_MISSING"}
    quality_warnings = [
        issue for issue in quality_issues
        if issue["severity"] == "warning" and issue["code"] in critical_warnings
    ]
    if quality_errors and validation.status != "NOT_ENOUGH_DATA":
        validation.status = "INFEASIBLE"
        validation.findings.append(ValidationFinding(
            "QUALITY_ERROR", "error",
            "数据质量存在错误项：" + "；".join(issue["message"] for issue in quality_errors[:6]),
        ))
    elif validation.status == "FEASIBLE" and quality_warnings:
        validation.status = "CONDITIONAL"
        validation.findings.append(ValidationFinding(
            "QUALITY_WARNING", "warning",
            "数据质量存在待确认项：" + "；".join(issue["message"] for issue in quality_warnings[:6]),
        ))
    if strategy_data:
        strategy_data["validation"]["status"] = validation.status
        # When the API chose the solver because a condition needed it, the plan
        # has to say so: a reader must not believe the operator picked it.
        source = (strategy_options or {}).get("strategy_code_source")
        if source:
            strategy_data["strategy_code_source"] = source

    # ---- does "not placed" mean "cannot be placed"? ---------------------
    # A heuristic that ran out of ideas is not a proof.  When cargo is left over,
    # ask what the smallest floor area any legal arrangement needs; only if that
    # already exceeds the container is the result called INFEASIBLE.  Otherwise
    # it is PARTIAL with the search marked incomplete, so nobody re-books cargo
    # that a better search might still fit.
    incompleteness = None
    # A one-side / buffer strategy deliberately shrinks the usable floor, so the
    # whole-container area bound says nothing about it: the cargo may well fit
    # and still be refused by the customer's rule.  Those plans keep the
    # validator's verdict instead of being re-labelled PARTIAL.
    if solve.unplaced and bounds is None:
        bound = floor_area_bound(
            physical, container,
            height_limit=customer_constraints.get("hard_height_limit_mm") or None,
        )
        proof = bound.proof()
        # Cargo left over is not one thing.  Three ways it happens, and they
        # must not read the same on the badge:
        #   * another rule already refused the plan (too big for the door, a
        #     one-side boundary, stacking blocked by an unverified top load) --
        #     then the verdict stands, the proof only adds evidence;
        #   * the floor area alone rules it out -- INFEASIBLE, with a number;
        #   * the floor area allows it and the search still did not find it --
        #     PARTIAL, explicitly not a proof of impossibility.
        other_errors = [
            f for f in validation.findings
            if f.severity == "error" and f.code not in ("UNPLACED", "MISSING_PLACEMENT")
        ]
        blocked_by_rule = bool(other_errors) or bool(
            {"STACK_TOP_LOAD_MISSING", "STACK_LAYERS_MISSING"}
            & {issue["code"] for issue in quality_warnings})
        if proof is not None:
            if validation.status != "INFEASIBLE":
                validation.status = "INFEASIBLE"
            validation.findings.append(ValidationFinding(
                "FLOOR_AREA_PROVEN_INSUFFICIENT", "error", proof,
                [u.get("cargo_id") for u in solve.unplaced]))
        elif not blocked_by_rule:
            validation.status = "PARTIAL"
            validation.findings.append(ValidationFinding(
                "SEARCH_INCOMPLETE", "warning",
                f"已装入 {len(solve.placements)} 件，剩余 {len(solve.unplaced)} 件"
                f"未找到位置；面积下界（{bound.required_area_m2:.2f} m²）"
                f"未超过箱底（{bound.available_area_m2:.2f} m²），"
                "因此不能判定为不可行，只表示本次搜索未完成",
                [u.get("cargo_id") for u in solve.unplaced]))
        incompleteness = {
            "proven": proof is not None,
            "verdict": "INFEASIBLE" if proof is not None else "SEARCH_INCOMPLETE",
            "placed_count": len(solve.placements),
            "unplaced_count": len(solve.unplaced),
            "unplaced_ids": [u.get("cargo_id") for u in solve.unplaced],
            "floor_bound": bound.to_dict(),
            "proof": proof,
        }

    balance = validation.balance or {}
    placed_mass = sum(wsem.mass_of(p) or 0 for p in solve.placements)
    bottom = [p for p in solve.placements if p.tier == 0]
    top = [p for p in solve.placements if p.tier > 0]
    bottom_mass = sum(wsem.mass_of(p) or 0 for p in bottom)
    top_mass = sum(wsem.mass_of(p) or 0 for p in top)
    stack_ids = sorted({p.stack_id for p in solve.placements if p.stack_id})
    layer_summary = {
        "bottom_count": len(bottom),
        "top_count": len(top),
        "bottom_mass_kg": round(bottom_mass, 3),
        "top_mass_kg": round(top_mass, 3),
        "bottom_average_kg": round(bottom_mass / len(bottom), 3) if bottom else 0.0,
        "top_average_kg": round(top_mass / len(top), 3) if top else 0.0,
        "top_to_bottom_mass_ratio": round(top_mass / bottom_mass, 4) if bottom_mass else 0.0,
        "stack_count": len(stack_ids),
        "stack_ids": stack_ids,
        "top_load_unverified_count": sum(
            1 for p in top if any("承压待确认" in warning or "TOP_LOAD_UNVERIFIED" in warning
                                  for warning in p.warnings)
        ),
        "heavy_bottom_light_top": all(
            (wsem.mass_of(p) or 0) <= (next((wsem.mass_of(b) or 0 for b in bottom
                                             if b.cargo_id in p.support_below), 0) + 1e-9)
            for p in top
        ) if top else True,
        "large_bottom_small_top": all(
            (p.length_mm * p.width_mm * p.height_mm) <= (
                next((b.length_mm * b.width_mm * b.height_mm for b in bottom
                      if b.cargo_id in p.support_below), 0) + 1e-3)
            for p in top
        ) if top else True,
    }
    if strategy_data:
        strategy_data["layer_summary"] = layer_summary
    summary = {
        "line_count": quality.line_count,
        "package_count": quality.package_count,
        "contained_item_count": sum(len(p.contained_items) for p in packages),
        "placed_count": len(solve.placements),
        "unplaced_count": len(solve.unplaced),
        "stacked_count": solve.stacked_count,
        "bottom_count": len(bottom),
        "top_count": len(top),
        "bottom_mass_kg": layer_summary["bottom_mass_kg"],
        "top_mass_kg": layer_summary["top_mass_kg"],
        "stack_count": layer_summary["stack_count"],
        "top_load_unverified_count": layer_summary["top_load_unverified_count"],
        "total_mass_kg": balance.get("total_mass_kg"),
        "manifest_mass_kg": quality.total_planning_mass_kg,
        "manifest_gross_weight_kg": quality.total_gross_weight_kg,
        "manifest_net_weight_kg": quality.total_net_weight_kg,
        "manifest_mass_basis": quality.planning_mass_basis,
        "manifest_mass_basis_label": quality.planning_mass_basis_label,
        "formal_payload_verified": quality.formal_payload_verified,
        "cg_x_mm": balance.get("cg_x_mm"),
        "cg_y_mm": balance.get("cg_y_mm"),
        "cg_z_mm": balance.get("cg_z_mm"),
        "occupied_length_mm": solve.occupied_length_mm,
        "occupied_width_mm": solve.occupied_width_mm,
        "remaining_length_mm": round(
            max(0.0, container.internal_length_mm - solve.occupied_length_mm), 1),
        "remaining_width_mm": round(
            max(0.0, container.internal_width_mm - solve.occupied_width_mm), 1),
        "max_loaded_height_mm": round(
            max((p.z + p.height_mm for p in solve.placements), default=0.0), 1),
        "remaining_height_mm": round(
            max(0.0, container.internal_height_mm
                - max((p.z + p.height_mm for p in solve.placements), default=0.0)), 1),
        "used_volume_m3": solve.used_volume_m3,
        "placed_mass_kg": round(placed_mass, 3),
        "strategy_code": strategy_data.get("strategy_code") if strategy_data else None,
        "target_width_mm": bounds.get("target_end_mm") if bounds else None,
        "buffer_width_mm": (bounds.get("buffer_end_mm") - bounds.get("buffer_start_mm")) if bounds else None,
        "reserved_width_mm": (bounds.get("width_mm") - bounds.get("reserve_start_mm")) if bounds else None,
        "actual_expansion_width_mm": strategy_data.get("actual_expansion_width_mm") if strategy_data else 0.0,
    }

    # The operator's conditions travel with the plan as a frozen echo: what was
    # asked for, and what it actually came to.  A reader must be able to tell
    # "no condition" from "condition not recorded" from "condition not met".
    conditions_echo = list((strategy_options or {}).get("conditions") or [])
    same_size_data = None
    if same_size["mode"] != "off":
        rule = LayerConfig(
            same_size_stacking=same_size["mode"],
            same_size_tolerance_mm=same_size["tolerance_mm"],
            same_size_compare_orientation=same_size["compare_orientation"])
        same_size_data = same_size_report(solve.placements, rule)
    density_data = density_report(solve.placements, dense_arrangement)

    plan = {
        "plan_version": "1.0",
        "status": validation.status,
        # Why the count on the badge is what it is: a proof of impossibility, or
        # an admission that the search stopped early.
        "incompleteness": incompleteness,
        "conditions": conditions_echo or None,
        "same_size": same_size_data,
        "density": density_data,
        "container": container.to_dict(),
        "strategy": strategy_data,
        "layer_summary": layer_summary,
        "stacking_verification": (
            (strategy_data or {}).get("validation", {}).get("verification_mode", "FORMAL")
            if strategy_data else "FORMAL"
        ),
        "cargo_coordinates": [
            {"cargo_id": p.cargo_id, "x": p.x, "y": p.y, "z": p.z,
             "length_mm": p.length_mm, "width_mm": p.width_mm, "height_mm": p.height_mm}
            for p in solve.placements
        ],
        "cargo_rotations": [
            {"cargo_id": p.cargo_id, "rotated_90": p.rotated,
             "orientation": "rotated_90" if p.rotated else "as_declared"}
            for p in solve.placements
        ],
        "stacking_relationships": [
            {"cargo_id": p.cargo_id, "supported_by": list(p.support_below), "tier": p.tier}
            for p in solve.placements
        ],
        "weight_distribution": balance,
        "center_of_gravity": {
            "x_mm": balance.get("cg_x_mm"), "y_mm": balance.get("cg_y_mm"),
            "z_mm": balance.get("cg_z_mm"), "method": balance.get("cg_method"),
            "is_estimated": balance.get("cg_is_estimated"),
        },
        "constraint_validation_results": validation.to_dict(),
        "algorithm_version": "1.0",
        "quality": quality.to_dict(),
        "manifest": [p.to_dict() for p in packages],
        "solve": solve.to_dict(),
        "validation": validation.to_dict(),
        "summary": summary,
        "loading_order": _loading_order(solve.placements),
        "stack_groups": _stack_groups(solve.placements),
        "centring": centring,
        "surplus": surplus_report(
            solve.placements, container,
            customer_constraints.get("hard_height_limit_mm")),
        "options": {
            "allow_stacking": allow_stacking,
            "strategy": strategy_data,
            "stacking_note": (
                "智能双层重量优先：重货优先下层、轻货优先上层；未录入允许顶载/堆码许可的组合仅作几何试排并标记承压待确认，不会显示为承压合格。"
                if code == TWO_LAYER_CODE else
                "多层约束求解：同底面积成链、重货在下、逐层 100% 支撑；客户层数规则（含恰好 N 层与 500mm 四层条件）与硬高度上限逐层生效。"
                if code == N_LAYER_CODE else
                "仅对明确可堆码且已确认允许顶载荷、最大层数的包装试算堆码；"
                "未确认的数据不会被当作可堆码"
            ),
        },
    }
    # A preference is only recorded when one was actually configured, so a plan
    # built without it keeps exactly the shape it had before.  ``executed`` is
    # the honest half of the contract: the N-layer solver consumes the bias,
    # the other strategies do not, and a plan must never claim otherwise.
    if preference_bias is not None:
        plan["loading_preferences"] = preference_optimizer.report(
            preference_bias, plan, container,
            strategy_code=code or None,
            executed=bool(code == N_LAYER_CODE and preference_bias.active()))

    # Additive P1 metadata.  The formal plan shape is unchanged when the opt-in
    # is off; when on, this records WHY the winner was chosen and its honest
    # executability verdict -- never a claim of sea/lashing safety.
    if candidate_selection is not None:
        def _sel_public(sel: dict) -> dict:
            keep = {k: v for k, v in sel.items() if k != "chosen"}
            keep["chosen_summary"] = {
                k: sel["chosen"][k] for k in
                ("placed_count", "placed_volume_m3") if k in sel["chosen"]
            }
            return keep

        plan["candidate_selection"] = _sel_public(candidate_selection)

    # V3.0 P2: stamp a stable content hash over the verified final plan.  It is
    # derived only from content fields (no UUID / timestamp), so a saved plan
    # reloaded from plan_json re-hashes to the same value.  Exports can compare
    # it against the stored hash for save/export consistency checks.
    from .plan_hash import compute_plan_hash

    plan["plan_hash"] = compute_plan_hash(plan)
    return plan


def plan_from_workbook(buffer: bytes, container_code: str,
                       container_overrides: dict | None = None,
                       expand_quantity: bool = False,
                       allow_stacking: bool = False,
                       strategy_options: dict | None = None) -> dict:
    """Compatibility path: parse a workbook and solve it in one call.

    Nothing routes to this any more -- both import entries go through
    ``cargo_adapter`` / ``cargo_parser`` and the confirmation gate, and this
    function skips both.  It is kept because the legacy loading tests and a few
    scripts still describe old behaviour with it; a new business entry must not
    call it, because there is no parse record, no findings and nothing for an
    operator to confirm.  ``test_v23_p01_import_gate`` fails if an API module
    starts using it again.
    """
    base = get_profile(container_code)
    container = apply_overrides(base, container_overrides)
    rows = read_cargo_rows(buffer)
    packages = build_packages(rows, expand_quantity=expand_quantity)
    return build_plan(rows, packages, container, allow_stacking=allow_stacking,
                      strategy_options=strategy_options)


def plan_from_manifest(rows: list[CargoRow], packages: list[CargoPackage],
                       container_code: str, container_overrides: dict | None = None,
                       allow_stacking: bool = False,
                       strategy_options: dict | None = None) -> dict:
    base = get_profile(container_code)
    container = apply_overrides(base, container_overrides)
    return build_plan(rows, packages, container, allow_stacking=allow_stacking,
                      strategy_options=strategy_options)
