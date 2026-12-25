"""P2 regression: real collision math for non-box cargo (Shadow/Research)."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.cargo_library.geometry import (
    Box, Cylinder, Composite, allowed_orientations, box_box_overlap,
    box_support_area, collision_scan, cylinder_box_overlap,
    cylinder_cylinder_overlap, overlap, _segment_distance,
)
from app.services.cargo_library.schema import CONSERVATIVE_APPROX, EXACT


def test_box_box_exact():
    a = Box(0, 0, 0, 100, 100, 100, "A")
    assert box_box_overlap(a, Box(50, 50, 50, 100, 100, 100, "B")) is True
    assert box_box_overlap(a, Box(100, 0, 0, 100, 100, 100, "C")) is False  # touching only
    assert box_box_overlap(a, Box(0, 0, 100, 100, 100, 100)) is False


def test_upright_cylinder_cylinder():
    a = Cylinder(cx=0, cy=0, z0=0, diameter=100, height=200, cargo_id="D1")
    b = Cylinder(cx=80, cy=0, z0=0, diameter=100, height=200, cargo_id="D2")
    hit, cap = overlap(a, b)
    assert hit is True and cap == EXACT  # 80 < r+r=100
    far = Cylinder(cx=120, cy=0, z0=0, diameter=100, height=200)
    assert cylinder_cylinder_overlap(a, far) is False
    above = Cylinder(cx=0, cy=0, z0=200, diameter=100, height=200)
    assert cylinder_cylinder_overlap(a, above) is False  # stacked, no overlap


def test_perpendicular_cylinders_via_segment_distance():
    # upright cylinder at origin and a horizontal cylinder crossing near it
    upright = Cylinder(cx=0, cy=0, z0=0, diameter=100, height=300, cargo_id="U")
    horizontal = Cylinder(cx=0, cy=0, z0=0, diameter=100, height=400,
                          axis="x", x0=-200, cz=150, cargo_id="H")
    hit, cap = overlap(upright, horizontal)
    assert hit is True
    # far above, no overlap
    horizontal_high = Cylinder(cx=0, cy=0, z0=0, diameter=100, height=400,
                               axis="x", x0=-200, cz=500)
    assert cylinder_cylinder_overlap(upright, horizontal_high) is False
    assert _segment_distance((0, 0, 0), (0, 0, 1), (0, 5, 0), (1, 5, 0)) == pytest.approx(5.0)


def test_cylinder_box():
    c = Cylinder(cx=50, cy=50, z0=0, diameter=100, height=200, cargo_id="D")
    b = Box(90, 0, 0, 100, 100, 200, "B")
    hit, cap = cylinder_box_overlap(c, b), EXACT
    assert hit is True and cap == EXACT
    far = Box(150, 0, 0, 100, 100, 200)
    assert cylinder_box_overlap(c, far) is False
    # corner of box just outside circle
    corner = Box(93, 93, 0, 50, 50, 200)
    # closest point (93,93), distance hypot(43,43)=60.8 > r=50 -> no overlap
    assert cylinder_box_overlap(c, corner) is False


def test_side_cylinder_is_conservative():
    side = Cylinder(cx=0, cy=0, z0=0, diameter=100, height=300,
                    axis="x", x0=0, cz=50, cargo_id="S")
    b = Box(20, 40, 0, 60, 60, 60, "B")
    hit, cap = overlap(side, b)
    assert hit is True
    assert cap == CONSERVATIVE_APPROX  # side-laid falls back to AABB


def test_composite_pallet_envelope():
    base = Box(0, 0, 0, 1200, 1000, 150, "P")
    load = Box(50, 50, 150, 1000, 900, 900, "P")
    comp = Composite(base, load, "P")
    env = comp.aabb()
    assert (env.length, env.width, env.height) == (1200, 1000, 1050)
    hit, cap = overlap(comp, Box(1100, 0, 0, 200, 1000, 500))
    assert cap == CONSERVATIVE_APPROX


def test_collision_scan_reports_all_exact_flag():
    shapes = [Box(0, 0, 0, 100, 100, 100, "A"), Box(200, 0, 0, 100, 100, 100, "B")]
    r = collision_scan(shapes)
    assert r["count"] == 0 and r["all_exact"] is True
    shapes.append(Box(50, 50, 50, 100, 100, 100, "C"))
    r = collision_scan(shapes)
    # C overlaps A only (C x:50-150, B x:200-300 -> no overlap)
    assert r["count"] == 1 and r["hits"][0]["a"] == "A" and r["hits"][0]["b"] == "C"


def test_support_area_multi_box_union():
    top = Box(0, 0, 100, 1000, 1000, 100, "TOP")
    b1 = Box(0, 0, 0, 600, 1000, 100, "B1")
    b2 = Box(600, 0, 0, 400, 1000, 100, "B2")
    r = box_support_area(top, [b1, b2])
    assert r["support_area_mm2"] == pytest.approx(1_000_000)
    assert r["ratio"] == pytest.approx(1.0)
    assert len(r["supports"]) == 2
    # floating: no support at correct height
    r0 = box_support_area(top, [Box(0, 0, 0, 1000, 1000, 50)])
    assert r0["support_area_mm2"] == 0 and r0["ratio"] == 0


def test_orientation_policy_never_assumes_six_way():
    assert len(allowed_orientations(100, 80, 60, "fixed")) == 1
    assert len(allowed_orientations(100, 80, 60, "horizontal_90")) == 2
    assert len(allowed_orientations(100, 80, 60, "side_allowed")) == 4
    # upright_only overrides side_allowed
    assert len(allowed_orientations(100, 80, 60, "side_allowed", upright_only=True)) == 1
    # unknown policy fails safe
    assert len(allowed_orientations(100, 80, 60, "bogus")) == 1
