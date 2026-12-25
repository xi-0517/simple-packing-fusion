"""Gate 2B-3: bounded, default-off residual re-fill for simple packing.

Contract: the baseline solve output is byte-identical with the switch off and
untouched even when on; every proposed placement is independently re-verified;
no shared bridge is fabricated; entry path is explicitly unverified; results
are deterministic under fixed budgets.
"""

from __future__ import annotations

import copy
import json

import pytest

from app.services.simple_packing.service import SolveOptions, build_packages, solve_packing
from app.services.residual3d import FillOptions, apply_residual_fill


def pkg(pid, l, w, h, wt=10.0):
    return {
        "package_id": pid, "cargo_name": pid, "quantity": 1,
        "length_mm": l, "width_mm": w, "height_mm": h,
        "weight_kg": wt, "weight_semantics": "verified_gross",
        "weight_unit": "kg", "pieces": 1,
    }


def solve(packages, mode="flat", **opts):
    return solve_packing(
        build_packages(packages), "20GP", 1,
        SolveOptions(layout_mode=mode, include_views=False, **opts))


# --- default off ------------------------------------------------------------
def test_fill_is_default_off_and_baseline_has_no_key():
    result = solve([pkg("A", 1000, 1000, 800), pkg("B", 1000, 1000, 800)])
    assert "residual3d_fill" not in result


def test_default_result_byte_identical_with_switch_present():
    packages = [pkg("A", 1000, 1000, 800), pkg("B", 600, 500, 400),
                pkg("C", 600, 500, 400)]
    off = solve(packages)
    off2 = solve(packages, enable_residual3d=False)
    # result_id is a per-call UUID in the baseline; it is not part of algorithm
    # behaviour and is outside Gate 2B-3's change scope.
    for payload in (off, off2):
        payload.pop("result_id", None)
    assert json.dumps(off, sort_keys=True) == json.dumps(off2, sort_keys=True)


# --- additive: baseline untouched ------------------------------------------
def test_enabled_result_never_mutates_baseline_fields():
    packages = [pkg(f"P{i}", 900, 700, 600, 12) for i in range(12)]
    base = solve(packages, "flat")
    enabled = solve(packages, "flat", enable_residual3d=True)
    assert "residual3d_fill" in enabled
    for key in ("placements", "summary", "status", "unplaced", "containers",
                "verification", "packages"):
        assert enabled[key] == base[key], key


def test_baseline_input_dict_not_mutated_by_apply():
    base = solve([pkg("A", 900, 700, 600), pkg("B", 900, 700, 600)], "flat")
    snapshot = copy.deepcopy(base)
    apply_residual_fill(
        base, [pkg("A", 900, 700, 600), pkg("B", 900, 700, 600)],
        base["container"], 2250.0)
    assert base == snapshot


# --- honesty flags ----------------------------------------------------------
def test_fill_block_is_explicitly_experimental_and_unverified():
    packages = [pkg(f"P{i}", 700, 500, 400) for i in range(20)]
    result = solve(packages, "flat", enable_residual3d=True)
    fill = result["residual3d_fill"]
    assert fill["status"] == "EXPERIMENTAL"
    assert fill["entry_path_state"] == "ENTRY_PATH_UNVERIFIED"
    assert fill["shared_bridges_generated"] is False
    assert fill["exhaustive"] is False
    assert fill["bearing_basis"] == "RECOMPUTED_FROM_PLACEMENT_GRAPH"


def test_accepted_placements_carry_unverified_warning():
    packages = [pkg(f"P{i}", 550, 400, 300) for i in range(30)]
    fill = solve(packages, "flat", enable_residual3d=True)["residual3d_fill"]
    for placement in fill["accepted_placements"]:
        assert "RESIDUAL_FILL_ENTRY_PATH_UNVERIFIED" in placement["warnings"]
        assert placement["support_state"] in ("FLOOR_SUPPORT", "CARGO_TOP_SUPPORT")
        assert len(placement["support_below"]) <= 1  # no fabricated shared bridge


# --- geometry / bearing correctness ----------------------------------------
def test_added_placements_have_positive_dims_and_in_bounds():
    packages = [pkg(f"P{i}", 620, 430, 320) for i in range(24)]
    fill = solve(packages, "flat", enable_residual3d=True)["residual3d_fill"]
    for p in fill["accepted_placements"]:
        assert min(p["length_mm"], p["width_mm"], p["height_mm"]) > 0
        assert p["x"] >= 0 and p["y"] >= 0 and p["z"] >= 0
        assert p["x"] + p["length_mm"] <= 5898  # 20GP internal length + eps
        assert p["z"] + p["height_mm"] <= 2250 + 1


def test_fill_never_exceeds_baseline_plus_available_cargo():
    packages = [pkg(f"P{i}", 800, 600, 500) for i in range(16)]
    fill = solve(packages, "flat", enable_residual3d=True)["residual3d_fill"]
    b, f = fill["baseline"], fill["final"]
    assert f["placed_packages"] == b["placed_packages"] + f["added_packages"]
    assert f["placed_volume_m3"] >= b["placed_volume_m3"]
    assert f["added_volume_m3"] >= 0
    assert f["unplaced_packages"] == b["unplaced_packages"] - f["added_packages"]


# --- no shared bridge on baseline shared layout ----------------------------
def test_no_new_shared_bridge_generated():
    packages = [pkg("BIG", 2400, 1500, 900, 900)]
    packages += [pkg(f"S{i}", 1200, 750, 800, 350) for i in range(4)]
    packages += [pkg(f"T{i}", 500, 400, 300, 8) for i in range(12)]
    result = solve(packages, "shared", enable_residual3d=True)
    fill = result["residual3d_fill"]
    assert fill["shared_bridges_generated"] is False
    baseline_bridge_ids = {b["package_id"] for b in result["shared_loads"]}
    for p in fill["accepted_placements"]:
        assert p["cargo_id"] not in baseline_bridge_ids
        assert len(p["support_below"]) <= 1


# --- budgets / determinism --------------------------------------------------
def test_budget_limits_max_added_packages():
    # Use large-enough packages that flat mode leaves several unplaced, so a
    # fill round actually runs.
    packages = [pkg(f"P{i}", 1200, 1000, 900, 20) for i in range(10)]
    base = solve(packages, "flat")
    assert base["summary"]["unplaced_packages"] > 0
    tight = apply_residual_fill(
        base, [pkg(f"P{i}", 1200, 1000, 900, 20) for i in range(10)],
        base["container"], 2250.0,
        FillOptions(max_rounds=1, max_placements_added=1))
    assert tight["observed"]["rounds_run"] == 1
    assert tight["final"]["added_packages"] <= 1


def _without_timing(fill: dict) -> dict:
    """Strip wall-clock metadata; it is measurement, not a placement decision."""
    clean = copy.deepcopy(fill)
    clean.pop("elapsed_ms", None)
    for r in clean.get("rounds", []):
        r.pop("elapsed_ms", None)
    return clean


def test_same_input_three_times_byte_identical():
    packages = [pkg(f"P{i}", 640, 450, 350, 11) for i in range(22)]
    dumped = []
    for _ in range(3):
        fill = solve(packages, "flat", enable_residual3d=True)["residual3d_fill"]
        dumped.append(json.dumps(_without_timing(fill), sort_keys=True, ensure_ascii=False))
    assert dumped[0] == dumped[1] == dumped[2]


def test_rejections_are_recorded_with_codes():
    packages = [pkg(f"P{i}", 700, 500, 400, 15) for i in range(20)]
    fill = solve(packages, "flat", enable_residual3d=True)["residual3d_fill"]
    assert isinstance(fill["rejections"], list)
    # Every code reported must be one the verifier can actually emit.
    allowed = {"CUMULATIVE_LOAD_EXCEEDED", "NO_SINGLE_REAL_SUPPORT", "OVERLAP",
               "SUPPORT_INCOMPLETE", "OUT_OF_BOUNDS", "ABOVE_HEIGHT_LIMIT",
               "SUPPORT_MISSING", "SUPPORT_HEIGHT_MISMATCH", "PAYLOAD_EXCEEDED",
               "NO_SUPPORT", "INVALID_CANDIDATE"}
    assert set(fill["rejection_codes"]) <= allowed
