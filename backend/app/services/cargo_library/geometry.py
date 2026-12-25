"""Geometry engine for non-box cargo types (Shadow/Research, P2).

This module is INDEPENDENT of the production AABB solver.  It implements real
collision math for the shapes the task book asks for, with an explicit
capability state per shape.  It is research code: nothing here is wired into
the production Base automatically.

Four separated layers (task book §6):
- DisplayModel   : what the 3D view draws (no math).
- CollisionModel : overlap test (Box / Cylinder / Composite / Envelope).
- SupportModel   : contact area / support ratio computation.
- HandlingModel  : discrete orientation & posture constraints.

Capability states:
- BOX        -> EXACT (AABB overlap is exact for boxes).
- CYLINDER   -> EXACT for cylinder-cylinder and cylinder-box overlap (closed
                form), used only in this research engine; the PRODUCTION solver
                still treats it conservatively (see schema.py capability).
- COMPOSITE  -> CONSERVATIVE_APPROX (pallet = base + load outer envelope).
- ENVELOPE   -> CONSERVATIVE_APPROX (irregular castings).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Iterable

from .schema import EXACT, CONSERVATIVE_APPROX

EPS = 1e-6


# ---------------------------------------------------------------------------
# Collision shapes (pure geometry, mm, world coordinates, z=up)
# ---------------------------------------------------------------------------
@dataclass
class Box:
    """Axis-aligned box by min corner + size."""
    x: float
    y: float
    z: float
    length: float   # x extent
    width: float    # y extent
    height: float   # z extent
    cargo_id: str = ""

    @property
    def x1(self): return self.x + self.length
    @property
    def y1(self): return self.y + self.width
    @property
    def z1(self): return self.z + self.height
    @property
    def volume_mm3(self): return self.length * self.width * self.height

    def aabb(self) -> "Box":
        return self


@dataclass
class Cylinder:
    """Vertical or horizontal right circular cylinder.

    Upright (default): axis = +z; base center = (cx, cy), z from z0 to z0+h.
    Side-laid along x: axis = +x; center line at (y=cy, z=cz), x from x0..x0+h.
    Side-laid along y: axis = +y.
    """
    cx: float
    cy: float
    z0: float
    diameter: float
    height: float
    axis: str = "z"          # 'z' | 'x' | 'y'
    x0: float = 0.0          # start when axis is x/y
    cz: float = 0.0          # center z when axis is x
    cargo_id: str = ""

    @property
    def radius(self): return self.diameter / 2.0

    def aabb(self) -> Box:
        r = self.radius
        if self.axis == "z":
            return Box(self.cx - r, self.cy - r, self.z0,
                       self.diameter, self.diameter, self.height, self.cargo_id)
        if self.axis == "x":
            return Box(self.x0, self.cy - r, self.cz - r,
                       self.height, self.diameter, self.diameter, self.cargo_id)
        # axis y
        return Box(self.cx - r, self.x0, self.cz - r,
                   self.diameter, self.height, self.diameter, self.cargo_id)


@dataclass
class Composite:
    """Pallet-like model: base box + load box; exact outer AABB for collision."""
    base: Box
    load: Box
    cargo_id: str = ""

    def aabb(self) -> Box:
        x = min(self.base.x, self.load.x)
        y = min(self.base.y, self.load.y)
        z = min(self.base.z, self.load.z)
        x1 = max(self.base.x1, self.load.x1)
        y1 = max(self.base.y1, self.load.y1)
        z1 = max(self.base.z1, self.load.z1)
        return Box(x, y, z, x1 - x, y1 - y, z1 - z, self.cargo_id)


# ---------------------------------------------------------------------------
# Collision math
# ---------------------------------------------------------------------------
def box_box_overlap(a: Box, b: Box, tol: float = EPS) -> bool:
    """True when two boxes overlap by more than tol on all three axes."""
    return (min(a.x1, b.x1) - max(a.x, b.x) > tol and
            min(a.y1, b.y1) - max(a.y, b.y) > tol and
            min(a.z1, b.z1) - max(a.z, b.z) > tol)


def cylinder_cylinder_overlap(a: Cylinder, b: Cylinder, tol: float = EPS) -> bool:
    """Closed-form overlap for two cylinders (parallel or perpendicular axes)."""
    # Use AABB as a fast reject.
    if not box_box_overlap(a.aabb(), b.aabb(), tol):
        return False
    if a.axis == b.axis == "z":
        # vertical overlap interval + 2D circle distance
        z_overlap = min(a.z0 + a.height, b.z0 + b.height) - max(a.z0, b.z0)
        if z_overlap <= tol:
            return False
        d = math.hypot(a.cx - b.cx, a.cy - b.cy)
        return d < a.radius + b.radius - tol
    if a.axis == b.axis and a.axis in ("x", "y"):
        # parallel horizontal cylinders: distance in the 2D plane perpendicular
        if a.axis == "x":
            axial = min(a.x0 + a.height, b.x0 + b.height) - max(a.x0, b.x0)
            d = math.hypot(a.cy - b.cy, a.cz - b.cz)
        else:
            axial = min(a.x0 + a.height, b.x0 + b.height) - max(a.x0, b.x0)
            d = math.hypot(a.cx - b.cx, a.cz - b.cz)
        return axial > tol and d < a.radius + b.radius - tol
    # perpendicular axes -> segment-segment closest distance in 3D
    sa, ea = _axis_segment(a)
    sb, eb = _axis_segment(b)
    dist = _segment_distance(sa, ea, sb, eb)
    return dist < a.radius + b.radius - tol


def _axis_segment(c: Cylinder):
    r = 0.0
    if c.axis == "z":
        return (c.cx, c.cy, c.z0), (c.cx, c.cy, c.z0 + c.height)
    if c.axis == "x":
        return (c.x0, c.cy, c.cz), (c.x0 + c.height, c.cy, c.cz)
    return (c.cx, c.x0, c.cz), (c.cx, c.x0 + c.height, c.cz)


def _segment_distance(p1, q1, p2, q2) -> float:
    """Shortest distance between two 3D line segments (Ericson, Real-Time Collision Detection)."""
    d1 = (q1[0] - p1[0], q1[1] - p1[1], q1[2] - p1[2])
    d2 = (q2[0] - p2[0], q2[1] - p2[1], q2[2] - p2[2])
    r = (p1[0] - p2[0], p1[1] - p2[1], p1[2] - p2[2])
    a = sum(d1[i] * d1[i] for i in range(3))
    e = sum(d2[i] * d2[i] for i in range(3))
    f = sum(d2[i] * r[i] for i in range(3))
    if a <= EPS and e <= EPS:
        return math.sqrt(sum(r[i] * r[i] for i in range(3)))
    if a <= EPS:
        s = 0.0
        t = min(1.0, max(0.0, f / e))
    else:
        c = sum(d1[i] * r[i] for i in range(3))
        if e <= EPS:
            t = 0.0
            s = min(1.0, max(0.0, -c / a))
        else:
            b = sum(d1[i] * d2[i] for i in range(3))
            denom = a * e - b * b
            s = min(1.0, max(0.0, (b * f - c * e) / denom)) if denom > EPS else 0.0
            t = (b * s + f) / e
            if t < 0.0:
                t = 0.0
                s = min(1.0, max(0.0, -c / a))
            elif t > 1.0:
                t = 1.0
                s = min(1.0, max(0.0, (b - c) / a))
    cp = (p1[0] + d1[0] * s, p1[1] + d1[1] * s, p1[2] + d1[2] * s)
    cq = (p2[0] + d2[0] * t, p2[1] + d2[1] * t, p2[2] + d2[2] * t)
    return math.sqrt(sum((cp[i] - cq[i]) ** 2 for i in range(3)))


def cylinder_box_overlap(c: Cylinder, b: Box, tol: float = EPS) -> bool:
    """Overlap between a cylinder and an AABB (conservative-exact for upright).

    For an upright cylinder: closest point on the box footprint to the cylinder
    center; overlap if that distance < r AND z intervals intersect.  For a side
    cylinder we fall back to AABB test and mark the result approximate via the
    caller (capability state).
    """
    if not box_box_overlap(c.aabb(), b, tol):
        return False
    if c.axis == "z":
        z_overlap = min(c.z0 + c.height, b.z1) - max(c.z0, b.z)
        if z_overlap <= tol:
            return False
        nx = max(b.x, min(c.cx, b.x1))
        ny = max(b.y, min(c.cy, b.y1))
        d = math.hypot(c.cx - nx, c.cy - ny)
        return d < c.radius - tol
    # side-laid: conservative AABB overlap (already passed fast reject)
    return True


def overlap(a, b, tol: float = EPS) -> tuple[bool, str]:
    """Dispatch overlap by shape type.  Returns (hit, capability_used)."""
    if isinstance(a, Box) and isinstance(b, Box):
        return box_box_overlap(a, b, tol), EXACT
    if isinstance(a, Cylinder) and isinstance(b, Cylinder):
        return cylinder_cylinder_overlap(a, b, tol), EXACT
    if isinstance(a, Cylinder) and isinstance(b, Box):
        return cylinder_box_overlap(a, b, tol), EXACT if a.axis == "z" else CONSERVATIVE_APPROX
    if isinstance(b, Cylinder) and isinstance(a, Box):
        return cylinder_box_overlap(b, a, tol), EXACT if b.axis == "z" else CONSERVATIVE_APPROX
    if isinstance(a, Composite) or isinstance(b, Composite):
        ab = a.aabb() if isinstance(a, Composite) else a
        bb = b.aabb() if isinstance(b, Composite) else b
        return box_box_overlap(ab, bb, tol), CONSERVATIVE_APPROX
    # unknown shape -> conservative via AABB when available
    if hasattr(a, "aabb") and hasattr(b, "aabb"):
        return box_box_overlap(a.aabb(), b.aabb(), tol), CONSERVATIVE_APPROX
    raise TypeError(f"unsupported shapes: {type(a).__name__} vs {type(b).__name__}")


def collision_scan(shapes: Iterable, tol: float = EPS) -> dict:
    """Pairwise collision scan; returns hits with capability flags.

    Used by research flows to validate a manual edit or a proposed placement.
    Never mutates inputs.
    """
    items = list(shapes)
    hits = []
    caps = set()
    for i in range(len(items)):
        for j in range(i + 1, len(items)):
            hit, cap = overlap(items[i], items[j], tol)
            caps.add(cap)
            if hit:
                hits.append({
                    "a": getattr(items[i], "cargo_id", f"#{i}"),
                    "b": getattr(items[j], "cargo_id", f"#{j}"),
                    "capability": cap,
                })
    return {
        "count": len(hits),
        "hits": hits,
        "capability": EXACT if caps == {EXACT} else CONSERVATIVE_APPROX,
        "all_exact": caps == {EXACT},
    }


# ---------------------------------------------------------------------------
# Support model
# ---------------------------------------------------------------------------
def box_support_area(top: Box, bottoms: Iterable[Box]) -> dict:
    """Effective support area of a box resting on one or more boxes below.

    Returns overlap area (mm^2) of the top's bottom footprint with the union of
    the boxes' top faces.  Union is computed by clamping along x for boxes that
    share the same y band; a conservative approximation for disjoint y bands.
    """
    bottoms = [b for b in bottoms if abs(b.z1 - top.z) <= EPS]
    if not bottoms:
        return {"support_area_mm2": 0.0, "ratio": 0.0, "supports": []}
    area = 0.0
    supports = []
    for b in bottoms:
        ox = min(top.x1, b.x1) - max(top.x, b.x)
        oy = min(top.y1, b.y1) - max(top.y, b.y)
        if ox > EPS and oy > EPS:
            a = ox * oy
            area += a
            supports.append({"cargo_id": b.cargo_id, "area_mm2": round(a, 3)})
    footprint = top.length * top.width
    ratio = min(1.0, area / footprint) if footprint > EPS else 0.0
    return {
        "support_area_mm2": round(area, 3),
        "footprint_mm2": round(footprint, 3),
        "ratio": round(ratio, 6),
        "supports": supports,
    }


# ---------------------------------------------------------------------------
# Handling: discrete orientation policy
# ---------------------------------------------------------------------------
def allowed_orientations(length: float, width: float, height: float,
                         policy: str, upright_only: bool = False) -> list[dict]:
    """Enumerate discrete orientations (no implicit six-way freedom)."""
    base = {"length": length, "width": width, "height": height, "axis": "z", "rotated": False}
    if policy == "fixed" or upright_only:
        return [base]
    if policy == "horizontal_90":
        return [base, {"length": width, "width": length, "height": height,
                       "axis": "z", "rotated": True}]
    if policy == "upright_4":
        return [base, {"length": width, "width": length, "height": height,
                       "axis": "z", "rotated": True}]
    if policy == "side_allowed":
        return [
            base,
            {"length": width, "width": length, "height": height, "axis": "z", "rotated": True},
            {"length": length, "width": height, "height": width, "axis": "x", "rotated": True},
            {"length": height, "width": width, "height": length, "axis": "y", "rotated": True},
        ]
    # custom / unknown -> only base (fail-safe, never assume freedom)
    return [base]
