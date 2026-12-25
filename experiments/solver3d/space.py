"""3D empty-space maintenance and candidate generators.

Two comparable candidate generators are implemented:

* :class:`EMSPool` -- maximal empty spaces.  Placing a box splits every
  intersected space into up to six axis-aligned residual slabs, then duplicate
  and dominated spaces are pruned.
* :class:`ExtremePointPool` -- Crainic/Perboli/Tadei style extreme points.  A
  placed box contributes far-x / far-y / top-z points which are projected onto
  a feasible landing level by the constraint checker.

Both generators are pure geometry.  They know nothing about the production
Validator and make no legality claim.
"""
from __future__ import annotations

from typing import Iterable

from .models import Placement3D, Space3D

EPS = 0.5


def dedupe_spaces(spaces: Iterable[Space3D], *, eps: float = EPS) -> list[Space3D]:
    seen: set[tuple[float, float, float, float, float, float]] = set()
    out: list[Space3D] = []
    for s in spaces:
        if s.dx <= eps or s.dy <= eps or s.dz <= eps:
            continue
        key = s.key
        if key in seen:
            continue
        seen.add(key)
        out.append(s)
    return out


def prune_contained(spaces: Iterable[Space3D], *, eps: float = EPS,
                    max_spaces: int = 500) -> list[Space3D]:
    """Drop duplicates and spaces fully contained in another space.

    Containment removal is what keeps the EMS list *maximal*; without it the
    pool grows with every split and candidate generation becomes quadratic in
    the number of placements.  A hard cap keeps worst-case runtime bounded.
    """
    unique = dedupe_spaces(spaces, eps=eps)
    # Larger volume first so a containing space is always considered first.
    unique.sort(key=lambda s: (-round(s.volume, 3), -s.dz, -s.dy, -s.dx, s.key))
    kept: list[Space3D] = []
    for s in unique:
        if any(k.contains(s, eps=eps) for k in kept):
            continue
        # If s contains an existing kept space (should be rare after sort), drop it.
        kept = [k for k in kept if not s.contains(k, eps=eps)]
        kept.append(s)
        if len(kept) >= max_spaces:
            break
    return kept


def split_space_by_box(space: Space3D, box: Space3D, *, eps: float = EPS) -> list[Space3D]:
    """Split one maximal empty space by an overlapping placed box.

    Returns up to six residual slabs.  Slabs may overlap each other (that is
    normal for maximal empty spaces); duplicates/contained slabs are removed by
    :func:`prune_contained` once all splits are applied.
    """
    if not space.overlaps(box, eps=eps):
        return [space]
    x0, y0, z0, x1, y1, z1 = space.x0, space.y0, space.z0, space.x1, space.y1, space.z1
    bx0, by0, bz0, bx1, by1, bz1 = box.x0, box.y0, box.z0, box.x1, box.y1, box.z1
    out: list[Space3D] = []
    # Slab on -x side of the box.
    if bx0 > x0 + eps:
        out.append(Space3D(x0, y0, z0, min(x1, bx0), y1, z1))
    # Slab on +x side.
    if bx1 < x1 - eps:
        out.append(Space3D(max(x0, bx1), y0, z0, x1, y1, z1))
    # Slab on -y side.
    if by0 > y0 + eps:
        out.append(Space3D(x0, y0, z0, x1, min(y1, by0), z1))
    # Slab on +y side.
    if by1 < y1 - eps:
        out.append(Space3D(x0, max(y0, by1), z0, x1, y1, z1))
    # Slab below.
    if bz0 > z0 + eps:
        out.append(Space3D(x0, y0, z0, x1, y1, min(z1, bz0)))
    # Slab above.
    if bz1 < z1 - eps:
        out.append(Space3D(x0, y0, max(z0, bz1), x1, y1, z1))
    return [s for s in out if s.dx > eps and s.dy > eps and s.dz > eps]


class EMSPool:
    """Maximal empty spaces for one container."""

    __slots__ = ("L", "W", "H", "spaces", "splits", "prunes")

    def __init__(self, length_mm: float, width_mm: float, height_mm: float) -> None:
        self.L = float(length_mm)
        self.W = float(width_mm)
        self.H = float(height_mm)
        self.spaces: list[Space3D] = [Space3D(0.0, 0.0, 0.0, self.L, self.W, self.H)]
        self.splits = 0
        self.prunes = 0

    def clone(self) -> "EMSPool":
        copy = EMSPool(self.L, self.W, self.H)
        copy.spaces = list(self.spaces)
        copy.splits = self.splits
        copy.prunes = self.prunes
        return copy

    def occupy(self, box: Space3D) -> int:
        """Remove/split every free space intersecting ``box``."""
        touched = [s for s in self.spaces if s.overlaps(box)]
        if not touched:
            return 0
        untouched = [s for s in self.spaces if not s.overlaps(box)]
        generated: list[Space3D] = []
        for s in touched:
            pieces = split_space_by_box(s, box)
            self.splits += 1
            generated.extend(pieces)
        before = len(untouched) + len(generated)
        merged = prune_contained([*untouched, *generated])
        self.prunes += max(0, before - len(merged))
        self.spaces = merged
        return len(touched)

    def candidate_anchors(self, l: float, w: float, h: float) -> list[tuple[float, float, float]]:
        """Lower corners of every EMS that can fit the oriented box.

        For larger EMS we also include the two far corners on x/y and the far
        corner on x/y together; this lets the scorer choose between hugging the
        origin or hugging the far wall while remaining bounded by the pool.
        """
        out: list[tuple[float, float, float]] = []
        seen: set[tuple[float, float, float]] = set()
        for s in self.spaces:
            if not s.can_fit(l, w, h):
                continue
            xs = (s.x0,) if abs(s.dx - l) <= EPS else (s.x0, s.x1 - l)
            ys = (s.y0,) if abs(s.dy - w) <= EPS else (s.y0, s.y1 - w)
            z = s.z0
            for x in xs:
                for y in ys:
                    pt = (round(x, 3), round(y, 3), round(z, 3))
                    if pt not in seen:
                        seen.add(pt)
                        out.append(pt)
        return out

    def free_volume(self) -> float:
        return sum(s.volume for s in self.spaces)


class ExtremePointPool:
    """3D extreme points generated from placed boxes."""

    __slots__ = ("L", "W", "H", "_pts", "_seen", "pruned")

    def __init__(self, length_mm: float, width_mm: float, height_mm: float) -> None:
        self.L = float(length_mm)
        self.W = float(width_mm)
        self.H = float(height_mm)
        self._pts: list[tuple[float, float, float]] = [(0.0, 0.0, 0.0)]
        self._seen: set[tuple[float, float, float]] = {(0.0, 0.0, 0.0)}
        self.pruned = 0

    def add(self, p: Placement3D) -> None:
        candidates = (
            (p.x + p.length_mm, p.y, p.z),
            (p.x, p.y + p.width_mm, p.z),
            (p.x, p.y, p.z + p.height_mm),
            (p.x + p.length_mm, p.y, p.z + p.height_mm),
            (p.x, p.y + p.width_mm, p.z + p.height_mm),
        )
        for pt in candidates:
            x, y, z = round(pt[0], 3), round(pt[1], 3), round(pt[2], 3)
            if x > self.L + EPS or y > self.W + EPS or z > self.H + EPS:
                continue
            if x < -EPS or y < -EPS or z < -EPS:
                continue
            key = (x, y, z)
            if key in self._seen:
                continue
            self._seen.add(key)
            self._pts.append(key)

    def prune(self, placed: list[Placement3D]) -> int:
        """Remove points strictly inside an occupied box."""
        kept: list[tuple[float, float, float]] = []
        removed = 0
        for pt in self._pts:
            x, y, z = pt
            inside = False
            for p in placed:
                if (p.x + EPS < x < p.x + p.length_mm - EPS
                        and p.y + EPS < y < p.y + p.width_mm - EPS
                        and p.z + EPS < z < p.z + p.height_mm - EPS):
                    inside = True
                    break
            if inside:
                removed += 1
            else:
                kept.append(pt)
        self._pts = kept
        self.pruned += removed
        return removed

    def anchors(self, *, mirror_y: bool = False) -> list[tuple[float, float, float]]:
        key = ((lambda p: (p[2], p[0], -p[1])) if mirror_y
               else (lambda p: (p[2], p[0], p[1])))
        return sorted(self._pts, key=key)
