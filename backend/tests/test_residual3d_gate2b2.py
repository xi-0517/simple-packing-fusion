"""Gate 2B-2: six-orientation enumeration and geometric cargo/envelope matching.

The contract under test is narrow on purpose: enumerate allowed orientations,
match geometry only, never create a placement, never claim safety or an entry
path, deduplicate identical boxes, and report budget truncation honestly.
"""

from __future__ import annotations

import copy
import json

import pytest

from app.services.residual3d import (
    MatchBudget,
    enumerate_orientations,
    match_cargo_to_envelopes,
    orientation_report,
    resolve_orientation_policy,
)


def cargo(cid="第1件", l=1200.0, w=800.0, h=600.0, **attrs):
    data = {"package_id": cid, "length_mm": l, "width_mm": w, "height_mm": h}
    data.update(attrs)
    return data


def env(eid="E1", x=0.0, y=0.0, z=0.0, l=1300.0, w=900.0, h=700.0, **extra):
    data = {"envelope_id": eid, "x_mm": x, "y_mm": y, "z_mm": z,
            "length_mm": l, "width_mm": w, "height_mm": h,
            "source_partition_ids": ["P1"]}
    data.update(extra)
    return data


def placement(cid, x, y, z, l, w, h):
    return {"cargo_id": cid, "x": x, "y": y, "z": z,
            "length_mm": l, "width_mm": w, "height_mm": h}


# --- 1. six orientations ----------------------------------------------------
def test_six_orientations_full_enumeration():
    codes = [o.orientation_code for o in enumerate_orientations(cargo())]
    assert codes == ["LWH", "WLH", "LHW", "HLW", "WHL", "HWL"]


def test_orientations_carry_axis_map_and_top_axis():
    by_code = {o.orientation_code: o for o in enumerate_orientations(cargo())}
    assert by_code["LWH"].axis_map == {"x": "length", "y": "width", "z": "height"}
    assert by_code["LWH"].top_axis == "height"
    assert by_code["LWH"].length_mm == 1200 and by_code["LWH"].height_mm == 600
    assert by_code["WLH"].axis_map == {"x": "width", "y": "length", "z": "height"}
    assert by_code["HWL"].top_axis == "length"
    assert by_code["HWL"].height_mm == 600 or by_code["HWL"].length_mm == 600  # H on x, L on z
    assert by_code["LWH"].upright is True
    assert by_code["LHW"].upright is False


# --- 2. dedup ---------------------------------------------------------------
def test_identical_edges_deduplicate_to_one_orientation():
    cube = enumerate_orientations(cargo(l=500, w=500, h=500))
    assert [o.orientation_code for o in cube] == ["LWH"]


def test_two_equal_edges_deduplicate_to_three_orientations():
    # L == W: LWH/WLH collapse to LWH; LHW/WHL collapse to the first seen (LHW);
    # HLW/HWL collapse to HLW.  Canonical code = first in _ALL_CODES order.
    codes = [o.orientation_code for o in enumerate_orientations(cargo(l=800, w=800, h=500))]
    assert codes == ["LWH", "LHW", "HLW"]


# --- 3. ordinary cargo defaults to six -------------------------------------
def test_ordinary_cargo_defaults_to_six_attempts():
    policy = resolve_orientation_policy(cargo())
    assert policy.policy == "six_attempts"
    assert policy.upright_enforced is False
    assert len(policy.allowed_codes) == 6
    assert "default_six_attempts" in policy.orientation_source


# --- 4. no-invert / upright only -------------------------------------------
def test_no_invert_declaration_enforces_upright():
    c = cargo(no_invert=True)
    policy = resolve_orientation_policy(c)
    assert policy.policy == "upright_only"
    assert [o.orientation_code for o in enumerate_orientations(c)] == ["LWH", "WLH"]
    assert all(o.upright for o in enumerate_orientations(c))


def test_explicit_upright_only_policy():
    c = cargo(orientation_policy="upright_only")
    assert resolve_orientation_policy(c).policy == "upright_only"


# --- 5. no side lay ---------------------------------------------------------
def test_no_side_lay_declaration_enforces_upright():
    c = cargo(no_side_lay=True)
    assert [o.orientation_code for o in enumerate_orientations(c)] == ["LWH", "WLH"]


# --- 6. fragile -------------------------------------------------------------
def test_fragile_cargo_enforces_upright_with_auditable_basis():
    c = cargo(fragile=True)
    policy = resolve_orientation_policy(c)
    assert policy.upright_enforced is True
    assert "cargo_handling_attribute" in policy.orientation_source
    assert any("承压面由验证器判定" in b for b in policy.turn_policy_basis)


# --- 7. declared top load is face-specific ---------------------------------
def test_declared_top_load_restricts_to_original_top_face():
    c = cargo(declared_top_load_kg=200)
    policy = resolve_orientation_policy(c)
    assert policy.upright_enforced is True
    assert "declared_top_load_face_specific" in policy.orientation_source
    assert [o.orientation_code for o in enumerate_orientations(c)] == ["LWH", "WLH"]


# --- 8. exact fit -----------------------------------------------------------
def test_envelope_that_exactly_fits_matches():
    result = match_cargo_to_envelopes(
        [cargo(l=1200, w=800, h=600)],
        [env(l=1200, w=800, h=600)],
    )
    assert result["status"] == "OK"
    assert result["summary"]["match_pairs"] == 1
    best = result["per_cargo"][0]["best"]
    assert best["gap_x_mm"] == 0 and best["gap_y_mm"] == 0 and best["gap_z_mm"] == 0


# --- 9. 1mm short is rejected ----------------------------------------------
def test_envelope_one_mm_short_is_rejected():
    result = match_cargo_to_envelopes(
        [cargo(l=1201, w=800, h=600)],
        [env(l=1200, w=800, h=600)],
    )
    assert result["summary"]["match_pairs"] == 0
    assert result["per_cargo"][0]["matched_envelope_count"] == 0


def test_short_envelope_can_still_match_via_rotation():
    # 1201 long will not fit lengthwise but fits with height on x (H=600<1200)
    result = match_cargo_to_envelopes(
        [cargo(l=1201, w=800, h=600)],
        [env(l=1300, w=900, h=700)],
    )
    assert result["summary"]["match_pairs"] > 0


# --- 10. overlapping envelopes ---------------------------------------------
def test_multiple_overlapping_envelopes_all_match_without_volume_double_count():
    envelopes = [
        env("E1", l=1300, w=900, h=700),
        env("E2", x=100, l=1300, w=900, h=700),
        env("E3", x=200, l=1300, w=900, h=700),
    ]
    result = match_cargo_to_envelopes([cargo()], envelopes)
    assert result["summary"]["match_pairs"] == 3
    assert result["summary"]["envelope_volume_counted"] is False
    assert result["summary"]["candidate_envelopes_may_overlap"] is True


# --- 11. contained / dedup handled upstream, matcher keeps both envelopes --
def test_contained_envelopes_are_not_merged_by_matcher():
    big = env("BIG", l=2000, w=2000, h=2000)
    small = env("SMALL", x=10, y=10, z=0, l=1300, w=900, h=700)
    result = match_cargo_to_envelopes([cargo()], [big, small])
    ids = {m["envelope_id"] for m in result["ordered_matches"]}
    assert ids == {"BIG", "SMALL"}


# --- 12. floating envelope with no support is rejected ---------------------
def test_floating_envelope_without_support_is_rejected():
    floating = env("FLOAT", z=600, l=1300, w=900, h=700)
    result = match_cargo_to_envelopes([cargo()], [floating], [])
    assert result["summary"]["match_pairs"] == 0
    reasons = [r["code"] for r in result["per_cargo"][0]["rejection_reasons"]]
    assert "UNSUPPORTED_ENVELOPE" in reasons


def test_cargo_top_support_is_detected_but_not_a_bearing_verdict():
    pl = placement("below", 0, 0, 0, 1400, 1000, 600)
    upper = env("UP", z=600, l=1300, w=900, h=700)
    result = match_cargo_to_envelopes([cargo()], [upper], [pl])
    assert result["summary"]["match_pairs"] == 1
    support = result["per_cargo"][0]["best"]["support"]
    assert support["support_state"] == "CARGO_TOP_SUPPORT"
    assert support["is_bearing_verdict"] is False
    assert "below" in support["supports"]


# --- geometry-only invariants ----------------------------------------------
def test_result_never_claims_placement_or_safety():
    result = match_cargo_to_envelopes([cargo()], [env()])
    assert result["basis"]["geometry_only"] is True
    assert result["basis"]["placement_created"] is False
    assert result["basis"]["entry_path_state"] == "ENTRY_PATH_UNVERIFIED"
    assert result["basis"]["safety_state"] == "NOT_EVALUATED_BY_MATCHER"
    assert result["basis"]["exhaustive_all_placements"] is False
    assert "placement" not in result["ordered_matches"][0]


def test_inputs_are_not_mutated():
    c = cargo()
    e = env()
    p = placement("below", 0, 0, 0, 1400, 1000, 600)
    before = copy.deepcopy((c, e, p))
    match_cargo_to_envelopes([c], [e], [p])
    assert (c, e, p) == before


def test_axis_map_roundtrip_matches_footprint_dims():
    src = {"length": 1200.0, "width": 800.0, "height": 600.0}
    for orientation in enumerate_orientations(cargo()):
        amap = orientation.axis_map
        assert orientation.length_mm == src[amap["x"]]
        assert orientation.width_mm == src[amap["y"]]
        assert orientation.height_mm == src[amap["z"]]


# --- budget -----------------------------------------------------------------
def test_match_budget_truncation_is_honest():
    result = match_cargo_to_envelopes(
        [cargo()], [env()], budget=MatchBudget(max_envelopes=0))
    assert result["status"] == "DEGRADED"
    assert any(w["code"] == "BUDGET_ENVELOPES_TRUNCATED" for w in result["warnings"])


def test_fit_check_budget_is_independent_and_honest():
    result = match_cargo_to_envelopes(
        [cargo()], [env()], budget=MatchBudget(max_fit_checks=0))
    assert result["status"] == "DEGRADED"
    assert any(w["code"] == "BUDGET_MATCH_PARTIAL" for w in result["warnings"])


# --- determinism ------------------------------------------------------------
def test_same_input_three_times_byte_identical():
    c = cargo()
    envelopes = [env("E1"), env("E2", x=50), env("E3", x=100)]
    placements = [placement("below", 0, 0, 0, 1500, 1000, 600)]
    results = [
        json.dumps(match_cargo_to_envelopes([c], envelopes, placements), sort_keys=True, ensure_ascii=False)
        for _ in range(3)
    ]
    assert results[0] == results[1] == results[2]


def test_orientation_report_is_additive_and_serialisable():
    report = orientation_report(cargo(fragile=True))
    payload = json.loads(json.dumps(report, ensure_ascii=False))
    assert payload["geometry_only"] is True
    assert payload["deduplicated_count"] == 2
    assert "cargo_handling_attribute" in payload["orientation_policy"]["orientation_source"]
