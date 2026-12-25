"""Gate 2D: door aperture + straight-entry path tests.

Covers the six required cases: geometry fits but door blocked; clear path;
wrong load order; support-chain order error; door too narrow; door too low.
Plus state enum, no-mutation, and honesty about unmodelled manoeuvres.
"""

from __future__ import annotations

import copy

import pytest

from app.services.loading.container_specs import ContainerProfile
from app.services.loading.entry_path import (
    ENTRY_PATH_BLOCKED,
    ENTRY_PATH_PASS,
    ENTRY_PATH_UNVERIFIED,
    EntryOptions,
    check_entry_path,
)
from app.services.loading.solver import Placement


BOX = ContainerProfile(
    code="TEST", name="test", internal_length_mm=3000, internal_width_mm=2000,
    internal_height_mm=2000, door_width_mm=1500, door_height_mm=1500,
    max_payload_kg=10000)


def pl(cid, x, y, z, l=500, w=400, h=400, support=()):
    return Placement(
        cargo_id=cid, x=x, y=y, z=z, length_mm=l, width_mm=w, height_mm=h,
        rotated=False, tier=0, mass_basis="test", gross_weight_kg=10,
        planning_mass_kg=10, support_below=list(support))


def item(report, cid):
    return next(r for r in report["items"] if r["cargo_id"] == cid)


# --- 1. geometry fits but door path blocked --------------------------------
def test_geometry_fit_but_entry_blocked_by_earlier_cargo():
    # A near the front spans the full doorway width; B deeper behind it.
    # Force the bad order B-first, then A: A's sweep toward the front hits B.
    a = pl("A", 100, 0, 0, l=500, w=1400, h=500)
    b = pl("B", 1200, 0, 0, l=500, w=1400, h=500)
    report = check_entry_path([a, b], BOX, order=["B", "A"])
    assert item(report, "B")["state"] == ENTRY_PATH_PASS
    assert item(report, "A")["state"] == ENTRY_PATH_BLOCKED
    assert "B" in item(report, "A")["blocking_cargo_ids"]


# --- 2. clear entry path ----------------------------------------------------
def test_clear_entry_path_is_pass_under_modelled_manoeuvre():
    # Front-to-door order: deeper piece first, no door-side blocker.
    front = pl("FRONT", 100, 0, 0)
    back = pl("BACK", 1000, 0, 0)
    report = check_entry_path([back, front], BOX)
    assert all(r["state"] == ENTRY_PATH_PASS for r in report["items"])
    assert report["counts"][ENTRY_PATH_BLOCKED] == 0


# --- 3. wrong load order ----------------------------------------------------
def test_wrong_load_order_detected():
    front = pl("FRONT", 100, 0, 0, w=1400)
    back = pl("BACK", 1000, 0, 0, w=1400)
    good = check_entry_path([front, back], BOX)
    bad = check_entry_path([front, back], BOX, order=["BACK", "FRONT"])
    assert good["counts"][ENTRY_PATH_BLOCKED] == 0
    assert bad["counts"][ENTRY_PATH_BLOCKED] >= 1
    assert bad["loading_order"][0] == "BACK"


# --- 4. support chain order error ------------------------------------------
def test_support_chain_order_error_is_blocked():
    base = pl("BASE", 100, 0, 0)
    top = pl("TOP", 100, 0, 400, support=("BASE",))
    good = check_entry_path([base, top], BOX, order=["BASE", "TOP"])
    assert item(good, "TOP")["support_order_ok"] is True
    bad = check_entry_path([base, top], BOX, order=["TOP", "BASE"])
    assert item(bad, "TOP")["support_order_ok"] is False
    assert item(bad, "TOP")["state"] == ENTRY_PATH_BLOCKED


# --- 5. door width insufficient --------------------------------------------
def test_door_width_insufficient():
    wide = pl("WIDE", 100, 0, 0, w=1600)  # > door_width 1500, < internal 2000
    report = check_entry_path([wide], BOX)
    r = item(report, "WIDE")
    assert r["door_fit"]["fits"] is False
    assert r["state"] == ENTRY_PATH_BLOCKED
    assert "门洞" in r["reason"]


# --- 6. door height insufficient -------------------------------------------
def test_door_height_insufficient():
    tall = pl("TALL", 100, 0, 0, h=1600)  # > door_height 1500
    report = check_entry_path([tall], BOX)
    r = item(report, "TALL")
    assert r["door_fit"]["fits"] is False
    assert r["state"] == ENTRY_PATH_BLOCKED


# --- honesty / invariants ---------------------------------------------------
def test_door_uses_real_aperture_not_internal_dimensions():
    wide = pl("WIDE", 100, 0, 0, w=1600)
    report = check_entry_path([wide], BOX)
    fit = item(report, "WIDE")["door_fit"]
    assert fit["door_width_mm"] == 1500
    assert fit["door_height_mm"] == 1500
    assert 1600 <= BOX.internal_width_mm  # geometrically inside the box


def test_forklift_or_tilt_request_is_never_pass():
    front = pl("FRONT", 100, 0, 0)
    opts = EntryOptions(consider_forklift_clearance=True)
    report = check_entry_path([front], BOX, options=opts)
    assert item(report, "FRONT")["state"] == ENTRY_PATH_UNVERIFIED
    assert "未建模" in item(report, "FRONT")["reason"]


def test_pass_does_not_claim_sea_stability():
    front = pl("FRONT", 100, 0, 0)
    report = check_entry_path([front], BOX)
    assert any("海运动态稳定性" in n for n in report["notes"])
    assert "绑扎" in report["unmodelled"][-1]


def test_inputs_not_mutated():
    placements = [pl("A", 100, 0, 0), pl("B", 1000, 0, 0)]
    snapshot = copy.deepcopy(placements)
    check_entry_path(placements, BOX)
    assert placements == snapshot


def test_state_enum_all_four_present_and_counts_consistent():
    front = pl("FRONT", 100, 0, 0)
    wide = pl("WIDE", 100, 700, 0, w=1600)
    report = check_entry_path([front], BOX)
    assert set(report["counts"]) == {
        "GEOMETRY_FIT", ENTRY_PATH_PASS, ENTRY_PATH_BLOCKED, ENTRY_PATH_UNVERIFIED}
    assert sum(report["counts"].values()) == len(report["items"])
