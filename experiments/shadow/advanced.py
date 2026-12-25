"""Gate V4.2-2 — advanced single-container shadow strategies.

Three SEARCH-ONLY strategies, all built on the V4.1-A safety core:

* ``extreme_points`` — true 3D extreme points (Crainic/Perboli/Tadei 2008):
  every placed box opens far-end / right-side / on-top corners.  This is a
  genuine 3D candidate generator, NOT a rename of the 2D ``_corner_candidates``.
* ``ems_beam`` — maximal empty spaces + beam search with a two-stage fitness:
  stage one is hard legality (delegated to the production-source ``_support_z``
  / overlap / payload checks); stage two compares only legal states by placed
  count, then volume, then floor usage.  Illegal candidates never enter the
  beam regardless of score.
* ``sa_lns`` — simulated annealing / large-neighborhood improvement over the
  *item order* (the constructive decoder is deterministic given an order).
  Keeps the best legal solution and can roll back.

Every strategy emits the SAME ``ShadowResult`` shape as the V4.1 placers, so
``verify.shadow_candidate`` wraps it into a Candidate and the PRODUCTION
Validator still makes the final legality decision.  Nothing here changes a
production default; no n_layer.py / validator.py touched.

Reuse discipline: extreme-point / EMS geometry is new; support, overlap,
payload and identity use the existing V4.1-A source-of-truth helpers.
"""
from __future__ import annotations

import hashlib
import random
import time
from dataclasses import dataclass, field
from typing import Any

from app.services.loading.container_specs import ContainerProfile
from .blocks import Block, generic_blocks, simple_blocks
from .placer import (
    PlacementSpec, ShadowResult, _EPS, _member_length, _member_mass,
    _member_width, _overlap_3d, _support_z,
    REJECT_GEOMETRY, REJECT_OVERLAP, REJECT_PAYLOAD,
)


# ---------------------------------------------------------------------------
# Shared: block placement at a single 3D anchor point
# ---------------------------------------------------------------------------

def _try_place_block(
    block: Block, x: float, y: float, L: float, W: float, H: float,
    placed: list[PlacementSpec], *,
    block_mass: float, placed_mass: float, max_payload: float,
    bidx: int,
) -> tuple[list[PlacementSpec], dict[str, Any]] | tuple[None, str]:
    """Place one block at (x,y) via downward placement; return specs + trace.

    All hard checks (geometry / overlap / support / centre / payload) reuse the
    V4.1-A helpers.  A failure returns (None, reject_code); the caller never
    scores an illegal candidate.
    """
    orientations = [(block.length_mm, block.width_mm, False)]
    if abs(block.length_mm - block.width_mm) > _EPS:
        orientations.append((block.width_mm, block.length_mm, True))
    for (l, w, rotated) in orientations:
        if x + l > L + _EPS or y + w > W + _EPS:
            continue
        if placed_mass + block_mass > max_payload + _EPS:
            return None, REJECT_PAYLOAD
        z, supporters, reject = _support_z(x, y, l, w, block.height_mm, placed)
        if z < 0:
            continue
        if z + block.height_mm > H + _EPS:
            continue
        cursor_z = z
        specs: list[PlacementSpec] = []
        for tier, member in enumerate(block.members):
            mh = float(getattr(member, "height_mm", 0) or 0)
            basis, gross, planning = _member_mass(member)
            supports = list(supporters) if tier == 0 else [specs[-1].package_id]
            specs.append(PlacementSpec(
                package_id=str(getattr(member, "cargo_id", "")),
                x=x, y=y, z=cursor_z,
                length_mm=_member_length(member, l, w, rotated),
                width_mm=_member_width(member, l, w, rotated),
                height_mm=mh, rotated=rotated, tier=tier,
                mass_basis=basis, gross_weight_kg=gross,
                planning_mass_kg=planning, support_below=supports,
                block_id=f"B{bidx}",
                source_line_id=getattr(member, "source_line_id", None),
            ))
            cursor_z += mh
        if cursor_z - z > H + _EPS:
            continue
        return specs, {
            "block": bidx, "kind": block.kind, "ids": block.ids(),
            "x": x, "y": y, "z": z, "l": l, "w": w,
            "rotated": rotated, "support_ids": supporters,
        }
    return None, REJECT_OVERLAP


def _block_mass(block: Block) -> float:
    return sum((m[2] or 0.0) for m in (_member_mass(p) for p in block.members))


def _result(blocks: list[Block], placed: list[PlacementSpec],
            unplaced: list[dict[str, Any]], trace: list[dict[str, Any]],
            strategy: str, seed: int | None, anchors: int) -> ShadowResult:
    return ShadowResult(
        placements=placed, unplaced=unplaced, trace=trace,
        strategy=strategy, seed=seed, n_blocks=len(blocks),
        corner_candidates_total=anchors,
    )


# ---------------------------------------------------------------------------
# Strategy 1: Extreme Points (3D)
# ---------------------------------------------------------------------------

class ExtremePointPool:
    """3D extreme points after Crainic et al. (2008).

    Origin starts the pool; each placed box contributes three corners:
    past its far X end, past its Y side, and on top of it.  Points swallowed
    by later boxes are pruned lazily.  Ranked nearest-first (x,y,z), with an
    optional y-mirror to counter left-heavy loads (idea from LoadZa).
    """

    __slots__ = ("_points", "_seen", "_bounds")

    def __init__(self, L: float, W: float) -> None:
        self._points: list[tuple[float, float, float]] = [(0.0, 0.0, 0.0)]
        self._seen: set[tuple[float, float, float]] = {(0.0, 0.0, 0.0)}
        self._bounds = (L, W)

    def add(self, p: PlacementSpec) -> None:
        L, W = self._bounds
        candidates = (
            (p.x + p.length_mm, p.y, p.z),
            (p.x, p.y + p.width_mm, p.z),
            (p.x, p.y, p.z + p.height_mm),
        )
        for point in candidates:
            if point in self._seen:
                continue
            x, y, z = point
            if x <= L + _EPS and y <= W + _EPS:
                self._seen.add(point)
                self._points.append(point)

    def prune(self, placed: list[PlacementSpec]) -> int:
        kept = [pt for pt in self._points
                if not any(_overlap_3d(p, pt[0], pt[1], pt[2], _EPS, _EPS, _EPS)
                           for p in placed)]
        removed = len(self._points) - len(kept)
        self._points = kept
        return removed

    def ordered(self, mirror_y: bool = False) -> list[tuple[float, float, float]]:
        keys = ((lambda p: (p[0], -p[1], p[2])) if mirror_y
                else (lambda p: (p[0], p[1], p[2])))
        return sorted(self._points, key=keys)


def pack_extreme_points(
    packages: list[Any], profile: ContainerProfile, *, seed: int | None = None,
    block_kind: str = "single", mirror_y: bool = False,
) -> ShadowResult:
    """Extreme-point constructive heuristic, single container."""
    blocks = _blocks(packages, block_kind)
    rng = random.Random(seed)
    rng.shuffle(blocks)
    L = float(profile.internal_length_mm)
    W = float(profile.internal_width_mm)
    H = float(min(profile.internal_height_mm, profile.door_height_mm))
    pool = ExtremePointPool(L, W)
    placed: list[PlacementSpec] = []
    unplaced: list[dict[str, Any]] = []
    trace: list[dict[str, Any]] = []
    anchors = 0
    for bidx, block in enumerate(blocks):
        if block.meta.get("invalid_dimensions"):
            for p in block.members:
                unplaced.append({"cargo_id": str(getattr(p, "cargo_id", "")),
                                 "code": "H", "reason": "数据不完整（尺寸缺失）"})
            continue
        anchors += 1
        placed_mass = sum((p.planning_mass_kg or 0.0) for p in placed)
        ok = False
        for (x, y, z_anchor) in pool.ordered(mirror_y):
            got, _ = _try_place_block(
                block, x, y, L, W, H, placed,
                block_mass=_block_mass(block), placed_mass=placed_mass,
                max_payload=float(profile.max_payload_kg), bidx=bidx,
            )
            if got is None:
                continue
            placed.extend(got)
            for spec in got:
                pool.add(spec)
            pool.prune(placed)
            trace.append({
                "block": bidx, "kind": block.kind, "ids": block.ids(),
                "anchor": (x, y, z_anchor), "z": got[0].z,
            })
            ok = True
            break
        if not ok:
            for p in block.members:
                unplaced.append({"cargo_id": str(getattr(p, "cargo_id", "")),
                                 "code": REJECT_OVERLAP,
                                 "reason": "极点法未找到合法落位"})
    return _result(blocks, placed, unplaced, trace, "extreme_points", seed, anchors)


# ---------------------------------------------------------------------------
# Strategy 2: EMS + Beam Search (two-stage fitness)
# ---------------------------------------------------------------------------

@dataclass
class _BeamState:
    placed: list[PlacementSpec]
    remaining: tuple[int, ...]  # indices into blocks
    placed_mass: float
    score: float = 0.0
    key: str = ""

    def signature(self) -> str:
        ids = tuple(sorted((p.package_id, round(p.x), round(p.y), round(p.z))
                           for p in self.placed))
        return hashlib.sha256(repr(ids).encode()).hexdigest()[:16]


def _state_score(placed: list[PlacementSpec], L: float, W: float, H: float) -> float:
    """Stage-two fitness over LEGAL states only: count → volume → floor.

    Stage one (hard legality) is already enforced by ``_try_place_block``;
    an illegal state can never reach here.  Anchored on placed COUNT first so
    a higher volume rate never outranks more actual packages.
    """
    count = len(placed)
    volume = sum(p.length_mm * p.width_mm * p.height_mm for p in placed) / 1e9
    floor = sum(p.length_mm * p.width_mm for p in placed
                if abs(p.z) < _EPS) / (L * W)
    return count * 1e6 + volume * 1e3 + floor


def pack_ems_beam(
    packages: list[Any], profile: ContainerProfile, *, seed: int | None = None,
    beam_width: int = 8, max_states: int = 200, time_budget_s: float = 20.0,
    block_kind: str = "generic",
) -> ShadowResult:
    """Maximal-empty-space candidates + beam search.

    EMS is represented by the extreme-point pool (each point is the lower-near
    corner of a maximal free region); every state carries its own pool.  Beam
    keeps ``beam_width`` best LEGAL states per depth; memoization prunes
    duplicate layouts; time/state caps guarantee termination.
    """
    blocks = _blocks(packages, block_kind)
    rng = random.Random(seed)
    rng.shuffle(blocks)
    L = float(profile.internal_length_mm)
    W = float(profile.internal_width_mm)
    H = float(min(profile.internal_height_mm, profile.door_height_mm))
    start = time.perf_counter()
    max_payload = float(profile.max_payload_kg)

    beam: list[_BeamState] = [_BeamState([], tuple(range(len(blocks))), 0.0)]
    seen: set[str] = set()
    best = beam[0]
    expansions = 0
    while beam:
        if time.perf_counter() - start > time_budget_s or expansions >= max_states:
            break
        next_states: list[_BeamState] = []
        for state in beam:
            for bi in state.remaining:
                block = blocks[bi]
                if block.meta.get("invalid_dimensions"):
                    continue
                pool = ExtremePointPool(L, W)
                for p in state.placed:
                    pool.add(p)
                anchors = pool.ordered()
                for (x, y, _z) in anchors:
                    got, _ = _try_place_block(
                        block, x, y, L, W, H, state.placed,
                        block_mass=_block_mass(block),
                        placed_mass=state.placed_mass,
                        max_payload=max_payload, bidx=bi,
                    )
                    if got is None:
                        continue
                    new_placed = state.placed + got
                    cand = _BeamState(
                        placed=new_placed,
                        remaining=tuple(i for i in state.remaining if i != bi),
                        placed_mass=state.placed_mass + sum(
                            (s.planning_mass_kg or 0) for s in got),
                        score=_state_score(new_placed, L, W, H),
                    )
                    cand.key = cand.signature()
                    expansions += 1
                    if cand.key in seen:
                        continue
                    seen.add(cand.key)
                    next_states.append(cand)
                    break
        if not next_states:
            break
        next_states.sort(key=lambda s: s.score, reverse=True)
        # Keep the global best by count (stage-two ordering is count-first).
        top = next_states[0]
        if top.score > best.score:
            best = top
        beam = next_states[:beam_width]

    # Build result from best state; every block not placed is unplaced.
    placed_ids = {p.package_id for p in best.placed}
    placed = best.placed
    unplaced: list[dict[str, Any]] = []
    for bi in best.remaining:
        for p in blocks[bi].members:
            pid = str(getattr(p, "cargo_id", ""))
            if pid not in placed_ids:
                unplaced.append({"cargo_id": pid, "code": REJECT_OVERLAP,
                                 "reason": "Beam 搜索未选中该块（非 Validator 拒绝）"})
    trace = [{"block": s.block_id, "x": s.x, "y": s.y, "z": s.z}
             for s in placed[:50]]
    result = _result(blocks, placed, unplaced, trace, "ems_beam", seed, expansions)
    result.search_meta = {
        "beam_width": beam_width, "max_states": max_states,
        "expansions": expansions, "unique_states": len(seen),
        "elapsed_s": round(time.perf_counter() - start, 3),
    }
    return result


# ---------------------------------------------------------------------------
# Strategy 3: SA / LNS over item order
# ---------------------------------------------------------------------------

def pack_sa_lns(
    packages: list[Any], profile: ContainerProfile, *, seed: int | None = None,
    iterations: int = 24, time_budget_s: float = 20.0,
    start_temp: float = 0.02, end_temp: float = 0.0005,
    block_kind: str = "generic",
    multi_start: bool = False, n_starts: int = 4,
) -> ShadowResult:
    """Simulated annealing over block order; the EP decoder re-solves fully.

    The constructive decoder is deterministic given an order, so the order is
    the permutation search space.  A low-temperature refinement from a strong
    start (volume-descending) mirrors the LoadZa design but is implemented
    here from scratch.  The best LEGAL state is always retained (rollback).

    Gate V4.3-1 §4.3 — ``multi_start`` (DEFAULT False = historical behaviour):
    the V4.2 volume-descending start was diagnosed as the root cause of the
    DEMO2026001 regression (39 placed vs 45 from a shuffled start, same decoder).
    When enabled, several independent starts (volume-desc + shuffles) are
    decoded first and the best legal one seeds the search.  This never relaxes
    the Validator, never changes a production default, and preserves the
    volume-desc path when the flag is off.
    """
    from math import exp

    blocks = _blocks(packages, block_kind)
    rng = random.Random(seed)
    L = float(profile.internal_length_mm)
    W = float(profile.internal_width_mm)
    H = float(min(profile.internal_height_mm, profile.door_height_mm))
    start = time.perf_counter()

    def decode(order: list[Block]) -> ShadowResult:
        return pack_extreme_points_from_blocks(
            order, profile, L, W, H, seed=None, mirror_y=False)

    # Gate V4.3 multi-start: evaluate independent starts, keep the best.
    vol_desc = sorted(blocks, key=lambda b: b.length_mm * b.width_mm * b.height_mm,
                      reverse=True)
    if multi_start:
        starts: list[list[Block]] = [vol_desc]
        for _ in range(max(0, n_starts - 1)):
            shuffled = list(blocks)
            rng.shuffle(shuffled)
            starts.append(shuffled)
        best = None
        best_score = -1
        for order in starts:
            if time.perf_counter() - start > time_budget_s:
                break
            cand = decode(order)
            if cand.placed_count > best_score:
                best, best_score = cand, cand.placed_count
        # Deterministic fallback if budget expired before any start decoded.
        if best is None:
            best = decode(vol_desc)
            best_score = best.placed_count
        current_order = list(vol_desc)  # search still perturbs the canonical order
    else:
        blocks.sort(key=lambda b: b.length_mm * b.width_mm * b.height_mm, reverse=True)
        best = decode(blocks)
        best_score = best.placed_count
        current_order = list(blocks)
    current_score = best_score
    for it in range(iterations):
        if time.perf_counter() - start > time_budget_s:
            break
        temp = start_temp * (end_temp / start_temp) ** (it / max(1, iterations - 1))
        trial = list(current_order)
        # Perturb: swap two blocks (order-space move).
        if len(trial) > 1:
            i, j = rng.sample(range(len(trial)), 2)
            trial[i], trial[j] = trial[j], trial[i]
        cand = decode(trial)
        cand_score = cand.placed_count
        if (cand_score >= current_score
                or rng.random() < exp((cand_score - current_score) / max(temp, 1e-9))):
            current_order = trial
            current_score = cand_score
        if cand_score > best_score:
            best, best_score = cand, cand_score
    best.strategy = "sa_lns"
    best.seed = seed
    best.search_meta = {
        "iterations": iterations, "start_temp": start_temp,
        "end_temp": end_temp, "best_score": best_score,
        "multi_start": multi_start, "n_starts": n_starts if multi_start else 1,
        "elapsed_s": round(time.perf_counter() - start, 3),
    }
    return best


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _blocks(packages: list[Any], kind: str) -> list[Block]:
    if kind == "simple":
        return list(simple_blocks(packages))
    return list(generic_blocks(packages))


def pack_extreme_points_from_blocks(
    blocks: list[Block], profile: ContainerProfile,
    L: float, W: float, H: float, *, seed: int | None, mirror_y: bool,
) -> ShadowResult:
    """EP decoder over a pre-built block order (used by SA)."""
    pool = ExtremePointPool(L, W)
    placed: list[PlacementSpec] = []
    unplaced: list[dict[str, Any]] = []
    trace: list[dict[str, Any]] = []
    anchors = 0
    for bidx, block in enumerate(blocks):
        if block.meta.get("invalid_dimensions"):
            continue
        anchors += 1
        placed_mass = sum((p.planning_mass_kg or 0.0) for p in placed)
        ok = False
        for (x, y, z_anchor) in pool.ordered(mirror_y):
            got, _ = _try_place_block(
                block, x, y, L, W, H, placed,
                block_mass=_block_mass(block), placed_mass=placed_mass,
                max_payload=float(profile.max_payload_kg), bidx=bidx,
            )
            if got is None:
                continue
            placed.extend(got)
            for spec in got:
                pool.add(spec)
            pool.prune(placed)
            ok = True
            break
        if not ok:
            for p in block.members:
                unplaced.append({"cargo_id": str(getattr(p, "cargo_id", "")),
                                 "code": REJECT_OVERLAP, "reason": "EP 解码未落位"})
    return _result(blocks, placed, unplaced, trace, "extreme_points", seed, anchors)


STRATEGIES = ("extreme_points", "ems_beam", "sa_lns")
