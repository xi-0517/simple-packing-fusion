"""V4.7 H3 · Real 3D Destroy & Repair operators over a 2D seed.

Operators (all act on movable 3D placements; seeded coordinates are never
locked):
  * ``blocker_removal`` : remove placed items occupying a candidate position of
    an unplaced item;
  * ``stack_removal``   : remove top-of-stack items to free underlying floor;
  * ``region_destroy``  : remove all items intersecting a floor region;
  * ``repair``          : reinsert removed + unplaced items via EMS/EP candidate
    anchors with full ``check_placement`` legality checks.

Every rebuild goes through the production Validator via ``evaluate_candidate``.
"""
from __future__ import annotations

import random
import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Iterable

from experiments.solver3d.constraints import EPS, check_placement, height_cap
from experiments.solver3d.models import Box3D, CandidateSolution, Orientation, Placement3D, SearchConfig
from experiments.solver3d.solver import (
    _AttemptState, _placement_score, _probe_positions, _order_boxes,
)
from .shared_validation import evaluate_candidate

DESTROY_OPERATORS = ("blocker_removal", "stack_removal", "region_destroy")


@dataclass
class OperatorStats:
    blocker_removal_calls: int = 0
    stack_removal_calls: int = 0
    region_destroy_calls: int = 0
    repair_calls: int = 0
    items_removed: int = 0
    items_relocated: int = 0
    items_inserted: int = 0
    moves_accepted: int = 0
    moves_rejected: int = 0
    iterations: int = 0
    nodes: int = 0
    anchors_generated: int = 0
    deadline_hit: bool = False
    operator_sequence: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {k: list(v) if isinstance(v, list) else v
                for k, v in self.__dict__.items()}


def _overlap_volume(a: Placement3D, b: Placement3D) -> float:
    dx = max(0.0, min(a.x + a.length_mm, b.x + b.length_mm) - max(a.x, b.x))
    dy = max(0.0, min(a.y + a.width_mm, b.y + b.width_mm) - max(a.y, b.y))
    dz = max(0.0, min(a.top_z, b.top_z) - max(a.z, b.z))
    return dx * dy * dz


def _cascade(placements: list[Placement3D], seeds: Iterable[str]) -> set[str]:
    """Remove items plus anything whose support chain depends on them."""
    removed = set(seeds)
    changed = True
    while changed:
        changed = False
        for p in placements:
            if p.cargo_id not in removed and any(s in removed for s in p.support_below):
                removed.add(p.cargo_id)
                changed = True
    return removed


def _apply_removal(placements: list[Placement3D], remove_ids: set[str]) -> tuple[list[Placement3D], list[Placement3D]]:
    kept = [p for p in placements if p.cargo_id not in remove_ids]
    removed = [p for p in placements if p.cargo_id in remove_ids]
    # Survivors must not keep stale support references to removed items.
    for p in kept:
        p.support_below = [s for s in p.support_below if s not in remove_ids]
    return kept, removed


def _feasible_orientations(box: Box3D, profile: Any, config: SearchConfig) -> tuple[Orientation, ...]:
    L, W, H = float(profile.internal_length_mm), float(profile.internal_width_mm), height_cap(profile, config)
    door = float(profile.door_width_mm)
    out = []
    for o in (box.orientations() if config.allow_rotate else (box.orientation(False),)):
        if o.length_mm > L + 1.0 or o.width_mm > W + 1.0 or o.height_mm > H + 1.0:
            continue
        horizontal = min(o.length_mm, o.width_mm) if box.can_rotate_90 else o.width_mm
        if horizontal > door + 0.5:
            continue
        out.append(o)
    return tuple(out)


def _probe_for_box(state: _AttemptState, box: Box3D, profile: Any,
                   config: SearchConfig) -> list[tuple[float, float, float, Orientation]]:
    orientations = _feasible_orientations(box, profile, config)
    if not orientations:
        return []
    strategy = config.strategy if config.strategy in ("ems", "extreme_points") else (
        "ems" if state.strategy == "ems" else "extreme_points")
    pool = state.ems if strategy == "ems" else state.ep
    return _probe_positions(pool, strategy=strategy, orientations=orientations,
                            placements=state.placements, profile=profile, config=config)


def _best_pose(placements: list[Placement3D], box: Box3D,
               positions: list[tuple[float, float, float, Orientation]],
               profile: Any, config: SearchConfig, stats: OperatorStats,
               deadline: float) -> tuple[tuple[float, float, float, Orientation, list[str]] | None, str]:
    box_by_id = {box.cargo_id: box}
    best = None
    best_score = None
    last_code = "NO_FEASIBLE_POSITION"
    for x, y, z, o in positions:
        from .task_guard import check_cancelled
        check_cancelled()
        if time.monotonic() >= deadline:
            stats.deadline_hit = True
            last_code = "TIME_LIMIT_REACHED"
            break
        if config.max_nodes and stats.nodes >= config.max_nodes:
            stats.deadline_hit = True
            last_code = "NODE_LIMIT_REACHED"
            break
        stats.nodes += 1
        ok, code, supporters, diag = check_placement(
            placements=placements, box=box, box_by_id=box_by_id,
            orientation=o, x=x, y=y, z=z, profile=profile, config=config,
        )
        if not ok:
            last_code = code
            continue
        score = _placement_score(x, y, z, o, diag, config, profile)
        if best_score is None or score < best_score:
            best_score = score
            best = (x, y, z, o, supporters)
    return best, last_code


def _rebuild_state(placements: list[Placement3D], boxes: dict[str, Box3D],
                   profile: Any, config: SearchConfig, strategy: str) -> _AttemptState:
    state = _AttemptState(profile, config, strategy)
    for p in placements:
        box = boxes.get(p.cargo_id) or Box3D(
            cargo_id=p.cargo_id, length_mm=p.length_mm, width_mm=p.width_mm,
            height_mm=p.height_mm, mass_basis=p.mass_basis,
            gross_weight_kg=p.gross_weight_kg, planning_mass_kg=p.planning_mass_kg,
        )
        state.add(box, box.orientation(p.rotated), p.x, p.y, p.z, list(p.support_below))
    return state


def _insert_one(state: _AttemptState, box: Box3D, boxes: dict[str, Box3D],
                profile: Any, config: SearchConfig, stats: OperatorStats,
                deadline: float) -> str | None:
    """Try to insert one box into the mutable state; return None on success."""
    from .task_guard import check_cancelled
    check_cancelled()
    if box.invalid_dims:
        return "MISSING_DIMENSION"
    if time.monotonic() >= deadline:
        stats.deadline_hit = True
        return "TIME_LIMIT_REACHED"
    mass = float(box.mass_for_planning or 0.0)
    payload = float(getattr(profile, "max_payload_kg", 0) or 0)
    if payload > 0 and state.placed_mass + mass > payload + EPS:
        return "OVER_PAYLOAD"
    positions = _probe_for_box(state, box, profile, config)
    stats.anchors_generated += len(positions)
    best, code = _best_pose(state.placements, box, positions, profile, config, stats, deadline)
    if best is None:
        return code
    x, y, z, o, supporters = best
    target_box = boxes.get(box.cargo_id, box)
    state.add(target_box, o, x, y, z, supporters)
    return None


def repair(state: _AttemptState, boxes: dict[str, Box3D],
           to_insert: list[Box3D], profile: Any, config: SearchConfig,
           stats: OperatorStats, deadline: float,
           *, order_variant: str = "volume_desc", seed: int = 1) -> list[dict[str, Any]]:
    """Insert removed + unplaced boxes; never locks any existing coordinate."""
    stats.repair_calls += 1
    ordered = _order_boxes(list(to_insert), order_variant, seed)
    unplaced: list[dict[str, Any]] = []
    for box in ordered:
        code = _insert_one(state, box, boxes, profile, config, stats, deadline)
        if code is not None:
            unplaced.append({"cargo_id": box.cargo_id, "code": code,
                             "reason": f"Destroy & Repair 未找到合法落位：{code}"})
    return unplaced


def blocker_removal(placements: list[Placement3D], unplaced: list[dict[str, Any]],
                    boxes: dict[str, Box3D], profile: Any, config: SearchConfig,
                    strategy: str, rng: random.Random, max_remove: int,
                    stats: OperatorStats) -> tuple[list[Placement3D], list[Box3D]]:
    """Remove items blocking candidate poses of a high-priority unplaced item."""
    stats.blocker_removal_calls += 1
    targets = sorted(
        (boxes[u["cargo_id"]] for u in unplaced if u.get("cargo_id") in boxes and not boxes[u["cargo_id"]].invalid_dims),
        key=lambda b: (-b.volume_mm3, b.cargo_id),
    )
    if not targets or not placements:
        return placements, []
    target = targets[rng.randrange(min(3, len(targets)))]
    # EMS/EP anchors are free-space corners by construction, so they cannot
    # reveal blockers.  Use a coarse footprint sweep over the real container
    # floor and existing support levels to ask "which placed items would this
    # unplaced cargo have to displace?".
    L, W = float(profile.internal_length_mm), float(profile.internal_width_mm)
    levels = sorted({0.0, *(round(p.top_z, 2) for p in placements)})
    counts: Counter[str] = Counter()
    overlap: Counter[str] = Counter()
    for o in _feasible_orientations(target, profile, config)[:2]:
        step = max(250.0, min(o.length_mm, o.width_mm) / 2.0)
        xs = list(range(0, max(1, int(L - o.length_mm) + 1), int(step)))
        ys = list(range(0, max(1, int(W - o.width_mm) + 1), int(step)))
        for x in xs[:16]:
            for y in ys[:10]:
                for z in levels[:4]:
                    probe = Placement3D(
                        cargo_id=target.cargo_id, x=x, y=y, z=z,
                        length_mm=o.length_mm, width_mm=o.width_mm,
                        height_mm=o.height_mm, rotated=o.rotated,
                    )
                    for p in placements:
                        vol = _overlap_volume(probe, p)
                        if vol > EPS:
                            counts[p.cargo_id] += 1
                            overlap[p.cargo_id] += vol
    if not counts:
        return placements, []
    ranked = sorted(counts, key=lambda cid: (-counts[cid], -overlap[cid], cid))
    seeds = ranked[:max(1, min(max_remove, len(ranked)))]
    remove_ids = _cascade(placements, seeds)
    kept, removed = _apply_removal(placements, remove_ids)
    stats.items_removed += len(removed)
    return kept, [boxes.get(p.cargo_id) or Box3D(
        cargo_id=p.cargo_id, length_mm=p.length_mm, width_mm=p.width_mm,
        height_mm=p.height_mm, mass_basis=p.mass_basis,
        gross_weight_kg=p.gross_weight_kg, planning_mass_kg=p.planning_mass_kg,
        source_line_id=p.source_line_id) for p in removed]


def stack_removal(placements: list[Placement3D], unplaced: list[dict[str, Any]],
                  boxes: dict[str, Box3D], profile: Any, config: SearchConfig,
                  strategy: str, rng: random.Random, max_remove: int,
                  stats: OperatorStats) -> tuple[list[Placement3D], list[Box3D]]:
    """Remove top-of-stack items (highest tier / top_z) to free base floor."""
    stats.stack_removal_calls += 1
    stacked = [p for p in placements if p.support_below or p.z > EPS]
    if not stacked:
        return placements, []
    ranked = sorted(stacked, key=lambda p: (-p.tier, -p.top_z, p.cargo_id))
    seeds = [p.cargo_id for p in ranked[:max(1, min(max_remove, len(ranked)))]]
    remove_ids = _cascade(placements, seeds)
    kept, removed = _apply_removal(placements, remove_ids)
    stats.items_removed += len(removed)
    return kept, [boxes.get(p.cargo_id) or Box3D(
        cargo_id=p.cargo_id, length_mm=p.length_mm, width_mm=p.width_mm,
        height_mm=p.height_mm, mass_basis=p.mass_basis,
        gross_weight_kg=p.gross_weight_kg, planning_mass_kg=p.planning_mass_kg,
        source_line_id=p.source_line_id) for p in removed]


def region_destroy(placements: list[Placement3D], unplaced: list[dict[str, Any]],
                   boxes: dict[str, Box3D], profile: Any, config: SearchConfig,
                   strategy: str, rng: random.Random, max_remove: int,
                   stats: OperatorStats) -> tuple[list[Placement3D], list[Box3D]]:
    """Remove all items intersecting one floor region."""
    stats.region_destroy_calls += 1
    if not placements:
        return placements, []
    anchor = placements[rng.randrange(len(placements))]
    L, W = float(profile.internal_length_mm), float(profile.internal_width_mm)
    region_w = max(anchor.length_mm * 1.6, L * 0.22)
    region_d = max(anchor.width_mm * 1.6, W * 0.35)
    x0 = max(0.0, min(L - region_w, anchor.x - region_w * 0.35))
    y0 = max(0.0, min(W - region_d, anchor.y - region_d * 0.35))
    x1, y1 = x0 + region_w, y0 + region_d
    hits = [p for p in placements
            if p.x < x1 - EPS and p.x + p.length_mm > x0 + EPS
            and p.y < y1 - EPS and p.y + p.width_mm > y0 + EPS]
    if not hits:
        return placements, []
    ranked = sorted(hits, key=lambda p: (p.z, p.x, p.y, p.cargo_id))
    seeds = [p.cargo_id for p in ranked[:max(1, min(max_remove, len(ranked)))]]
    remove_ids = _cascade(placements, seeds)
    kept, removed = _apply_removal(placements, remove_ids)
    stats.items_removed += len(removed)
    return kept, [boxes.get(p.cargo_id) or Box3D(
        cargo_id=p.cargo_id, length_mm=p.length_mm, width_mm=p.width_mm,
        height_mm=p.height_mm, mass_basis=p.mass_basis,
        gross_weight_kg=p.gross_weight_kg, planning_mass_kg=p.planning_mass_kg,
        source_line_id=p.source_line_id) for p in removed]


def _make_candidate(placements: list[Placement3D], unplaced: list[dict[str, Any]],
                    strategy: str, seed: int, order_variant: str,
                    elapsed_s: float, stats: OperatorStats,
                    packages: list[Any], profile: Any, validator_fn: Any) -> CandidateSolution:
    cand = CandidateSolution(
        strategy=strategy, seed=seed, order_variant=order_variant,
        placements=[Placement3D(**p.to_dict()) for p in placements],
        unplaced=[dict(u) for u in unplaced],
        elapsed_s=elapsed_s, nodes=stats.nodes,
        anchors_generated=stats.anchors_generated,
        search_meta={"operators": stats.as_dict(), "strategy": strategy},
    )
    return evaluate_candidate(cand, packages, profile, validator_fn)
