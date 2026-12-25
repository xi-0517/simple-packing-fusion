"""Point space-status query for the 3D inspection workbench (P4, backend).

The task book is explicit: hovering over an empty pixel is NOT proof of a usable
cuboid.  Space status must come from the authoritative placement data and the
existing EMS empty-box data, never from a client-side fabrication.

Status vocabulary (task book §9.5):
- OCCUPIED        : point lies inside a placed cargo's AABB.
- FREE            : point lies inside a confirmed maximal empty box (EMS).
- RESERVED        : point lies in a declared reserved/fixture region.
- BLOCKED         : point lies outside usable interior (e.g. above door height).
- UNKNOWN         : no reliable data to decide (e.g. empty but no EMS coverage).
- NOT_CALCULATED  : no space analysis data supplied at all.

Every point query also reports distance to the nearest interior wall and to the
door plane, using the authoritative container dimensions supplied by the caller
(which come from container_specs, not a second constant source).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

EPS = 1e-6

# Status constants
OCCUPIED = "OCCUPIED"
FREE = "FREE"
RESERVED = "RESERVED"
BLOCKED = "BLOCKED"
UNKNOWN = "UNKNOWN"
NOT_CALCULATED = "NOT_CALCULATED"


@dataclass
class PlacementBox:
    cargo_id: str
    x: float
    y: float
    z: float
    length_mm: float
    width_mm: float
    height_mm: float
    cargo_name: str = ""
    cargo_type_id: str = "box"

    def contains(self, px: float, py: float, pz: float) -> bool:
        return (self.x - EPS <= px <= self.x + self.length_mm + EPS and
                self.y - EPS <= py <= self.y + self.width_mm + EPS and
                self.z - EPS <= pz <= self.z + self.height_mm + EPS)


@dataclass
class EmptyBox:
    x: float
    y: float
    z: float
    length_mm: float
    width_mm: float
    height_mm: float
    envelope_id: str = ""

    def contains(self, px: float, py: float, pz: float) -> bool:
        return (self.x - EPS <= px <= self.x + self.length_mm + EPS and
                self.y - EPS <= py <= self.y + self.width_mm + EPS and
                self.z - EPS <= pz <= self.z + self.height_mm + EPS)


def query_point(px: float, py: float, pz: float, *,
                interior: dict,
                placements: Iterable[PlacementBox] | None = None,
                empty_boxes: Iterable[EmptyBox] | None = None,
                reserved: Iterable[EmptyBox] | None = None,
                has_space_analysis: bool = False) -> dict:
    """Classify one world point inside a container.

    ``interior`` must supply authoritative dims: length_mm, width_mm, height_mm,
    optionally door_height_mm.  Coordinates follow project convention:
    x = from container head toward door, y = from left wall, z = from floor.
    """
    L = float(interior.get("length_mm") or 0)
    W = float(interior.get("width_mm") or 0)
    H = float(interior.get("height_mm") or 0)
    door_h = float(interior.get("door_height_mm") or H)

    placements = list(placements or [])
    empty_boxes = list(empty_boxes or [])
    reserved = list(reserved or [])

    # 1) outside usable envelope -> BLOCKED (report distance/which wall)
    outside = []
    if px < -EPS or px > L + EPS: outside.append("x")
    if py < -EPS or py > W + EPS: outside.append("y")
    if pz < -EPS or pz > min(H, door_h) + EPS: outside.append("z")

    boundary = {
        "dist_left_wall_mm": round(py, 3),
        "dist_right_wall_mm": round(W - py, 3),
        "dist_head_wall_mm": round(px, 3),
        "dist_door_mm": round(L - px, 3),
        "dist_floor_mm": round(pz, 3),
        "dist_ceiling_mm": round(H - pz, 3),
        "dist_door_header_mm": round(door_h - pz, 3),
    }

    if outside:
        return {
            "x_mm": px, "y_mm": py, "z_mm": pz,
            "status": BLOCKED,
            "reason": "OUTSIDE_USABLE_INTERIOR",
            "outside_axes": outside,
            "boundary": boundary,
            "occupying_cargo": None,
            "containing_envelope": None,
        }

    # 2) reserved / fixture region (authoritative declared region wins)
    for r in reserved:
        if r.contains(px, py, pz):
            return _result(px, py, pz, RESERVED, "RESERVED_REGION", boundary,
                           envelope_id=r.envelope_id)

    # 3) placed cargo occupancy
    for p in placements:
        if p.contains(px, py, pz):
            return _result(px, py, pz, OCCUPIED, "CARGO_AABB", boundary,
                           cargo=p)

    # 4) confirmed empty box (EMS) -> FREE; this is a real cuboid, not a pixel guess
    for e in empty_boxes:
        if e.contains(px, py, pz):
            return _result(px, py, pz, FREE, "EMS_ENVELOPE", boundary,
                           envelope_id=e.envelope_id)

    # 5) empty but no authoritative empty-box coverage -> UNKNOWN (or NOT_CALCULATED)
    status = NOT_CALCULATED if not has_space_analysis and not empty_boxes else UNKNOWN
    reason = "NO_SPACE_ANALYSIS" if status == NOT_CALCULATED else "EMPTY_WITHOUT_EMS_COVERAGE"
    return _result(px, py, pz, status, reason, boundary)


def _result(px, py, pz, status, reason, boundary, cargo=None, envelope_id=None):
    return {
        "x_mm": px, "y_mm": py, "z_mm": pz,
        "status": status,
        "reason": reason,
        "boundary": boundary,
        "occupying_cargo": ({
            "cargo_id": cargo.cargo_id,
            "cargo_name": cargo.cargo_name,
            "cargo_type_id": cargo.cargo_type_id,
            "aabb_mm": [cargo.x, cargo.y, cargo.z,
                        cargo.length_mm, cargo.width_mm, cargo.height_mm],
        } if cargo else None),
        "containing_envelope": envelope_id,
    }


def classify_point_batch(points: Iterable[tuple[float, float, float]], **kwargs) -> dict:
    """Batch classify points; used by hover throttling to avoid repeated setup."""
    results = [query_point(px, py, pz, **kwargs) for px, py, pz in points]
    counts: dict[str, int] = {}
    for r in results:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    return {"points": results, "counts": counts}
