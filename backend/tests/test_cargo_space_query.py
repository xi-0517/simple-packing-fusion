"""P4 backend regression: point space-status query uses authoritative data."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.cargo_library.space_query import (
    BLOCKED, FREE, NOT_CALCULATED, OCCUPIED, RESERVED, UNKNOWN,
    EmptyBox, PlacementBox, classify_point_batch, query_point,
)

INTERIOR = {"length_mm": 5850, "width_mm": 2350, "height_mm": 2350, "door_height_mm": 2250}


def test_point_inside_cargo_is_occupied():
    p = PlacementBox("A", 0, 0, 0, 1000, 1000, 1000, "A货")
    r = query_point(500, 500, 500, interior=INTERIOR, placements=[p])
    assert r["status"] == OCCUPIED
    assert r["occupying_cargo"]["cargo_id"] == "A"


def test_point_in_ems_empty_box_is_free_cuboid_not_pixel_guess():
    e = EmptyBox(1000, 0, 0, 1000, 1000, 500, "ENV-1")
    r = query_point(1500, 500, 250, interior=INTERIOR, empty_boxes=[e],
                    has_space_analysis=True)
    assert r["status"] == FREE
    assert r["containing_envelope"] == "ENV-1"


def test_empty_without_ems_coverage_is_unknown_never_green():
    r = query_point(3000, 1000, 100, interior=INTERIOR, placements=[],
                    empty_boxes=[], has_space_analysis=True)
    assert r["status"] == UNKNOWN
    r2 = query_point(3000, 1000, 100, interior=INTERIOR,
                     has_space_analysis=False)
    assert r2["status"] == NOT_CALCULATED


def test_outside_interior_and_door_header_is_blocked():
    assert query_point(-10, 100, 100, interior=INTERIOR)["status"] == BLOCKED
    assert query_point(100, 100, 2300, interior=INTERIOR)["status"] == BLOCKED  # > door 2250
    r = query_point(5900, 100, 100, interior=INTERIOR)
    assert r["status"] == BLOCKED and "x" in r["outside_axes"]


def test_boundary_distances():
    r = query_point(100, 200, 300, interior=INTERIOR)
    b = r["boundary"]
    assert b["dist_left_wall_mm"] == 200
    assert b["dist_right_wall_mm"] == 2150
    assert b["dist_head_wall_mm"] == 100
    assert b["dist_door_mm"] == 5750
    assert b["dist_floor_mm"] == 300


def test_reserved_wins_over_empty():
    e = EmptyBox(1000, 0, 0, 2000, 2000, 1000, "ENV-1")
    reserved = EmptyBox(1500, 500, 100, 200, 200, 200, "FIX-1")
    r = query_point(1600, 600, 200, interior=INTERIOR,
                    empty_boxes=[e], reserved=[reserved], has_space_analysis=True)
    assert r["status"] == RESERVED
    assert r["containing_envelope"] == "FIX-1"


def test_batch_counts():
    p = PlacementBox("A", 0, 0, 0, 100, 100, 100)
    r = classify_point_batch([(50, 50, 50), (500, 500, 500)],
                             interior=INTERIOR, placements=[p], has_space_analysis=True)
    assert r["counts"].get(OCCUPIED) == 1
    assert len(r["points"]) == 2
