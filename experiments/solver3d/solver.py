"""Independent 3D constructive solver with bounded multi-start search.

Design goals (task V4.3):

* real 3D candidate generation with two comparable generators: EMS and
  Extreme Points;
* allowed orientations, occupied/free-space maintenance, split/dedupe/prune,
  boundary/overlap/door/support/layer/top-load checks;
* layered ranking: P0 validator hard errors first, P1 placed count, P2 space /
  weight quality — never a weighted sum that could offset a hard violation;
* bounded time and node budget, deterministic seeds, Top-K distinct candidates;
* every candidate goes through the production Validator in ``adapter.py``.

This module is self-contained and additive.  It does not import or edit
``n_layer.py`` and does not replace the existing production solver.
"""
from __future__ import annotations

import random
import time
from typing import Any, Iterable

from .adapter import attach_validation, candidate_metrics, to_canonical_payload
from .constraints import box_from_package, check_placement, check_support_ratio, height_cap
from .models import (
    Box3D, CandidateSolution, Orientation, Placement3D, SearchConfig,
)
from .space import EMSPool, ExtremePointPool, EPS as SPACE_EPS

SOLVER3D_VERSION = "v4.1-solver3d-1"
STRATEGIES = ("ems", "extreme_points")


def _ordered_unique(items: Iterable[tuple[float, float, float]]) -> list[tuple[float, float, float]]:
    seen: set[tuple[float, float, float]] = set()
    out: list[tuple[float, float, float]] = []
    for x, y, z in items:
        key = (round(x, 3), round(y, 3), round(z, 3))
        if key not in seen:
            seen.add(key)
            out.append(key)
    return out


def _order_boxes(boxes: list[Box3D], variant: str, seed: int) -> list[Box3D]:
    if variant == "volume_desc":
        return sorted(boxes, key=lambda b: (-b.volume_mm3, -b.max_stack_layers if b.max_stack_layers else 0, b.cargo_id))
    if variant == "base_desc":
        return sorted(boxes, key=lambda b: (-b.base_area_mm2, -b.height_mm, b.cargo_id))
    if variant == "height_desc":
        return sorted(boxes, key=lambda b: (-b.height_mm, -b.volume_mm3, b.cargo_id))
    if variant == "mass_desc":
        return sorted(boxes, key=lambda b: (-(b.mass_for_planning or 0.0), -b.volume_mm3, b.cargo_id))
    if variant == "original":
        return list(boxes)
    rng = random.Random(seed)
    out = list(boxes)
    rng.shuffle(out)
    return out


def _ems_positions(pool: EMSPool, orientations: tuple[Orientation, ...],
                   placements: list[Placement3D]) -> list[tuple[float, float, float, Orientation]]:
    out: list[tuple[float, float, float, Orientation]] = []
    seen: set[tuple[float, float, float, float, float, float, bool]] = set()
    for orientation in orientations:
        for x, y, z in pool.candidate_anchors(
                orientation.length_mm, orientation.width_mm, orientation.height_mm):
            key = (x, y, z, orientation.length_mm, orientation.width_mm,
                   orientation.height_mm, orientation.rotated)
            if key not in seen:
                seen.add(key)
                out.append((x, y, z, orientation))
    return out


def _ep_positions(pool: ExtremePointPool, orientations: tuple[Orientation, ...],
                  placements: list[Placement3D], profile: Any,
                  config: SearchConfig) -> list[tuple[float, float, float, Orientation]]:
    """Extreme points + downward projection.

    Anchor points are true 3D corners from placed boxes.  For an anchor at
    ``z_anchor`` we try the highest support level not above the anchor first,
    then lower levels down to the floor: this mirrors "place and let it settle"
    while still respecting full-support and overlap checks.
    """
    out: list[tuple[float, float, float, Orientation]] = []
    seen: set[tuple[float, float, float, float, float, float, bool]] = set()
    levels = sorted({0.0, *(round(p.top_z, 3) for p in placements)}, reverse=True)
    for (ax, ay, az) in pool.anchors():
        for orientation in orientations:
            l, w, h = orientation.length_mm, orientation.width_mm, orientation.height_mm
            L = float(profile.internal_length_mm)
            W = float(profile.internal_width_mm)
            if ax + l > L + 1.0 or ay + w > W + 1.0:
                continue
            z_candidates = [az] + [lv for lv in levels if lv < az - SPACE_EPS]
            for z in z_candidates:
                key = (round(ax, 3), round(ay, 3), round(z, 3), l, w, h, orientation.rotated)
                if key in seen:
                    continue
                seen.add(key)
                out.append((round(ax, 3), round(ay, 3), round(z, 3), orientation))
    return out


def _probe_positions(pool: EMSPool | ExtremePointPool, *, strategy: str,
                     orientations: tuple[Orientation, ...],
                     placements: list[Placement3D], profile: Any,
                     config: SearchConfig) -> list[tuple[float, float, float, Orientation]]:
    if strategy == "ems":
        return _ems_positions(pool, orientations, placements)  # type: ignore[arg-type]
    return _ep_positions(pool, orientations, placements, profile, config)  # type: ignore[arg-type]


class _AttemptState:
    def __init__(self, profile: Any, config: SearchConfig, strategy: str) -> None:
        L = float(profile.internal_length_mm)
        W = float(profile.internal_width_mm)
        H = height_cap(profile, config)
        self.profile = profile
        self.config = config
        self.strategy = strategy
        self.placements: list[Placement3D] = []
        self.ems = EMSPool(L, W, H)
        self.ep = ExtremePointPool(L, W, H)
        self.nodes = 0
        self.anchors_generated = 0
        self.placed_mass = 0.0

    def add(self, box: Box3D, orientation: Orientation,
            x: float, y: float, z: float, supporters: list[str]) -> None:
        p = Placement3D(
            cargo_id=box.cargo_id, x=x, y=y, z=z,
            length_mm=orientation.length_mm,
            width_mm=orientation.width_mm,
            height_mm=orientation.height_mm,
            rotated=orientation.rotated,
            tier=len(supporters) and 1 or 0,
            support_below=list(supporters),
            mass_basis=box.mass_basis,
            gross_weight_kg=box.gross_weight_kg,
            planning_mass_kg=box.planning_mass_kg,
            source_line_id=box.source_line_id,
        )
        # derive tier from support chain height
        if supporters:
            by_id = {q.cargo_id: q for q in self.placements}
            p.tier = max((by_id[s].tier + 1 for s in supporters if s in by_id), default=1)
        self.placements.append(p)
        self.ems.occupy(p.space)
        self.ep.add(p)
        self.ep.prune(self.placements)
        self.placed_mass += float(box.mass_for_planning or 0.0)


def _placement_score(x: float, y: float, z: float, orientation: Orientation,
                     diag: dict[str, Any], config: SearchConfig,
                     profile: Any) -> tuple[Any, ...]:
    """Lexicographic local score for choosing among legal poses for one item.

    No weighted sum: floor first, then low z, then near the loading origin,
    then full support / no bridge.  ``preferred_height_mm`` is only a search
    preference and never overrides a hard constraint.
    """
    on_floor = 0 if z <= SPACE_EPS else 1
    support_ratio = float(diag.get("support_ratio", 1.0 if on_floor == 0 else 0.0))
    gap = float(diag.get("support_gap_mm", 0.0) or 0.0)
    pref_penalty = 0
    if config.preferred_height_mm is not None:
        pref_penalty = 1 if z + orientation.height_mm > float(config.preferred_height_mm) + 0.5 else 0
    return (
        on_floor,                # prefer ground layer
        pref_penalty,
        round(z, 2),
        round(x, 2),
        round(y, 2),
        1 if orientation.rotated else 0,
        -round(support_ratio, 4),
        1 if gap > 1.0 else 0,
        round(gap, 2),
    )


def _run_attempt(boxes: list[Box3D], profile: Any, config: SearchConfig,
                 strategy: str, order_variant: str, seed: int,
                 *, deadline: float) -> tuple[CandidateSolution, list[Box3D]]:
    ordered = _order_boxes(boxes, order_variant, seed)
    state = _AttemptState(profile, config, strategy)
    box_by_id = {b.cargo_id: b for b in boxes}
    unplaced: list[dict[str, Any]] = []
    deadline_hit = False
    for box in ordered:
        if box.invalid_dims:
            unplaced.append({"cargo_id": box.cargo_id, "code": "MISSING_DIMENSION",
                             "reason": "数据不完整（尺寸缺失）"})
            continue
        if time.perf_counter() >= deadline:
            deadline_hit = True
            unplaced.append({"cargo_id": box.cargo_id, "code": "TIME_LIMIT_REACHED",
                             "reason": "达到时间预算，未继续搜索"})
            continue
        if config.max_nodes and state.nodes >= config.max_nodes:
            deadline_hit = True
            unplaced.append({"cargo_id": box.cargo_id, "code": "NODE_LIMIT_REACHED",
                             "reason": "达到节点预算，未继续搜索"})
            continue
        mass = float(box.mass_for_planning or 0.0)
        max_payload = float(getattr(profile, "max_payload_kg", 0) or 0)
        if max_payload > 0 and state.placed_mass + mass > max_payload + SPACE_EPS:
            unplaced.append({"cargo_id": box.cargo_id, "code": "OVER_PAYLOAD",
                             "reason": "超过柜型允许载重"})
            continue
        orientations = box.orientations() if config.allow_rotate else (box.orientation(False),)
        # Filter orientations that can never fit the container / door.
        L = float(profile.internal_length_mm)
        W = float(profile.internal_width_mm)
        H = height_cap(profile, config)
        door_w = float(profile.door_width_mm)
        feasible_orients = []
        for o in orientations:
            if o.length_mm > L + 1.0 or o.width_mm > W + 1.0 or o.height_mm > H + 1.0:
                continue
            horizontal = min(o.length_mm, o.width_mm) if box.can_rotate_90 else o.width_mm
            if horizontal > door_w + 0.5:
                continue
            feasible_orients.append(o)
        if not feasible_orients:
            unplaced.append({"cargo_id": box.cargo_id, "code": "TOO_LARGE",
                             "reason": "尺寸超过柜内空间或门洞限制"})
            continue
        orientations = tuple(feasible_orients)
        if strategy == "ems":
            positions = _ems_positions(state.ems, orientations, state.placements)
        else:
            positions = _ep_positions(state.ep, orientations, state.placements, profile, config)
        state.anchors_generated += len(positions)
        best: tuple[tuple[Any, ...], float, float, float, Orientation, list[str], dict[str, Any]] | None = None
        for x, y, z, orientation in positions:
            if config.max_nodes and state.nodes >= config.max_nodes:
                deadline_hit = True
                break
            state.nodes += 1
            ok, _code, supporters, diag = check_placement(
                placements=state.placements,
                box=box,
                box_by_id=box_by_id,
                orientation=orientation,
                x=x, y=y, z=z,
                profile=profile,
                config=config,
            )
            if not ok:
                continue
            score = _placement_score(x, y, z, orientation, diag, config, profile)
            if best is None or score < best[0]:
                best = (score, x, y, z, orientation, supporters, diag)
        if best is None:
            if deadline_hit:
                unplaced.append({"cargo_id": box.cargo_id, "code": "TIME_LIMIT_REACHED",
                                 "reason": "达到时间/节点预算，未找到合法落位"})
            else:
                unplaced.append({"cargo_id": box.cargo_id, "code": "NO_FEASIBLE_POSITION",
                                 "reason": "当前 3D 候选空间中无满足约束的落位"})
            continue
        _, x, y, z, orientation, supporters, _diag = best
        state.add(box, orientation, x, y, z, supporters)
    elapsed = max(0.0, time.perf_counter() - (deadline - max(0.0, config.time_limit_s)))
    constraint_checks = _constraint_checks(state.placements, boxes, profile, config, unplaced)
    solution = CandidateSolution(
        strategy=strategy, seed=seed, order_variant=order_variant,
        placements=list(state.placements), unplaced=unplaced,
        elapsed_s=elapsed, nodes=state.nodes,
        anchors_generated=state.anchors_generated,
        search_meta={
            "config": config.public_dict(),
            "strategy": strategy,
            "order_variant": order_variant,
            "seed": seed,
            "nodes": state.nodes,
            "anchors_generated": state.anchors_generated,
            "ems_splits": state.ems.splits,
            "ems_prunes": state.ems.prunes,
            "ep_pruned": state.ep.pruned,
            "deadline_hit": deadline_hit,
            "occupancy_boxes": len(state.placements),
        },
        constraint_checks=constraint_checks,
        solver3d_version=SOLVER3D_VERSION,
    )
    return solution, ordered


def _constraint_checks(placements: list[Placement3D], boxes: list[Box3D],
                       profile: Any, config: SearchConfig,
                       unplaced: list[dict[str, Any]]) -> dict[str, Any]:
    box_by_id = {b.cargo_id: b for b in boxes}
    layer_ok, layer_code = check_support_ratio(placements, box_by_id, config)
    total_mass = sum(float(p.planning_mass_kg or p.gross_weight_kg or 0.0) for p in placements)
    payload_limit = float(getattr(profile, "max_payload_kg", 0) or 0)
    max_z = max((p.top_z for p in placements), default=0.0)
    cap = height_cap(profile, config)
    return {
        "solver_enforced": [
            "container_bounds", "no_overlap", "support_coverage_and_center",
            "door_width", "verified_stack_data", "cumulative_top_load",
            "max_stack_layers", "payload_limit", "hard_height_limit",
            "stack_compatibility", "same_size", "support_ratio_threshold",
        ],
        "support_and_layers_ok": layer_ok,
        "support_and_layers_code": layer_code or None,
        "payload_ok": total_mass <= payload_limit + SPACE_EPS if payload_limit > 0 else None,
        "height_limit_mm": round(cap, 2),
        "max_height_mm": round(max_z, 2),
        "height_within_limit": max_z <= cap + 1.0,
        "support_ratio_threshold": config.support_ratio_threshold,
        "hard_height_limit_mm": config.hard_height_limit_mm,
        "preferred_height_mm": config.preferred_height_mm,
        "stack_compatibility_active": bool(config.stack_compatibility),
        "unplaced_codes": sorted({str(u.get("code")) for u in unplaced}),
        "note": "Solver 自检结果仅供诊断；合法性以生产 Validator 为准。",
    }


def _candidate_sort_key(candidate: CandidateSolution) -> tuple[Any, ...]:
    v = candidate.validator
    hard = len(v.get("hard_error_codes") or [])
    customer = len(v.get("customer_error_codes") or [])
    passed = bool(v.get("passed"))
    m = candidate.metrics
    floor = float(m.get("floor_utilization") or 0.0)
    volume = float(m.get("volume_utilization") or 0.0)
    stack_quality = 0 if (candidate.constraint_checks.get("support_and_layers_code") is None) else 1
    weight = m.get("weight_distribution") or {}
    cog_penalty = 0
    if weight.get("within_limits") is False:
        cog_penalty = 1
    # Lexicographic: P0 hard errors absolutely first; never a weighted sum.
    return (
        0 if passed else 1,
        hard,
        customer,
        len(v.get("fill_codes") or []),
        -candidate.placed_count,
        -floor,
        -volume,
        stack_quality,
        cog_penalty,
        candidate.layout_signature(),
    )


def solve_3d(
    packages: list[Any],
    profile: Any,
    *,
    config: SearchConfig | None = None,
    constraints: dict[str, Any] | None = None,
    solver_options: dict[str, Any] | None = None,
    validator_fn: Any | None = None,
    top_k: int | None = None,
) -> dict[str, Any]:
    """Run the independent 3D solver and validate every candidate.

    ``constraints`` uses the same keys as ``validator.validate(constraints=...)``.
    Only supported keys are mapped into solver search constraints; unsupported
    keys stay recorded in adapter output and are never silently claimed.
    """
    cfg = config or SearchConfig()
    if constraints:
        if constraints.get("hard_height_limit_mm") is not None:
            cfg = _replace(cfg, hard_height_limit_mm=float(constraints["hard_height_limit_mm"]))
        if constraints.get("preferred_height_mm") is not None:
            cfg = _replace(cfg, preferred_height_mm=float(constraints["preferred_height_mm"]))
        if constraints.get("support_ratio_threshold") is not None:
            cfg = _replace(cfg, support_ratio_threshold=float(constraints["support_ratio_threshold"]))
        if constraints.get("stack_compatibility"):
            cfg = _replace(cfg, stack_compatibility=dict(constraints["stack_compatibility"]))
        if constraints.get("group_prefixes"):
            cfg = _replace(cfg, group_prefixes=tuple(str(x) for x in constraints["group_prefixes"]))
        if constraints.get("same_size"):
            cfg = _replace(cfg, same_size=dict(constraints["same_size"]))
        if "enforce_exact_layers" in constraints:
            cfg = _replace(cfg, enforce_exact_layers=bool(constraints["enforce_exact_layers"]))
    if solver_options:
        # Record only; options such as prefer_same_container_same_name are
        # search preferences not yet implemented by this prototype and must not
        # be claimed as executed.
        pass
    if top_k is not None:
        cfg = _replace(cfg, top_k=max(1, int(top_k)))

    boxes = [box_from_package(p) for p in packages]
    start = time.perf_counter()
    deadline = start + max(0.1, float(cfg.time_limit_s))
    strategies = STRATEGIES if cfg.strategy == "compare" else (cfg.strategy,)
    if any(s not in STRATEGIES for s in strategies):
        raise ValueError(f"unknown 3D solver strategy: {cfg.strategy}")

    attempts: list[CandidateSolution] = []
    variants = list(cfg.order_variants or ("original",))
    remaining_budget = max(1, int(cfg.max_attempts))
    for strategy in strategies:
        for vi, variant in enumerate(variants):
            if remaining_budget <= 0 or time.perf_counter() >= deadline:
                break
            seed = int(cfg.seed) + vi
            sol, _ = _run_attempt(boxes, profile, cfg, strategy, variant, seed,
                                  deadline=deadline)
            attach_validation(sol, packages, profile, cfg,
                              constraints=constraints, validator_fn=validator_fn)
            attempts.append(sol)
            remaining_budget -= 1
    # De-duplicate by layout signature, keeping the best-ranked copy.
    attempts.sort(key=_candidate_sort_key)
    unique: list[CandidateSolution] = []
    seen_layouts: set[tuple[Any, ...]] = set()
    for sol in attempts:
        sig = sol.layout_signature()
        if sig in seen_layouts:
            continue
        seen_layouts.add(sig)
        unique.append(sol)
    legal = [s for s in unique if s.validator_passed]
    rejected = [s for s in unique if not s.validator_passed]
    legal.sort(key=_candidate_sort_key)
    rejected.sort(key=_candidate_sort_key)
    top = legal[: max(1, int(cfg.top_k))]
    top_payload = []
    for sol in top:
        d = sol.to_dict()
        d["display_status"] = "DELIVERABLE" if sol.delivery_eligible else "LOCAL_FEASIBLE_DIAGNOSTIC"
        d["canonical_preview"] = to_canonical_payload(
            sol, packages, profile, container_code=getattr(profile, "code", None))
        top_payload.append(d)
    rejected_payload = []
    for sol in rejected[: max(1, int(cfg.top_k))]:
        d = sol.to_dict(include_placements=False)
        d["display_status"] = "VALIDATOR_REJECTED"
        rejected_payload.append(d)
    total_elapsed = time.perf_counter() - start
    return {
        "module": "simple_packing_solver3d",
        "solver3d_version": SOLVER3D_VERSION,
        "config": cfg.public_dict(),
        "input_count": len(packages),
        "strategies_run": list(strategies),
        "attempts": len(attempts),
        "unique_candidates": len(unique),
        "legal_candidate_count": len(legal),
        "delivery_eligible_candidate_count": sum(1 for s in legal if s.delivery_eligible),
        "candidates": top_payload,
        "legal_candidates": top_payload,
        "rejected_candidates": rejected_payload,
        "best": top_payload[0] if top_payload else None,
        "constraints_passed": dict(constraints or {}),
        "solver_options_received": dict(solver_options or {}),
        "solver_options_not_implemented": sorted(set((solver_options or {}).keys())),
        "total_elapsed_s": round(total_elapsed, 4),
        "is_authoritative_plan": False,
        "authority_note": ("solver3d 只生成候选；合法性来自生产 Validator，"
                           "正式保存仍须走既有 Plan 生命周期。"),
    }


def _replace(cfg: SearchConfig, **changes: Any) -> SearchConfig:
    from dataclasses import replace
    return replace(cfg, **changes)
