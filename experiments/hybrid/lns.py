"""Algorithm fusion · 2D Seed Pool + LNS Destroy & Repair.

This additive module implements the V1.0 fusion task without touching
``n_layer.py``, ``validator.py`` or Canonical Plan core:

* ``build_seed_pool`` generates diverse 2D initial layouts through the existing
  ``solve_full_load`` search controls (same input, same constraints, shared
  budget), deduplicated by layout fingerprint.
* ``correlation_destroy`` is the fourth Destroy operator: it removes a set of
  items related to an unplaced cargo by footprint similarity, support level and
  mass, plus the cascade of items depending on them.
* ``two_d_local_repair`` reuses the mature 2D MaxRects machinery through the
  single isolated adapter ``two_d_repair_adapter.py`` (the ONLY module that
  imports ``n_layer._split_free`` / ``_prune`` / ``_placement_score``) to propose a
  local floor re-layout of removed + unplaced cargo; every proposed pose is
  then checked by the 3D ``check_placement`` before it can enter the state.
* ``lns_optimize`` combines four Destroy operators with three Repair strategies
  (EMS, Extreme Points, 2D local re-layout) under a bounded budget; every
  resulting candidate goes through the authoritative production Validator.

All results remain ``is_authoritative_plan=False``.
"""
from __future__ import annotations

import hashlib
import json
import random
import time
from typing import Any, Iterable

from experiments.solver3d.constraints import EPS, check_placement
from experiments.solver3d.models import Box3D, CandidateSolution, Placement3D, SearchConfig
from experiments.solver3d.solver import _AttemptState, _order_boxes
from .operators import (
    DESTROY_OPERATORS, OperatorStats, _apply_removal, _cascade,
    _feasible_orientations, _insert_one, _rebuild_state,
    blocker_removal, region_destroy, stack_removal,
)
from .operators import _overlap_volume
from .pareto import layered_rank
from .seed_adapter import normalize_rows, seed_from_2d, to_production_packages
from .shared_validation import (
    build_search_config, build_shared_constraints, evaluate_candidate,
    make_shared_validator,
)
from . import two_d_repair_adapter as _2d_adapter

FUSION_VERSION = "v5.0-fusion-lns-1"
LNS_DESTROY_OPERATORS = DESTROY_OPERATORS + ("correlation_destroy", "exact_blocker_destroy")
REPAIR_OPERATORS = ("2d_local_repack", "ems", "extreme_points")


def _hash(data: Any) -> str:
    raw = json.dumps(data, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def cargo_rows_fingerprint(rows: list[dict[str, Any]]) -> str:
    """Identity + dimension + mass + top-load + stack evidence fingerprint."""
    keys = (
        "cargo_id", "package_id", "source_line_id", "source_row",
        "length_mm", "width_mm", "height_mm", "gross_weight_kg",
        "planning_mass_kg", "gross_weight_basis", "declared_top_load_kg",
        "max_top_load_kg", "stackable", "fragile", "max_stack_layers",
        "can_rotate_90", "priority",
    )
    return _hash([{k: r.get(k) for k in keys} for r in rows])


def layout_fingerprint(candidate: CandidateSolution) -> str:
    return _hash(list(candidate.layout_signature()))


def _clone_state(state: _AttemptState, boxes: dict[str, Box3D],
                 profile: Any, config: SearchConfig) -> _AttemptState:
    out = _AttemptState(profile, config, state.strategy)
    for p in state.placements:
        # Always use the ORIGINAL Box3D (unrotated dimensions).  Rebuilding a
        # Box3D from already-rotated Placement3D dimensions and applying
        # orientation(p.rotated) again double-rotates the footprint and causes
        # ORIENTATION_MISMATCH / OVERLAP in the authoritative Validator.
        box = boxes.get(p.cargo_id) or Box3D(
            cargo_id=p.cargo_id, length_mm=p.length_mm, width_mm=p.width_mm,
            height_mm=p.height_mm, mass_basis=p.mass_basis,
            gross_weight_kg=p.gross_weight_kg, planning_mass_kg=p.planning_mass_kg,
            source_line_id=p.source_line_id,
        )
        out.add(box, box.orientation(p.rotated), p.x, p.y, p.z, list(p.support_below))
    return out


def _free_floor_rects(placements: Iterable[Placement3D], profile: Any) -> list[tuple[float, float, float, float]]:
    """Thin compatibility wrapper around the isolated 2D repair adapter."""
    return _2d_adapter.free_floor_rects(placements, profile)


def _two_d_floor_proposals(
    boxes: list[Box3D], free: list[tuple[float, float, float, float]],
    profile: Any, config: SearchConfig,
) -> list[list[tuple[Box3D, float, float, float, bool]]]:
    """Thin compatibility wrapper around the isolated 2D repair adapter."""
    return _2d_adapter.floor_proposals(boxes, free, profile, config)


def two_d_local_repair(
    state: _AttemptState, boxes: dict[str, Box3D], to_insert: list[Box3D],
    profile: Any, config: SearchConfig, stats: OperatorStats, deadline: float,
    *, seed: int = 1,
) -> tuple[list[dict[str, Any]], bool]:
    """Re-layout removed + unplaced cargo with 2D MaxRects, then verify in 3D.

    Returns ``(unplaced, used_2d_repack)``.  The caller's ``state`` is only
    mutated when a full 2D proposal survives every 3D ``check_placement``.
    """
    stats.repair_calls += 1
    stats.two_d_repair_calls += 1
    candidates = [b for b in to_insert if not b.invalid_dims]
    if not candidates:
        return [], False
    free = _free_floor_rects(state.placements, profile)
    proposals = _two_d_floor_proposals(candidates, free, profile, config)
    stats.two_d_proposals += len(proposals)
    # Biggest floor coverage first: the hard cases need the 2D re-layout most.
    proposals.sort(key=lambda p: -sum(b.base_area_mm2 for b, *_ in p))
    for proposal in proposals[:12]:
        if time.monotonic() >= deadline:
            stats.deadline_hit = True
            break
        trial = _clone_state(state, boxes, profile, config)
        ordered = sorted(proposal, key=lambda item: (-item[0].volume_mm3, item[0].cargo_id))
        placed_map: dict[str, Placement3D] = {}
        ok = True
        for box, x, y, rotated in ordered:
            o = box.orientation(rotated)
            ok_p, _code, supporters, _diag = check_placement(
                placements=trial.placements, box=box, box_by_id=boxes,
                orientation=o, x=x, y=y, z=0.0, profile=profile, config=config,
            )
            if not ok_p:
                ok = False
                break
            stats.nodes += 1
            stats.anchors_generated += 1
            trial.add(boxes.get(box.cargo_id, box), o, x, y, 0.0, supporters)
            placed_map[box.cargo_id] = trial.placements[-1]
        if not ok:
            continue
        # 2D layer stacking on top of aligned footprints (the mature 2D
        # vertical strategy), still verified item-by-item by check_placement.
        remaining = [b for b in candidates if b.cargo_id not in placed_map]
        stacked: set[str] = set()
        for box in sorted(remaining, key=lambda b: (-b.volume_mm3, b.cargo_id)):
            best = None
            for o in _feasible_orientations(box, profile, config):
                for base in trial.placements:
                    if o.length_mm > base.length_mm + EPS or o.width_mm > base.width_mm + EPS:
                        continue
                    area = float(base.length_mm * base.width_mm)
                    footprint_sim = 1.0 - min(1.0, abs(area - o.length_mm * o.width_mm) / max(area, 1.0))
                    score = (-round(footprint_sim, 4), round(base.top_z, 2),
                             round(base.x, 2), round(base.y, 2), o.rotated)
                    if best is None or score < best[0]:
                        best = (score, base.x, base.y, base.top_z, o)
            if best is None:
                continue
            _, x, y, z, o = best
            ok_p, _code, supporters, _diag = check_placement(
                placements=trial.placements, box=box, box_by_id=boxes,
                orientation=o, x=x, y=y, z=z, profile=profile, config=config,
            )
            if not ok_p:
                continue
            stats.nodes += 1
            stats.anchors_generated += 1
            trial.add(boxes.get(box.cargo_id, box), o, x, y, z, supporters)
            placed_map[box.cargo_id] = trial.placements[-1]
            stacked.add(box.cargo_id)
        # Anything not placed by the 2D pass (including boxes skipped while
        # generating the proposal) is still tried by 3D EMS/EP.
        remaining = [b for b in candidates if b.cargo_id not in placed_map]
        extra: list[dict[str, Any]] = []
        for box in remaining:
            code = _insert_one(trial, box, boxes, profile, config, stats, deadline)
            if code is not None:
                extra.append({"cargo_id": box.cargo_id, "code": code,
                              "reason": f"2D 局部重排后 EMS 补位失败：{code}"})
        # Commit only when this 2D+3D repair is at least as good as the state
        # we started from (never silently drop cargo).
        if len(trial.placements) < len(state.placements):
            continue
        state.placements[:] = trial.placements
        state.ems = trial.ems
        state.ep = trial.ep
        state.placed_mass = trial.placed_mass
        stats.two_d_accepted += 1
        stats.items_inserted += len(candidates) - len(extra)
        return extra, True
    # Fallback: ordinary 3D EMS/EP repair.
    ordered = _order_boxes(list(to_insert), "volume_desc", seed)
    unplaced: list[dict[str, Any]] = []
    for box in ordered:
        code = _insert_one(state, box, boxes, profile, config, stats, deadline)
        if code is not None:
            unplaced.append({"cargo_id": box.cargo_id, "code": code,
                             "reason": f"Destroy & Repair 未找到合法落位：{code}"})
    return unplaced, False


def correlation_destroy(
    placements: list[Placement3D], unplaced: list[dict[str, Any]],
    boxes: dict[str, Box3D], profile: Any, config: SearchConfig,
    strategy: str, rng: random.Random, max_remove: int,
    stats: OperatorStats,
) -> tuple[list[Placement3D], list[Box3D]]:
    """Remove cargo related to an unplaced item by footprint/size/mass/support."""
    stats.correlation_destroy_calls += 1
    targets = sorted(
        (boxes[u["cargo_id"]] for u in unplaced
         if u.get("cargo_id") in boxes and not boxes[u["cargo_id"]].invalid_dims),
        key=lambda b: (-b.volume_mm3, b.cargo_id),
    )
    if not targets or not placements:
        return placements, []
    target = targets[rng.randrange(min(3, len(targets)))]
    target_area = max(1.0, target.base_area_mm2)
    target_levels = sorted({0.0, *(round(p.top_z, 2) for p in placements)})
    level = min(target_levels, key=lambda z: abs(z - (target.height_mm if target_levels else 0.0)))
    scores: list[tuple[float, str]] = []
    for p in placements:
        box = boxes.get(p.cargo_id)
        area = float(p.length_mm * p.width_mm)
        size_sim = 1.0 - min(1.0, abs(area - target_area) / max(target_area, area))
        dz = abs(p.top_z - level)
        level_sim = 1.0 - min(1.0, dz / max(1.0, float(profile.internal_height_mm)))
        mass_sim = 0.0
        if box and target.mass_for_planning and box.mass_for_planning:
            mass_sim = 1.0 - min(1.0, abs(box.mass_for_planning - target.mass_for_planning)
                                 / max(target.mass_for_planning, box.mass_for_planning))
        score = 0.55 * size_sim + 0.30 * level_sim + 0.15 * mass_sim
        scores.append((score, p.cargo_id))
    scores.sort(key=lambda x: (-x[0], x[1]))
    seeds = [cid for _, cid in scores[:max(1, min(max_remove, len(scores)))]]
    remove_ids = _cascade(placements, seeds)
    kept, removed = _apply_removal(placements, remove_ids)
    stats.items_removed += len(removed)
    return kept, [boxes.get(p.cargo_id) or Box3D(
        cargo_id=p.cargo_id, length_mm=p.length_mm, width_mm=p.width_mm,
        height_mm=p.height_mm, mass_basis=p.mass_basis,
        gross_weight_kg=p.gross_weight_kg, planning_mass_kg=p.planning_mass_kg,
        source_line_id=p.source_line_id) for p in removed]


def exact_blocker_destroy(
    placements: list[Placement3D], unplaced: list[dict[str, Any]],
    boxes: dict[str, Box3D], profile: Any, config: SearchConfig,
    strategy: str, rng: random.Random, max_remove: int,
    stats: OperatorStats, *, deterministic: bool = False,
) -> tuple[list[Placement3D], list[Box3D]]:
    """Remove the exact minimal set of placed items blocking an unplaced target.

    Unlike the coarse sweep in ``blocker_removal``, this enumerates candidate
    poses of an unplaced cargo and scores each pose by the cascade size of
    overlapping placed cargo.  It is the bridge that lets 2D local re-layout
    free a contiguous floor patch for a large unplaced item.
    """
    stats.exact_blocker_destroy_calls += 1
    targets = sorted(
        (boxes[u["cargo_id"]] for u in unplaced
         if u.get("cargo_id") in boxes and not boxes[u["cargo_id"]].invalid_dims),
        key=lambda b: (-b.volume_mm3, b.cargo_id),
    )
    if not targets or not placements:
        return placements, []
    target = targets[rng.randrange(min(3, len(targets)))]
    L, W = float(profile.internal_length_mm), float(profile.internal_width_mm)
    # Floor-column blocker release: enumerate candidate floor footprints of an
    # unplaced cargo and pick the pose that frees the smallest cascade of
    # placed cargo across all vertical levels.  All final poses are still
    # verified by 3D check_placement + the production Validator.
    options: list[tuple[tuple[int, float, float], set[str]]] = []
    for o in _feasible_orientations(target, profile, config)[:1]:
        xs = list(range(0, max(1, int(L - o.length_mm) + 1), 200))
        ys = list(range(0, max(1, int(W - o.width_mm) + 1), 150))
        for x in xs:
            for y in ys:
                hits = [p.cargo_id for p in placements
                        if p.x < x + o.length_mm - 1 and p.x + p.length_mm > x + 1
                        and p.y < y + o.width_mm - 1 and p.y + p.width_mm > y + 1]
                if not hits or len(hits) > max_remove:
                    continue
                rid = _cascade(placements, hits)
                if len(rid) > max_remove:
                    continue
                freed = sum(float(p.length_mm * p.width_mm)
                            for p in placements if p.cargo_id in rid)
                options.append(((len(rid), float(x), float(y), -freed), rid))
    if not options:
        return placements, []
    options.sort(key=lambda item: item[0])
    chosen = options[0] if deterministic else options[rng.randrange(min(8, len(options)))]
    kept, removed = _apply_removal(placements, chosen[1])
    stats.items_removed += len(removed)
    return kept, [_box_for(p, boxes) for p in removed]


def select_move_neighbours(
    placements: list[Placement3D], boxes: dict[str, Box3D], profile: Any,
    seed_placements: list[Placement3D], *, limit: int = 4, pad_mm: float = 400.0,
) -> list[Placement3D]:
    """Ground items next to the freed patch that 2D re-layout may relocate.

    Without this, Destroy & Repair only reinserts removed cargo and leaves
    every surviving seeded coordinate untouched, which is Add-only in
    disguise.  Cascade keeps the support chains of the chosen movers intact.
    """
    seeds = [p for p in seed_placements if p.z <= EPS]
    if not seeds:
        return []
    ground = [p for p in placements if p.z <= EPS]
    chosen: list[tuple[float, str]] = []
    for p in ground:
        best = None
        for s in seeds:
            ox = min(p.x + p.length_mm, s.x + s.length_mm + pad_mm) - max(p.x, s.x - pad_mm)
            oy = min(p.y + p.width_mm, s.y + s.width_mm + pad_mm) - max(p.y, s.y - pad_mm)
            if ox > 0 and oy > 0:
                best = ox * oy if best is None or ox * oy > best else best
        if best is not None:
            chosen.append((best, p.cargo_id))
    chosen.sort(key=lambda item: (-item[0], item[1]))
    ids = _cascade(placements, [cid for _, cid in chosen[:limit]])
    return [p for p in placements if p.cargo_id in ids]


def _release_movers(
    source_placements: list[Placement3D], kept: list[Placement3D],
    removed: list[Box3D], boxes: dict[str, Box3D], profile: Any,
    stats: OperatorStats,
) -> tuple[list[Placement3D], list[Box3D]]:
    """Free neighbouring ground cargo so 2D local re-layout can move it."""
    removed_ids = {b.cargo_id for b in removed}
    seeds = [p for p in source_placements if p.cargo_id in removed_ids]
    movers = select_move_neighbours(kept, boxes, profile, seeds)
    if not movers:
        return kept, []
    kept, _ = _apply_removal(kept, {p.cargo_id for p in movers})
    stats.items_moved_by_2d += len(movers)
    return kept, [_box_for(p, boxes) for p in movers]


def _box_for(p: Placement3D, boxes: dict[str, Box3D]) -> Box3D:
    return boxes.get(p.cargo_id) or Box3D(
        cargo_id=p.cargo_id, length_mm=p.length_mm, width_mm=p.width_mm,
        height_mm=p.height_mm, mass_basis=p.mass_basis,
        gross_weight_kg=p.gross_weight_kg, planning_mass_kg=p.planning_mass_kg,
        source_line_id=p.source_line_id,
    )


def _add_lns_stat_fields(stats: OperatorStats) -> None:
    defaults = {
        "correlation_destroy_calls": 0, "exact_blocker_destroy_calls": 0,
        "two_d_repair_calls": 0,
        "two_d_proposals": 0, "two_d_accepted": 0,
        "seed_pool_variants": 0, "layout_changes": 0, "lateral_moves": 0,
        "items_moved_by_2d": 0,
    }
    for key, value in defaults.items():
        if not hasattr(stats, key):
            setattr(stats, key, value)


def build_seed_pool(
    rows: list[dict[str, Any]], profile: Any, container_code: str,
    constraints: dict[str, Any], validator_fn: Any,
    *, budget_s: float, rules: dict[str, Any] | None = None,
    variants: int = 3, seed: int = 1, stack_policy: str | None = None,
) -> tuple[list[Any], list[CandidateSolution]]:
    """Diverse 2D initial layouts from the same production 2D solver."""
    from .orchestrator import _seed_2d, seed_options

    b = max(0.2, float(budget_s))
    per_variant = max(0.15, b / max(1, variants))
    seen: set[tuple[Any, ...]] = set()
    states: list[Any] = []
    candidates: list[CandidateSolution] = []
    for i in range(max(1, variants)):
        opts = seed_options(per_variant)
        opts["alns_seed"] = int(seed) + i * 101
        opts["search_restarts"] = (0, 20, 60)[i % 3]
        opts["odd_group_mode"] = "pair_only" if i % 2 == 0 else "triple_first"
        if stack_policy is not None:
            opts["stack_policy"] = stack_policy
        try:
            st = _seed_2d(rows, profile, container_code, constraints, validator_fn,
                          options=opts, rules=rules)
        except ValueError:
            continue
        cand = st.baseline_candidate
        sig = cand.layout_signature()
        if sig in seen:
            continue
        seen.add(sig)
        states.append(st)
        candidates.append(cand)
    return states, candidates


def lns_optimize(
    seed_state: Any, pool: Any, profile: Any, config: SearchConfig,
    constraints: dict[str, Any], validator_fn: Any,
    stats: OperatorStats, deadline: float, *,
    seed: int = 1, max_iterations: int = 24,
    preference_context: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Large Neighborhood Search over 4 Destroy x 3 Repair combinations."""
    _add_lns_stat_fields(stats)
    rows = seed_state.rows
    priority = {str(r["cargo_id"]): int(r.get("priority") or 0) for r in rows}
    pref_ctx = preference_context or {}
    _rank_kwargs = {
        "preference_rules": pref_ctx.get("preference_rules"),
        "rows_by_id": pref_ctx.get("rows_by_id"),
        "profile": pref_ctx.get("profile"),
    }
    def _rank(cand: Any) -> tuple[Any, ...]:
        return layered_rank(cand, priority, **_rank_kwargs)
    rng = random.Random(seed)
    boxes = seed_state.boxes
    current = pool.ranked()[0]
    history: list[dict[str, Any]] = []
    # V5.1.1 TD10: per-iteration guard reserves time for destroy + repair +
    # authoritative validation, so nested loops cannot overrun the deadline.
    guard = min(0.16, max(0.04, 0.06 * float(config.time_limit_s)))

    # LNS best-destroy initialisation: one deterministic minimal-cascade probe
    # paired with the 2D local re-layout, before randomised exploration.
    if current.unplaced and time.monotonic() + guard < deadline:
        st0 = _rebuild_state([Placement3D(**p.to_dict()) for p in current.placements],
                             boxes, profile, config, "hybrid_destroy_repair")
        kept, removed = exact_blocker_destroy(
            st0.placements, list(current.unplaced), boxes, profile, config,
            "hybrid_destroy_repair", rng, 10, stats, deterministic=True)
        if removed:
            stats.operator_sequence.append("exact_blocker_destroy+2d_local_repack")
            kept, movers = _release_movers(st0.placements, kept, removed, boxes, profile, stats)
            rebuilt = _rebuild_state(kept, boxes, profile, config, "hybrid_destroy_repair")
            to_insert = [_box_for(p, boxes) for p in removed] + movers + [
                boxes[str(u["cargo_id"])] for u in current.unplaced
                if str(u.get("cargo_id")) in boxes]
            unplaced, used_2d = two_d_local_repair(
                rebuilt, boxes, to_insert, profile, config, stats, deadline, seed=seed)
            cand = CandidateSolution(
                strategy="hybrid_destroy_repair", seed=seed,
                order_variant="best_destroy:exact_blocker_destroy:2d_local_repack",
                placements=list(rebuilt.placements), unplaced=unplaced,
                elapsed_s=max(0.0, time.monotonic() - (deadline - config.time_limit_s)),
                nodes=stats.nodes, anchors_generated=stats.anchors_generated,
                search_meta={"destroy_operator": "exact_blocker_destroy",
                             "repair_operator": "2d_local_repack",
                             "used_2d_repack": used_2d,
                             "input_rows_fingerprint": cargo_rows_fingerprint(rows),
                             "constraints_fingerprint": getattr(validator_fn, "fingerprint", "")},
            )
            evaluate_candidate(cand, seed_state.packages, profile, validator_fn)
            pool.add(cand, strategy="hybrid_destroy_repair")
            if _rank(cand) <= _rank(current):
                current = cand
            history.append({
                "iteration": 0, "destroy": "exact_blocker_destroy",
                "repair": "2d_local_repack", "removed": len(removed),
                "placed_after": cand.placed_count, "layout_changed": True,
                "accepted": current is cand, "used_2d_repack": used_2d,
                "layout_fingerprint": layout_fingerprint(cand),
            })

    from .task_guard import check_cancelled
    for it in range(max_iterations):
        check_cancelled()
        if time.monotonic() + guard >= deadline:
            stats.deadline_hit = True
            break
        stats.iterations += 1
        op = LNS_DESTROY_OPERATORS[(it + seed) % len(LNS_DESTROY_OPERATORS)]
        repair_op = ("2d_local_repack" if op == "exact_blocker_destroy"
                     else REPAIR_OPERATORS[(it + seed) % len(REPAIR_OPERATORS)])
        max_remove = (10 + (it % 3)) if op == "exact_blocker_destroy" else (
            1 + (it % 4) if it % 3 != 0 else 4 + (it % 4))
        st = _rebuild_state([Placement3D(**p.to_dict()) for p in current.placements],
                            boxes, profile, config, "hybrid_destroy_repair")
        before_sig = layout_fingerprint(current)
        if op == "exact_blocker_destroy":
            kept, removed = exact_blocker_destroy(st.placements, list(current.unplaced), boxes,
                                                  profile, config, "hybrid_destroy_repair",
                                                  rng, max_remove, stats,
                                                  deterministic=(it % 2 == 0))
        elif op == "blocker_removal":
            kept, removed = blocker_removal(st.placements, list(current.unplaced), boxes,
                                            profile, config, "hybrid_destroy_repair",
                                            rng, max_remove, stats)
        elif op == "stack_removal":
            kept, removed = stack_removal(st.placements, list(current.unplaced), boxes,
                                          profile, config, "hybrid_destroy_repair",
                                          rng, max_remove, stats)
        elif op == "region_destroy":
            kept, removed = region_destroy(st.placements, list(current.unplaced), boxes,
                                           profile, config, "hybrid_destroy_repair",
                                           rng, max_remove, stats)
        else:
            kept, removed = correlation_destroy(st.placements, list(current.unplaced), boxes,
                                                profile, config, "hybrid_destroy_repair",
                                                rng, max_remove, stats)
        if not removed:
            continue
        stats.operator_sequence.append(f"{op}+{repair_op}")
        kept, movers = _release_movers(st.placements, kept, removed, boxes, profile, stats)
        rebuilt = _rebuild_state(kept, boxes, profile, config, "hybrid_destroy_repair")
        to_insert = [_box_for(p, boxes) for p in removed] + movers + [
            boxes[str(u["cargo_id"])] for u in current.unplaced
            if str(u.get("cargo_id")) in boxes
        ]
        if repair_op == "2d_local_repack":
            new_unplaced, used_2d = two_d_local_repair(
                rebuilt, boxes, to_insert, profile, config, stats, deadline,
                seed=seed + it,
            )
        else:
            cfg = build_search_config(
                constraints, strategy=repair_op, seed=seed + it,
                time_limit_s=config.time_limit_s, max_nodes=config.max_nodes,
                max_attempts=config.max_attempts, top_k=config.top_k,
            )
            rebuilt.config = cfg
            rebuilt.strategy = repair_op
            from .operators import repair as repair_3d
            new_unplaced = repair_3d(rebuilt, boxes, to_insert, profile, cfg,
                                     stats, deadline,
                                     order_variant="volume_desc" if it % 2 else "base_desc",
                                     seed=seed + it)
            used_2d = False
        cand = CandidateSolution(
            strategy="hybrid_destroy_repair", seed=seed,
            order_variant=f"{op}:{repair_op}",
            placements=list(rebuilt.placements), unplaced=new_unplaced,
            elapsed_s=max(0.0, time.monotonic() - (deadline - config.time_limit_s)),
            nodes=stats.nodes, anchors_generated=stats.anchors_generated,
            search_meta={
                "operators": stats.as_dict(), "destroy_operator": op,
                "repair_operator": repair_op, "used_2d_repack": used_2d,
                "input_rows_fingerprint": cargo_rows_fingerprint(rows),
                "constraints_fingerprint": getattr(validator_fn, "fingerprint", ""),
                "budget_s": config.time_limit_s,
            },
        )
        evaluate_candidate(cand, seed_state.packages, profile, validator_fn)
        pool.add(cand, strategy="hybrid_destroy_repair")
        after_sig = layout_fingerprint(cand)
        cand.search_meta["layout_fingerprint"] = after_sig
        changed = after_sig != before_sig
        rank_new = _rank(cand)
        rank_cur = _rank(current)
        # LNS non-greedy lateral move: accept a P0-legal, same-cardinality
        # layout change when greedy acceptance has stalled, so the search can
        # escape a 2D local optimum.  Never relaxes P0 or loses the protected
        # 2D baseline in the pool.
        accepted = rank_new <= rank_cur
        stalled = stats.moves_rejected >= 2
        lateral = (
            not accepted and changed and stalled
            and cand.placed_count == current.placed_count
            and rank_new[0] == rank_cur[0] == (0, 0)
        )
        accepted = accepted or lateral
        if accepted:
            stats.moves_accepted += 1
            if lateral:
                stats.lateral_moves += 1
            if changed:
                stats.layout_changes += 1
                stats.items_relocated += sum(
                    1 for p in cand.placements if p.cargo_id in
                    {q.cargo_id for q in current.placements} and any(
                        q.cargo_id == p.cargo_id and
                        (round(q.x, 1), round(q.y, 1), round(q.z, 1), q.rotated) !=
                        (round(p.x, 1), round(p.y, 1), round(p.z, 1), p.rotated)
                        for q in current.placements))
            stats.items_inserted += len(current.unplaced) - len(cand.unplaced)
            current = cand
        else:
            stats.moves_rejected += 1
        history.append({
            "iteration": stats.iterations, "destroy": op, "repair": repair_op,
            "removed": len(removed), "placed_before": len(current.placements) if accepted else None,
            "placed_after": cand.placed_count, "layout_changed": changed,
            "accepted": accepted, "used_2d_repack": used_2d,
            "layout_fingerprint": after_sig,
        })
    return history
