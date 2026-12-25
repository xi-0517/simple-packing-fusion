"""Deterministic floor packing and constrained stacking.

The floor solver is a bottom-left fill: each physical package is considered in
a deterministic order (largest footprint first), both allowed footprint
orientations are tried, and the package is placed at the lowest (x, then y)
position that stays inside the container and does not overlap an existing
placement.  Packages that cannot fit are returned as unplaced with the reason
-- the solver never fabricates a fit.

This is an explainable heuristic, not a global optimizer, and it is labelled as
such.  Stacking is deliberately strict:

* the lower package must be explicitly marked stackable;
* its confirmed maximum top load and maximum stack layers must both be present;
* the upper package must also be marked stackable and have a known mass;
* the upper footprint must be fully supported by the lower package;
* the cumulative mass above every package in the stack must stay within its
  confirmed top-load limit.

If any of those facts is missing the pair is not stacked.  A trial stack is
never silently treated as safe.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

from .container_specs import ContainerProfile
from .manifest import CargoPackage
from .weight_semantics import classify as classify_weight
from .weight_semantics import is_verified_gross
from .weight_semantics import planning_mass as planning_mass_of

_EPS = 0.001


@dataclass
class Placement:
    cargo_id: str
    x: float
    y: float
    z: float
    length_mm: float  # oriented footprint along x
    width_mm: float   # oriented footprint along y
    height_mm: float  # vertical
    rotated: bool
    tier: int
    #: Weight class from ``weight_semantics`` (gross | line_total_gross | net |
    #: line_total_net | package_total_unlabelled | estimated | missing).
    mass_basis: str
    #: The verified gross weight, when the source actually declared one.  It is
    #: ``None`` for a package whose only weight is a net figure — the mass still
    #: exists, it just is not a gross weight.
    gross_weight_kg: float | None
    #: The mass this placement was actually planned with (verified gross when
    #: available, otherwise the net weight).  Every balance / CG / payload
    #: calculation reads this, so "no verified gross" never turns the mass into
    #: zero; it only turns the conclusion into a provisional one.
    planning_mass_kg: float | None = None
    support_below: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    validated: bool = False
    source_line_id: str | None = None
    stack_id: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)

    @property
    def footprint_area_mm2(self) -> float:
        return self.length_mm * self.width_mm


@dataclass
class SolveResult:
    placements: list[Placement]
    unplaced: list[dict]
    occupied_length_mm: float
    occupied_width_mm: float
    used_volume_m3: float
    heuristic: str
    stacking_requested: bool = False
    stacked_count: int = 0

    def to_dict(self) -> dict:
        return {
            "placements": [p.to_dict() for p in self.placements],
            "unplaced": self.unplaced,
            "occupied_length_mm": self.occupied_length_mm,
            "occupied_width_mm": self.occupied_width_mm,
            "used_volume_m3": self.used_volume_m3,
            "heuristic": self.heuristic,
            "stacking_requested": self.stacking_requested,
            "stacked_count": self.stacked_count,
        }


def _orientations(p: CargoPackage, max_height: float | None = None) -> list[tuple[float, float, float, bool]]:
    if not (p.length_mm and p.width_mm and p.height_mm):
        return []
    if min(p.length_mm, p.width_mm, p.height_mm) <= 0:
        return []
    options = [(p.length_mm, p.width_mm, p.height_mm, False)]
    if p.can_rotate_90 and abs(p.length_mm - p.width_mm) > _EPS:
        options.append((p.width_mm, p.length_mm, p.height_mm, True))
    if max_height is not None:
        options = [o for o in options if o[2] <= max_height + _EPS]
    return options


def _fits(x: float, y: float, l: float, w: float, container: ContainerProfile,
          placed: list[Placement], width_limit_mm: float | None = None) -> bool:
    if x < -_EPS or y < -_EPS:
        return False
    width_limit = container.internal_width_mm if width_limit_mm is None else min(
        float(width_limit_mm), container.internal_width_mm)
    if x + l > container.internal_length_mm + _EPS or y + w > width_limit + _EPS:
        return False
    for q in placed:
        if (x < q.x + q.length_mm - _EPS and x + l > q.x + _EPS
                and y < q.y + q.width_mm - _EPS and y + w > q.y + _EPS):
            return False
    return True


def _candidate_positions(placed: list[Placement]) -> list[tuple[float, float]]:
    """Bottom-left candidate corners: origin plus each package's far edges."""
    positions = {(0.0, 0.0)}
    for q in placed:
        positions.add((q.x + q.length_mm, q.y))
        positions.add((q.x, q.y + q.width_mm))
    return sorted(positions, key=lambda c: (c[0], c[1]))


def _mass_of(p: CargoPackage) -> float | None:
    """The mass a package is planned with.

    ``planning_mass_kg`` wins when the parser set it; otherwise fall back to the
    gross then net field so hand-built packages (tests, external imports) keep
    working.  A package with only a net weight still has a mass — using zero here
    would silently turn every balance and CG calculation into an empty exercise.
    """
    return planning_mass_of(p)


def _mass_basis(p: CargoPackage) -> str:
    """What kind of weight ``_mass_of`` just returned, per ``weight_semantics``.

    A populated gross field is not evidence on its own: a packing list whose only
    weight column is headed ``TOTAL.W`` fills that field with a net figure, and
    calling that "gross" is what made every payload conclusion wrong.
    """
    declared = getattr(p, "planning_mass_basis", None)
    # ``missing`` is the dataclass default, not a statement about the cargo; a
    # package built before FIX-1 carries it while still holding a usable weight,
    # so fall back to classification instead of trusting the empty default.
    if declared and str(declared) != "missing":
        return str(declared)
    return classify_weight(p)


def _verified_gross(p: CargoPackage) -> float | None:
    """The gross weight only when the source declared gross.

    ``None`` here is the honest answer for a package that only has a net figure:
    the mass still exists (``_mass_of``), it just is not a gross weight, and no
    payload verdict may be built on it.
    """
    return p.gross_weight_kg if is_verified_gross(_mass_basis(p)) else None


def _support_contains(base: Placement, x: float, y: float, l: float, w: float) -> bool:
    return (x >= base.x - _EPS and y >= base.y - _EPS
            and x + l <= base.x + base.length_mm + _EPS
            and y + w <= base.y + base.width_mm + _EPS)


def _ancestors(pid: str, by_id: dict[str, Placement], seen: set[str] | None = None) -> list[str]:
    seen = seen or set()
    out: list[str] = []
    node = by_id.get(pid)
    if not node:
        return out
    for parent in node.support_below:
        if parent in seen or parent not in by_id:
            continue
        seen.add(parent)
        out.append(parent)
        out.extend(_ancestors(parent, by_id, seen))
    return out


def _maxrects_floor(ordered: list[CargoPackage],
                    container: ContainerProfile,
                    width_limit_mm: float | None = None) -> tuple[list[Placement], list[dict]]:
    """Deterministic MaxRects-style floor packing (best short-side fit).

    Bottom-left fill leaves avoidable gaps on mixed carton sizes: on the real
    发货单 it placed 18 of 22 packages although the total footprint is below the
    floor area.  MaxRects tracks the remaining free rectangles and places each
    carton into the tightest one, which is still a heuristic but a much better
    one for this kind of mixed-size list.  It is deterministic and bounded.
    """
    length = container.internal_length_mm
    width = container.internal_width_mm if width_limit_mm is None else min(
        float(width_limit_mm), container.internal_width_mm)
    free: list[tuple[float, float, float, float]] = [(0.0, 0.0, float(length), float(width))]
    placements: list[Placement] = []
    unplaced: list[dict] = []

    for p in ordered:
        options = _orientations(p, container.internal_height_mm)
        if not options:
            reason = "缺少尺寸" if not (p.length_mm and p.width_mm and p.height_mm) else "高度超过箱体内高"
            unplaced.append({"cargo_id": p.cargo_id, "reason": reason})
            continue
        best = None
        for l, w, h, rotated in options:
            for index, (fx, fy, fw, fh) in enumerate(free):
                if l > fw + _EPS or w > fh + _EPS:
                    continue
                score = (
                    min(fw - l, fh - w),
                    max(fw - l, fh - w),
                    fy,
                    fx,
                    index,
                )
                if best is None or score < best[0]:
                    best = (score, fx, fy, l, w, h, rotated)
        if best is None:
            unplaced.append({"cargo_id": p.cargo_id,
                             "reason": f"在 {container.code} 单层内找不到不重叠的位置（含允许的 90° 旋转）"})
            continue

        _, x, y, l, w, h, rotated = best
        placements.append(Placement(
            cargo_id=p.cargo_id, x=x, y=y, z=0,
            length_mm=l, width_mm=w, height_mm=h,
            rotated=rotated, tier=0,
            mass_basis=_mass_basis(p),
            gross_weight_kg=_verified_gross(p), planning_mass_kg=_mass_of(p),
            warnings=[],
            source_line_id=p.source_line_id,
        ))
        next_free: list[tuple[float, float, float, float]] = []
        for (fx, fy, fw, fh) in free:
            if x >= fx + fw - _EPS or x + l <= fx + _EPS or y >= fy + fh - _EPS or y + w <= fy + _EPS:
                next_free.append((fx, fy, fw, fh))
                continue
            if x > fx + _EPS:
                next_free.append((fx, fy, x - fx, fh))
            if x + l < fx + fw - _EPS:
                next_free.append((x + l, fy, fx + fw - (x + l), fh))
            if y > fy + _EPS:
                next_free.append((fx, fy, fw, y - fy))
            if y + w < fy + fh - _EPS:
                next_free.append((fx, y + w, fw, fy + fh - (y + w)))
        pruned: list[tuple[float, float, float, float]] = []
        for a in next_free:
            if a[2] <= _EPS or a[3] <= _EPS:
                continue
            contained = False
            for b in next_free:
                if a == b:
                    continue
                if (a[0] >= b[0] - _EPS and a[1] >= b[1] - _EPS
                        and a[0] + a[2] <= b[0] + b[2] + _EPS
                        and a[1] + a[3] <= b[1] + b[3] + _EPS):
                    contained = True
                    break
            if not contained and a not in pruned:
                pruned.append(a)
        free = pruned

    return placements, unplaced


def solve_floor(packages: list[CargoPackage], container: ContainerProfile,
                sort_by_footprint: bool = True,
                allow_stacking: bool = False,
                width_limit_mm: float | None = None) -> SolveResult:
    ordered = list(packages)
    if sort_by_footprint:
        ordered.sort(key=lambda p: (
            -((p.length_mm or 0) * (p.width_mm or 0)),
            -(max(p.length_mm or 0, p.width_mm or 0)),
            p.cargo_id,
        ))

    placements: list[Placement] = []
    unplaced: list[dict] = []
    package_by_id = {p.cargo_id: p for p in packages}

    for p in ordered:
        options = _orientations(p, container.internal_height_mm)
        if not options:
            reason = "缺少尺寸" if not (p.length_mm and p.width_mm and p.height_mm) else "高度超过箱体内高"
            unplaced.append({"cargo_id": p.cargo_id, "reason": reason})
            continue
        best = None
        for l, w, h, rotated in options:
            for x, y in _candidate_positions(placements):
                if _fits(x, y, l, w, container, placements, width_limit_mm):
                    candidate = (x, y, l, w, h, rotated)
                    if best is None or (x, y) < (best[0], best[1]):
                        best = candidate
                    break
        if best is None:
            unplaced.append({"cargo_id": p.cargo_id,
                             "reason": f"在 {container.code} 单层内找不到不重叠的位置（含允许的 90° 旋转）"})
            continue
        x, y, l, w, h, rotated = best
        placements.append(Placement(
            cargo_id=p.cargo_id, x=x, y=y, z=0,
            length_mm=l, width_mm=w, height_mm=h,
            rotated=rotated, tier=0,
            mass_basis=_mass_basis(p),
            gross_weight_kg=_verified_gross(p), planning_mass_kg=_mass_of(p),
            warnings=[],
            source_line_id=p.source_line_id,
        ))

    # Try the MaxRects candidate and keep the better result: fewer unplaced
    # packages first, then shorter occupied length.
    mr_placements, mr_unplaced = _maxrects_floor(ordered, container, width_limit_mm)
    def _score(placements_: list[Placement], unplaced_: list[dict]) -> tuple[int, float]:
        occupied = max((q.x + q.length_mm for q in placements_), default=0.0)
        return (len(unplaced_), round(occupied, 3))
    if _score(mr_placements, mr_unplaced) < _score(placements, unplaced):
        placements, unplaced = mr_placements, mr_unplaced

    stacked_count = 0
    if allow_stacking and unplaced:
        placements, still_unplaced, stacked_count = _stack_unplaced(
            unplaced, placements, package_by_id, container,
            width_limit_mm=width_limit_mm,
        )
        unplaced = still_unplaced

    occ_l = max((q.x + q.length_mm for q in placements), default=0)
    occ_w = max((q.y + q.width_mm for q in placements), default=0)
    used_vol = sum(q.length_mm * q.width_mm * q.height_mm for q in placements) / 1e9
    return SolveResult(
        placements=placements, unplaced=unplaced,
        occupied_length_mm=round(occ_l, 1), occupied_width_mm=round(occ_w, 1),
        used_volume_m3=round(used_vol, 4),
        heuristic=("maxrects best-short-side / bottom-left best-of"
                   + (", constrained stacking for overflow" if allow_stacking else "")),
        stacking_requested=allow_stacking,
        stacked_count=stacked_count,
    )


def expand_with_buffer(base: SolveResult, packages: list[CargoPackage],
                       container: ContainerProfile, target_end_mm: float,
                       allowed_end_mm: float) -> SolveResult:
    """Preserve main-band placements and add overflow next to the buffer edge.

    This is deliberately not a second free solve: moving already-valid main-band
    cargo into the buffer would violate the strategy's "main band first" rule.
    Each overflow package is right-aligned to the mandatory reserve boundary and
    placed into a free longitudinal slot.
    """
    placements = list(base.placements)
    unplaced = list(base.unplaced)
    by_id = {p.cargo_id: p for p in packages}
    still: list[dict] = []
    for item in unplaced:
        p = by_id.get(item["cargo_id"])
        if p is None:
            still.append(item)
            continue
        options = _orientations(p, container.internal_height_mm)
        placed = False
        for l, w, h, rotated in sorted(options, key=lambda o: (-o[1], o[0])):
            if w > allowed_end_mm + _EPS:
                continue
            y = max(target_end_mm, allowed_end_mm - w)
            if y < -_EPS or y + w > allowed_end_mm + _EPS:
                continue
            xs = [0.0] + sorted({round(q.x + q.length_mm, 3) for q in placements})
            for x in xs:
                if x + l > container.internal_length_mm + _EPS:
                    continue
                if not _fits(x, y, l, w, container, placements, allowed_end_mm):
                    continue
                placements.append(Placement(
                    cargo_id=p.cargo_id, x=x, y=y, z=0,
                    length_mm=l, width_mm=w, height_mm=h,
                    rotated=rotated, tier=0,
                    mass_basis=_mass_basis(p), gross_weight_kg=_verified_gross(p), planning_mass_kg=_mass_of(p),
                    warnings=["缓冲区扩展：右侧 20% 预留区未占用"],
                    source_line_id=p.source_line_id,
                ))
                placed = True
                break
            if placed:
                break
        if not placed:
            still.append(item)
    occ_l = max((q.x + q.length_mm for q in placements), default=0)
    occ_w = max((q.y + q.width_mm for q in placements), default=0)
    used_vol = sum(q.length_mm * q.width_mm * q.height_mm for q in placements) / 1e9
    return SolveResult(
        placements=placements, unplaced=still,
        occupied_length_mm=round(occ_l, 1), occupied_width_mm=round(occ_w, 1),
        used_volume_m3=round(used_vol, 4),
        heuristic=base.heuristic + ", buffer overflow (main preserved)",
        stacking_requested=base.stacking_requested, stacked_count=base.stacked_count,
    )


def _stack_unplaced(unplaced: list[dict], placements: list[Placement],
                    package_by_id: dict[str, CargoPackage],
                    container: ContainerProfile,
                    width_limit_mm: float | None = None) -> tuple[list[Placement], list[dict], int]:
    """Try to place floor-overflow packages on top of confirmed stack bases."""
    still: list[dict] = []
    placed_ids = {q.cargo_id for q in placements}
    by_id = {q.cargo_id: q for q in placements}
    load_above: dict[str, float] = {}
    chain_height: dict[str, int] = {}
    has_direct_top: set[str] = set()
    stacked = 0

    def recompute() -> None:
        """Recompute the load and layer chain from the current placements."""
        mass_by = {q.cargo_id: (_mass_of(package_by_id[q.cargo_id]) or 0.0)
                   for q in placements if q.cargo_id in package_by_id}

        def above(pid: str) -> float:
            total = 0.0
            for child in placements:
                if pid in child.support_below:
                    total += mass_by.get(child.cargo_id, 0.0) + above(child.cargo_id)
            return total

        def layers(pid: str) -> int:
            kids = [child for child in placements if pid in child.support_below]
            return 1 + (max((layers(k.cargo_id) for k in kids), default=0))

        for q in placements:
            load_above[q.cargo_id] = above(q.cargo_id)
            chain_height[q.cargo_id] = layers(q.cargo_id) - 1

    recompute()

    for item in unplaced:
        p = package_by_id.get(item["cargo_id"])
        if p is None:
            still.append(item)
            continue
        p_mass = _mass_of(p)
        if not p.stackable or not p.stackable_known:
            still.append({"cargo_id": p.cargo_id,
                          "reason": "单层无法放置；该包装未确认可堆码，禁止堆码"})
            continue
        if p.fragile:
            still.append({"cargo_id": p.cargo_id,
                          "reason": "单层无法放置；包装标记易碎，禁止堆码"})
            continue
        if p.gross_weight_kg is None or p_mass is None or p_mass <= 0:
            still.append({"cargo_id": p.cargo_id,
                          "reason": "单层无法放置；缺少毛重，无法校验堆码顶载荷"})
            continue
        options = _orientations(p, container.internal_height_mm)
        if not options:
            still.append({"cargo_id": p.cargo_id, "reason": "尺寸不足或高度超过箱体内高"})
            continue

        best: tuple | None = None
        for base in sorted(placements, key=lambda q: (q.tier, q.z, q.x, q.y, q.cargo_id)):
            if base.cargo_id in has_direct_top:
                continue
            base_pkg = package_by_id.get(base.cargo_id)
            if base_pkg is None:
                continue
            if not base_pkg.stackable or not base_pkg.stackable_known:
                continue
            if base_pkg.fragile:
                continue
            if base_pkg.max_top_load_kg is None or base_pkg.max_top_load_kg <= 0:
                continue
            if base_pkg.max_stack_layers is None or base_pkg.max_stack_layers < 2:
                continue
            chain = [base.cargo_id] + _ancestors(base.cargo_id, by_id)
            if any(
                package_by_id[node.cargo_id].max_stack_layers is None
                or chain_height.get(node.cargo_id, 0) + 2
                > package_by_id[node.cargo_id].max_stack_layers
                for node in [by_id[n] for n in chain if n in by_id]
            ):
                continue
            if any(
                load_above.get(node, 0.0) + p_mass
                > package_by_id[node].max_top_load_kg + _EPS
                for node in chain
                if package_by_id.get(node) and package_by_id[node].max_top_load_kg is not None
            ):
                continue
            base_top = base.z + base.height_mm
            for l, w, h, rotated in options:
                if base_top + h > container.internal_height_mm + _EPS:
                    continue
                if not _support_contains(base, base.x, base.y, l, w):
                    # Try centring on the support; still fully contained.
                    cx = base.x + (base.length_mm - l) / 2
                    cy = base.y + (base.width_mm - w) / 2
                else:
                    cx, cy = base.x, base.y
                if not _support_contains(base, cx, cy, l, w):
                    continue
                if _fits(cx, cy, l, w, container, [q for q in placements if q.tier == base.tier + 1],
                         width_limit_mm):
                    candidate = (base, cx, cy, l, w, h, rotated)
                    if best is None or (base.z, cx, cy) < (best[0].z, best[1], best[2]):
                        best = candidate
                    break
        if best is None:
            still.append({"cargo_id": p.cargo_id,
                          "reason": "单层无法放置；没有满足堆码许可、顶载荷、层数及支撑条件的下层包装"})
            continue

        base, cx, cy, l, w, h, rotated = best
        new_placement = Placement(
            cargo_id=p.cargo_id, x=cx, y=cy, z=base.z + base.height_mm,
            length_mm=l, width_mm=w, height_mm=h,
            rotated=rotated, tier=base.tier + 1,
            mass_basis=_mass_basis(p),
            gross_weight_kg=p_mass,
            support_below=[base.cargo_id],
            warnings=[f"试算堆码：支撑于 {base.cargo_id}；需现场确认包装承重"],
            source_line_id=p.source_line_id,
        )
        placements.append(new_placement)
        by_id[p.cargo_id] = new_placement
        placed_ids.add(p.cargo_id)
        has_direct_top.add(base.cargo_id)
        recompute()
        stacked += 1

    return placements, still, stacked


def door_passable(p: CargoPackage, container: ContainerProfile,
                  length_mm: float | None = None, width_mm: float | None = None,
                  height_mm: float | None = None) -> bool:
    """Can this package physically pass the door in an allowed attitude?

    The height axis never becomes horizontal unless side-laying is explicitly
    supported (it is not in this release).  With 90-degree floor rotation the
    narrower horizontal dimension can face the door clear width.
    """
    l = length_mm if length_mm is not None else p.length_mm
    w = width_mm if width_mm is not None else p.width_mm
    h = height_mm if height_mm is not None else p.height_mm
    if not (l and w and h):
        return False
    if h > container.door_height_mm + _EPS:
        return False
    horizontal = min(l, w) if p.can_rotate_90 else w
    return horizontal <= container.door_width_mm + _EPS
