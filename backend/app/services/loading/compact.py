"""Compactness: CG centring and surplus-space measurement.

V2.1 Gate 4.  Two concerns the solver deliberately does not own:

* **CG centring.**  Floor packing anchors everything toward the (0,0) corner,
  because that is how it finds room.  That leaves the mass hugging one wall even
  when the load is the same size either way.  Sliding *every* placement by the
  same offset is a rigid translation: it cannot create a collision, cannot break
  a support chain and cannot change which piece is on top, so it is safe to do
  after the solve and before the validator sees the plan.  The shift is clamped
  to the container walls, so a tighter box than the container is never assumed.
* **Surplus space.**  Where the empty space actually is, measured from the
  placed geometry — the load's span, the four wall gaps, free floor area, the
  largest rectangle still free on the floor, and the unused height band under
  the applicable cap.  Reports, not promises.

Scope limit, stated here so it cannot be mistaken for more: the largest-free
rectangle is a **two-dimensional grid scan of the container floor** (20 mm
cells).  It answers "how big a rectangle still fits on the floor", and nothing
more.  It is not a 3-D free-space decomposition, does not look above the
rectangle, ignores vertical stacking, reachability and unloading order, and
must not be presented as optimised 3-D fragmentation.  The payload carries an
``estimate`` block saying exactly this.

Nothing here reorders, rotates, restacks or drops cargo.
"""

from __future__ import annotations

import math
from dataclasses import replace

from .container_specs import ContainerProfile
from . import weight_semantics as wsem
from .solver import Placement, SolveResult

_CELL_MM = 20.0  # grid resolution for the largest-free-rectangle scan


def _centre_of_mass(placements: list[Placement]) -> tuple[float, float] | None:
    mass = sum((wsem.mass_of(p) or 0.0) for p in placements)
    if mass <= 0:
        return None
    cx = sum((p.x + p.length_mm / 2.0) * (wsem.mass_of(p) or 0.0)
             for p in placements) / mass
    cy = sum((p.y + p.width_mm / 2.0) * (wsem.mass_of(p) or 0.0)
             for p in placements) / mass
    return cx, cy


def centre_offsets(placements: list[Placement],
                   container: ContainerProfile) -> tuple[float, float]:
    """Wall-clamped translation that puts the centre of mass mid-ship/mid-width."""
    if not placements:
        return 0.0, 0.0
    com = _centre_of_mass(placements)
    if com is None:
        # No usable weights: centre the bounding box instead, which needs no
        # mass data and is still strictly better than hugging one wall.
        min_x = min(p.x for p in placements)
        min_y = min(p.y for p in placements)
        max_x = max(p.x + p.length_mm for p in placements)
        max_y = max(p.y + p.width_mm for p in placements)
        dx = (container.internal_length_mm - (max_x - min_x)) / 2.0 - min_x
        dy = (container.internal_width_mm - (max_y - min_y)) / 2.0 - min_y
        return max(0.0, dx), max(0.0, dy)
    cx, cy = com
    min_x = min(p.x for p in placements)
    min_y = min(p.y for p in placements)
    max_x = max(p.x + p.length_mm for p in placements)
    max_y = max(p.y + p.width_mm for p in placements)
    dx = min(max(container.internal_length_mm / 2.0 - cx, -min_x),
             container.internal_length_mm - max_x)
    dy = min(max(container.internal_width_mm / 2.0 - cy, -min_y),
             container.internal_width_mm - max_y)
    return dx, dy


def centre_solve(solve: SolveResult,
                 container: ContainerProfile) -> tuple[SolveResult, dict]:
    """Translate the whole load so the centre of mass sits mid-ship/mid-width."""
    dx, dy = centre_offsets(solve.placements, container)
    if abs(dx) < 1e-9 and abs(dy) < 1e-9:
        return solve, {"applied": False, "dx_mm": 0.0, "dy_mm": 0.0}
    placements = [
        replace(p, x=p.x + dx, y=p.y + dy) for p in solve.placements
    ]
    report = {
        "applied": True,
        "dx_mm": round(dx, 1),
        "dy_mm": round(dy, 1),
        "method": "RIGID_TRANSLATION",
        "note": "整垛平移：不改变相对位置、支撑关系与层序，仅让重心靠向船舶中线",
    }
    return replace(solve, placements=placements), report


def _mirror_width(placements: list[Placement], width_mm: float) -> list[Placement]:
    """Reflect the load across the container's centre line.

    A reflection of every placement is as rigid as a translation: it keeps the
    spacing, the stacking order and every support relation, because both the
    boxes and the relations between them are mirrored together.  What it changes
    is which wall the mass sits against -- and when the load is not symmetric
    about the centre line, that alone moves the lateral CG.
    """
    return [replace(p, y=width_mm - (p.y + p.width_mm)) for p in placements]


def _lateral_offset(placements: list[Placement],
                    container: ContainerProfile) -> float | None:
    com = _centre_of_mass(placements)
    if com is None:
        return None
    return com[1] - container.internal_width_mm / 2.0


def balance_choice(solve: SolveResult, container: ContainerProfile
                   ) -> tuple[SolveResult, dict]:
    """Pick the layout whose lateral CG is closest to the centre line.

    Lateral balance is a *goal*, not a reading taken afterwards.  Two rigid
    moves are available without touching the packing: slide the whole load
    (``centre_solve``) and mirror it across the centre line.  Both preserve
    collisions, support and layer order, so trying them costs nothing and cannot
    produce an invalid plan -- the only thing that changes is where the mass sits
    across the ship.

    The choice is recorded, with the offsets before and after, so "balanced" is
    a number the operator can check rather than a claim.
    """
    if not solve.placements:
        return solve, {"applied": False, "reason": "no placements"}

    before = _lateral_offset(solve.placements, container)
    candidates = [("as_packed", solve.placements),
                  ("mirrored", _mirror_width(solve.placements,
                                             container.internal_width_mm))]
    best: tuple | None = None
    for name, placements in candidates:
        candidate = solve if name == "as_packed" else replace(solve, placements=placements)
        centred, report = centre_solve(candidate, container)
        offset = _lateral_offset(centred.placements, container)
        score = abs(offset) if offset is not None else float("inf")
        if best is None or score < best[0] - 1e-9:
            best = (score, name, centred, report, offset)

    _score, chosen, solved, report, after = best
    return solved, {
        "applied": bool(report.get("applied")),
        "chosen": chosen,
        "method": "MIRROR_AND_TRANSLATE",
        "offset_before_mm": None if before is None else round(before, 1),
        "offset_after_mm": None if after is None else round(after, 1),
        "improvement_mm": (None if before is None or after is None
                           else round(abs(before) - abs(after), 1)),
        "translation": report,
        "note": ("镜像与整垛平移都不改变相对位置、支撑关系与层序，"
                 "只改变整批货在箱宽方向的位置；偏移量按均匀密度几何中心估算。"),
    }


def _largest_free_rectangle(placements: list[Placement],
                            length_mm: float, width_mm: float) -> dict:
    """Largest axis-aligned free rectangle on the floor, grid-scanned.

    Two-dimensional by construction: only tier-0 footprints are marked, so the
    result is a floor-plane rectangle.  Its height is not considered.
    """
    cols = max(1, int(math.floor(length_mm / _CELL_MM)))
    rows = max(1, int(math.floor(width_mm / _CELL_MM)))
    grid = [[0] * cols for _ in range(rows)]
    for p in placements:
        if p.tier != 0:
            continue
        x0 = max(0, int(p.x // _CELL_MM))
        x1 = min(cols, int(math.ceil((p.x + p.length_mm) / _CELL_MM)))
        y0 = max(0, int(p.y // _CELL_MM))
        y1 = min(rows, int(math.ceil((p.y + p.width_mm) / _CELL_MM)))
        for r in range(y0, y1):
            for c in range(x0, x1):
                grid[r][c] = 1
    best = (0, 0, 0)  # cells, width_cells(rows), length_cells(cols)
    heights = [0] * cols
    for r in range(rows):
        for c in range(cols):
            heights[c] = 0 if grid[r][c] else heights[c] + 1
        stack: list[int] = []
        for c in range(cols + 1):
            current = heights[c] if c < cols else 0
            start = c
            while stack and heights[stack[-1]] >= current:
                top = stack.pop()
                left = stack[-1] + 1 if stack else 0
                area = heights[top] * (c - left)
                if area > best[0]:
                    best = (area, heights[top], c - left)
                start = top
            stack.append(c)
    area_mm2, w_cells, l_cells = best
    return {
        "length_mm": round(l_cells * _CELL_MM, 1),
        "width_mm": round(w_cells * _CELL_MM, 1),
        "area_m2": round(area_mm2 * _CELL_MM * _CELL_MM / 1e6, 3),
    }


def surplus_report(placements: list[Placement], container: ContainerProfile,
                   height_limit_mm: float | None = None) -> dict:
    """Measured leftover space for one container plan.

    Space is reported as the load's span plus the four wall gaps, not as one
    "remaining length": after CG centring the slack sits on one side by design,
    and a single number would read as "full" or "empty" depending on which way
    the load was slid.
    """
    floor = container.internal_length_mm * container.internal_width_mm
    bases = [p for p in placements if p.tier == 0]
    used_base = sum(p.length_mm * p.width_mm for p in bases)
    min_x = min((p.x for p in placements), default=0.0)
    max_x = max((p.x + p.length_mm for p in placements), default=0.0)
    min_y = min((p.y for p in placements), default=0.0)
    max_y = max((p.y + p.width_mm for p in placements), default=0.0)
    max_h = max((p.z + p.height_mm for p in placements), default=0.0)
    ceiling = (height_limit_mm if height_limit_mm is not None
               else container.internal_height_mm)
    return {
        "occupied": {
            "length_span_mm": round(max_x - min_x, 1),
            "width_span_mm": round(max_y - min_y, 1),
            "max_height_mm": round(max_h, 1),
            "bounding_area_m2": round((max_x - min_x) * (max_y - min_y) / 1e6, 3),
        },
        "wall_gaps_mm": {
            "front": round(min_x, 1),
            "rear": round(max(0.0, container.internal_length_mm - max_x), 1),
            "left": round(min_y, 1),
            "right": round(max(0.0, container.internal_width_mm - max_y), 1),
        },
        "free": {
            "length_mm": round(max(0.0, container.internal_length_mm
                                   - (max_x - min_x)), 1),
            "width_mm": round(max(0.0, container.internal_width_mm
                                  - (max_y - min_y)), 1),
            "height_mm": round(max(0.0, ceiling - max_h), 1),
            "floor_area_m2": round(max(0.0, floor - used_base) / 1e6, 3),
            "largest_free_rectangle": _largest_free_rectangle(
                placements, container.internal_length_mm,
                container.internal_width_mm),
        },
        "floor_utilization": round(used_base / floor * 100, 2) if floor else 0.0,
        "height_ceiling_mm": round(ceiling, 1) if ceiling is not None else None,
        "ceiling_source": ("CUSTOMER_HARD_LIMIT" if height_limit_mm is not None
                           and height_limit_mm <= container.internal_height_mm
                           else "CONTAINER_INTERNAL"),
        # Say what kind of measurement this is.  A reader (or another module)
        # must not treat the floor rectangle as a 3-D usable volume.
        "estimate": {
            "kind": "FLOOR_GRID_2D",
            "resolution_mm": _CELL_MM,
            "scope": "CONTAINER_FLOOR_PLANE",
            "usable_volume_claimed": False,
            "caveat": ("最大空余矩形由 20mm 网格在柜底二维扫描得到，只表示底面还能放下的"
                       "矩形尺寸；不考虑该位置上方的高度、竖向叠加、可达性与卸货顺序，"
                       "不等于三维可利用空间。"),
        },
    }
