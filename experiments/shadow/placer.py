"""V4 Phase C — Corner-first + Downward Placement shadow placer.

ALGORITHM (not a wrapper around the production solver):
  1. Take blocks (simple/generic/single) in a deterministic order (seedable).
  2. Generate candidate floor positions from the *extreme corners* of already
     placed boxes (corner-first), plus the origin.  Unlike the production
     2-point MaxRects this explores the right/top edges of each placed box,
     which recovers some non-rectangular residual space.
  3. For each candidate footprint, try both orientations; compute the lowest
     legal Z (downward placement) by checking support surfaces.
  4. Expand each block to per-member Placements, preserving each member's
     package_id, mass_basis, gross/planning mass and orientation.
  5. Emit a ShadowResult with placements + unplaced + trace; the caller wraps
     it in a Candidate and runs the PRODUCTION Validator.  This placer never
     decides final legality.

SEARCH-ONLY.  No production default is changed.  No n_layer.py touched.
"""
from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Any

from app.services.loading.container_specs import ContainerProfile
from app.services.loading.solver import Placement
from app.services.loading.support_geometry import (
    analyze_support, HEIGHT_EPS, AREA_EPS,
)
from app.services.loading.weight_semantics import (
    classify as classify_weight, is_verified_gross, planning_mass as planning_mass_of,
)
from .blocks import Block, simple_blocks, generic_blocks

_EPS = 0.5  # mm tolerance consistent with production Validator (>0.5 mismatch)

# Gate V4.1-A: explicit rejection classification.  A shadow candidate that
# fails any of these never reaches the production Validator as an "accepted"
# improvement — it is retained only as a rejected candidate with a reason.
REJECT_GEOMETRY = "candidate_geometry_reject"
REJECT_OVERLAP = "candidate_overlap_reject"
REJECT_SUPPORT = "candidate_support_reject"
REJECT_COM = "candidate_center_of_mass_reject"
REJECT_PAYLOAD = "candidate_payload_reject"
REJECT_LAYER = "candidate_layer_rule_reject"
REJECT_VALIDATOR = "validator_reject"


@dataclass
class PlacementSpec:
    """One member's resolved placement before Validator review."""
    package_id: str
    x: float
    y: float
    z: float
    length_mm: float
    width_mm: float
    height_mm: float
    rotated: bool
    tier: int
    mass_basis: str
    gross_weight_kg: float | None
    planning_mass_kg: float | None
    support_below: list[str] = field(default_factory=list)
    block_id: str = ""
    source_line_id: str | None = None

    def to_placement(self) -> Placement:
        return Placement(
            cargo_id=self.package_id, x=self.x, y=self.y, z=self.z,
            length_mm=self.length_mm, width_mm=self.width_mm, height_mm=self.height_mm,
            rotated=self.rotated, tier=self.tier, mass_basis=self.mass_basis,
            gross_weight_kg=self.gross_weight_kg,
            planning_mass_kg=self.planning_mass_kg,
            support_below=list(self.support_below),
            warnings=[f"SHADOW_BLOCK:{self.block_id}"] if self.block_id else [],
            source_line_id=self.source_line_id,
        )

    def to_dict(self) -> dict[str, Any]:
        d = self.to_placement().to_dict()
        d["block_id"] = self.block_id
        return d


@dataclass
class ShadowResult:
    placements: list[PlacementSpec]
    unplaced: list[dict[str, Any]]
    trace: list[dict[str, Any]]
    strategy: str
    seed: int | None
    n_blocks: int
    corner_candidates_total: int = 0
    # Gate V4.2-2: advanced strategies (beam/SA) attach search telemetry here.
    # Plain dict, never consumed by the production Validator or Canonical Plan.
    search_meta: dict[str, Any] = field(default_factory=dict)

    @property
    def placed_count(self) -> int:
        return len(self.placements)

    def placements_as_objects(self) -> list[Placement]:
        return [p.to_placement() for p in self.placements]

    def summary(self) -> dict[str, Any]:
        return {
            "strategy": self.strategy,
            "seed": self.seed,
            "placed_count": self.placed_count,
            "unplaced_count": len(self.unplaced),
            "n_blocks": self.n_blocks,
            "corner_candidates_total": self.corner_candidates_total,
        }


def _member_mass(p: Any) -> tuple[str, float | None, float | None]:
    """Derive weight class/mass using the AUTHORITATIVE weight_semantics module.

    A package only contributes a gross weight when the source field basis is a
    verified gross class; a net-only package keeps its real planning mass but
    its gross stays None (never silently promoted to G.W.).
    """
    basis = classify_weight(p)
    gross = getattr(p, "gross_weight_kg", None) if is_verified_gross(basis) else None
    planning = planning_mass_of(p)
    return basis, gross, planning


def _corner_candidates(floor: list[PlacementSpec], L: float, W: float) -> list[tuple[float, float]]:
    """Corner-first extreme points: origin + right/top edges of placed boxes."""
    pts = {(0.0, 0.0)}
    for pl in floor:
        pts.add((pl.x + pl.length_mm, pl.y))                 # right corner
        pts.add((pl.x, pl.y + pl.width_mm))                  # top corner
        pts.add((pl.x + pl.length_mm, pl.y + pl.width_mm))   # far corner
    return sorted((x, y) for x, y in pts if x <= L + _EPS and y <= W + _EPS)


def _overlap_xy(a: PlacementSpec, x: float, y: float, l: float, w: float) -> bool:
    return (a.x < x + l - _EPS and a.x + a.length_mm > x + _EPS
            and a.y < y + w - _EPS and a.y + a.width_mm > y + _EPS)


def _overlap_3d(a: PlacementSpec, x: float, y: float, z: float,
                l: float, w: float, h: float) -> bool:
    return (a.x < x + l - _EPS and a.x + a.length_mm > x + _EPS
            and a.y < y + w - _EPS and a.y + a.width_mm > y + _EPS
            and a.z < z + h - _EPS and a.z + a.height_mm > z + _EPS)


def _support_z(x: float, y: float, l: float, w: float, height: float,
               placed: list[PlacementSpec]) -> tuple[float, list[str], str]:
    """Downward placement — Gate V4.1-A: PRODUCTION-SOURCE support geometry.

    Root cause fixed here (evidence: diag_shadow_validator.py).  The old code
    selected supporters by Z height alone and estimated coverage with a
    ``span_l/span_r`` axis trick that disagreed with the Validator's true
    rectangle-union area + centre-of-mass projection.  Example: ZZ-7 was
    declared supported by ZY-36 although their XY footprints never touched
    (ratio=0.0), so the production Validator rejected it with
    INSUFFICIENT_SUPPORT + CENTER_OF_MASS_UNSUPPORTED.

    This implementation reuses the EXACT function the production Validator uses
    (``support_geometry.analyze_support``) with its own tolerances, so a level
    is only accepted when the same geometry that Validator will re-check says
    the base is fully covered AND the geometric centre is supported.

    Returns (z, supporter_ids, reject_code).  z=0 is always available on the
    floor.  reject_code is one of the REJECT_* constants (or "" on success).
    """
    top_levels = sorted({p.z + p.height_mm for p in placed if p.height_mm > 0})
    last_reject = REJECT_SUPPORT
    for z in [0.0] + [t for t in top_levels if t > AREA_EPS]:
        supporters: list[str] = []
        if z > 0.0:
            # Coplanar candidates: top face within the Validator's HEIGHT_EPS.
            # The projection + union-area + centre checks are delegated to
            # analyze_support so there is a single source of truth.
            surfaces = [p for p in placed
                        if abs(p.z + p.height_mm - z) <= HEIGHT_EPS]
            upper = {"cargo_id": "__candidate__", "x": x, "y": y, "z": z,
                     "length_mm": l, "width_mm": w, "height_mm": 1.0}
            lowers = [p.to_placement().to_dict() for p in surfaces]
            geom = analyze_support(upper, lowers)
            if geom.ratio < 1 - 1e-4:
                last_reject = REJECT_SUPPORT
                continue
            if not geom.center_supported:
                last_reject = REJECT_COM
                continue
            supporters = list(geom.support_ids)
        # Full 3D interpenetration check using the candidate's real height
        # (the old code checked only 1.0 mm, letting stacked overlaps slip).
        if any(_overlap_3d(p, x, y, z, l, w, height) for p in placed):
            last_reject = REJECT_OVERLAP
            continue
        return z, supporters, ""
    return -1.0, [], last_reject


def shadow_pack(
    packages: list[Any],
    profile: ContainerProfile,
    *,
    strategy: str = "simple_corner_down",
    seed: int | None = None,
    max_height_mm: float | None = None,
    downward: bool = True,
) -> ShadowResult:
    """Run the shadow placer.  Deterministic for a given seed + input order."""
    if strategy in ("simple_corner_down", "simple"):
        blocks = simple_blocks(packages)
    elif strategy in ("generic_corner_down", "generic"):
        blocks = generic_blocks(packages)
    else:
        raise ValueError(f"unknown shadow strategy: {strategy}")

    rng = random.Random(seed)
    rng.shuffle(blocks)

    L = float(profile.internal_length_mm)
    W = float(profile.internal_width_mm)
    H = float(max_height_mm if max_height_mm is not None
              else min(profile.internal_height_mm, profile.door_height_mm))
    height_limit = float(profile.internal_height_mm)

    placements: list[PlacementSpec] = []
    unplaced: list[dict[str, Any]] = []
    trace: list[dict[str, Any]] = []
    corner_total = 0

    for bidx, block in enumerate(blocks):
        if block.meta.get("invalid_dimensions"):
            for p in block.members:
                unplaced.append({
                    "cargo_id": str(getattr(p, "cargo_id", "")),
                    "code": "H", "reason": "数据不完整（尺寸缺失）",
                })
            continue

        # Gate V4.1-A: block mass budget against the SAME payload ceiling the
        # production Validator uses.  Missing G.W. keeps planning mass (never
        # N.W. presented as G.W.) and the block is still rejected if the known
        # mass already exceeds the ceiling — never silently accepted.
        block_mass = sum((m[2] or 0.0) for m in (_member_mass(p) for p in block.members))
        placed_mass = sum((p.planning_mass_kg or 0.0) for p in placements)

        placed_block = False
        last_reject = REJECT_OVERLAP
        orientations = [(block.length_mm, block.width_mm, False)]
        if abs(block.length_mm - block.width_mm) > _EPS:
            orientations.append((block.width_mm, block.length_mm, True))

        cands = _corner_candidates(placements, L, W)
        corner_total += len(cands)
        # Corner-first: nearest to origin first (already sorted); stable tie-break.
        for (x, y) in cands:
            for (l, w, rotated) in orientations:
                if x + l > L + _EPS or y + w > W + _EPS:
                    last_reject = REJECT_GEOMETRY
                    continue
                if placed_mass + block_mass > profile.max_payload_kg + _EPS:
                    last_reject = REJECT_PAYLOAD
                    continue
                z, supporters, reject = (
                    _support_z(x, y, l, w, block.height_mm, placements)
                    if downward else (0.0, [], "")
                )
                if z < 0:
                    last_reject = reject or REJECT_OVERLAP
                    continue
                if z + block.height_mm > height_limit + _EPS:
                    last_reject = REJECT_GEOMETRY
                    continue
                # Expand members bottom-up along Z, preserving identity/mass.
                cursor_z = z
                specs: list[PlacementSpec] = []
                ok = True
                for tier, member in enumerate(block.members):
                    mh = float(getattr(member, "height_mm", 0) or 0)
                    basis, gross, planning = _member_mass(member)
                    supports = list(supporters) if tier == 0 else [specs[-1].package_id]
                    spec = PlacementSpec(
                        package_id=str(getattr(member, "cargo_id", "")),
                        x=x, y=y, z=cursor_z,
                        # Prefer member's own orientation when it differs from the
                        # block footprint; Validator re-checks ORIENTATION_MISMATCH.
                        length_mm=_member_length(member, l, w, rotated),
                        width_mm=_member_width(member, l, w, rotated),
                        height_mm=mh,
                        rotated=rotated, tier=tier,
                        mass_basis=basis, gross_weight_kg=gross,
                        planning_mass_kg=planning,
                        support_below=supports,
                        block_id=f"B{bidx}",
                        source_line_id=getattr(member, "source_line_id", None),
                    )
                    specs.append(spec)
                    cursor_z += mh
                if cursor_z - z > height_limit + _EPS:
                    last_reject = REJECT_GEOMETRY
                    ok = False
                if not ok:
                    continue
                placements.extend(specs)
                trace.append({
                    "block": bidx, "kind": block.kind,
                    "ids": block.ids(), "x": x, "y": y, "z": z,
                    "l": l, "w": w, "rotated": rotated,
                    "support_ids": supporters,
                })
                placed_block = True
                break
            if placed_block:
                break
        if not placed_block:
            for p in block.members:
                unplaced.append({
                    "cargo_id": str(getattr(p, "cargo_id", "")),
                    "code": last_reject,
                    "reason": f"Shadow 候选拒绝：{last_reject}",
                })

    return ShadowResult(
        placements=placements, unplaced=unplaced, trace=trace,
        strategy=strategy, seed=seed, n_blocks=len(blocks),
        corner_candidates_total=corner_total,
    )


def _member_length(member: Any, block_l: float, block_w: float, rotated: bool) -> float:
    """Map block orientation back to the member's real dimensions."""
    ml = float(getattr(member, "length_mm", 0) or 0)
    mw = float(getattr(member, "width_mm", 0) or 0)
    canon = (min(ml, mw), max(ml, mw))
    block_canon = (min(block_l, block_w), max(block_l, block_w))
    if abs(canon[0] - block_canon[0]) <= _EPS and abs(canon[1] - block_canon[1]) <= _EPS:
        # Same canonical footprint: member can adopt the block orientation.
        return block_l
    return ml


def _member_width(member: Any, block_l: float, block_w: float, rotated: bool) -> float:
    ml = float(getattr(member, "length_mm", 0) or 0)
    mw = float(getattr(member, "width_mm", 0) or 0)
    canon = (min(ml, mw), max(ml, mw))
    block_canon = (min(block_l, block_w), max(block_l, block_w))
    if abs(canon[0] - block_canon[0]) <= _EPS and abs(canon[1] - block_canon[1]) <= _EPS:
        return block_w
    return mw
