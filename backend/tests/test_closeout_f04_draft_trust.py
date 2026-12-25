"""FINAL-POLISH CLOSEOUT V1.0 / F-04 — legacy /draft trust boundary.

The legacy whole-snapshot /draft endpoint used to validate & persist the
client's cargo master verbatim.  validate_snapshot only checks self-consistency
(coord dims vs the same client master), so a forged cargo_packages could pass.
After the fix the server overwrites cargo_packages / container_slots /
rule_snapshot from the parent version's stored snapshot before validating and
storing; only layout/draft fields stay client-controlled.

These tests use the isolated app_env fixture (own SQLite), real TestClient.
"""
from __future__ import annotations

import copy

PKG = {
    "cargo_id": "F04-1", "cargo_name": "真实箱",
    "length_mm": 1000, "width_mm": 800, "height_mm": 600,
    "gross_weight_kg": 150.0, "stackable": True, "stackable_known": True,
    "package_count": 1,
}
COORD = {
    "cargo_id": "F04-1", "x": 0, "y": 0, "z": 0,
    "length_mm": 1000, "width_mm": 800, "height_mm": 600,
    "rotated": False, "tier": 0, "support_below": [], "mass_basis": "gross",
    "mass_kg": 150.0,
}


def _create_plan(app_env):
    snap = {
        "cargo_count": 1,
        "cargo_packages": [copy.deepcopy(PKG)],
        "container_slots": [{"slot": 0, "code": "20GP"}],
        "rule_snapshot": {"profile_id": "generic", "version": "f04-v1", "profile": None},
        "per_bin": [{
            "slot": 0, "code": "20GP", "coords": [copy.deepcopy(COORD)],
            "unplaced": [], "placed": 1, "count": 1,
        }],
    }
    resp = app_env.post("/api/v1/loading/simple-packing/v351/plans", json={
        "case_key": "f04-trust-boundary", "snapshot": snap,
        "packages": [copy.deepcopy(PKG)], "algorithm": "UNIT_TEST",
        "solver_version": "V3.5.1", "rule_version": "f04-v1",
        "container_version": "container_specs.py:_PROFILES",
        "anchor_policy": "legacy",
    })
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]


def test_f04_forged_cargo_master_is_overridden_by_parent(app_env):
    """Client swaps dimensions/weights; server must use parent's master."""
    plan = _create_plan(app_env)
    forged_pkg = {
        "cargo_id": "F04-1", "cargo_name": "伪造箱",
        "length_mm": 100, "width_mm": 100, "height_mm": 100,  # forged tiny
        "gross_weight_kg": 1.0, "stackable": True, "stackable_known": True,
        "package_count": 1,
    }
    forged_snap = {
        "cargo_count": 1,
        "cargo_packages": [forged_pkg],
        "container_slots": [{"slot": 0, "code": "40HC"}],  # forged container
        "rule_snapshot": {"profile_id": "sample", "version": "forged", "profile": {"defaults": {}}},
        "per_bin": [{
            "slot": 0, "code": "40HC",
            # Coords kept consistent with the REAL parent master (1000x800).
            # Attack = forged master only; before the fix validate_snapshot would
            # accept it (coords vs forged master = self-consistent).
            "coords": [copy.deepcopy(COORD)],
            "unplaced": [], "placed": 1, "count": 1,
        }],
    }
    resp = app_env.post(
        f"/api/v1/loading/simple-packing/v351/plans/{plan['id']}/draft",
        json={"snapshot": forged_snap, "expected_plan_hash": plan["plan_hash"],
              "operator": "attacker"},
    )
    # The forged master must be overridden by parent, so the valid parent coords
    # still validate: draft succeeds, but stored master is the real one.
    assert resp.status_code == 200, resp.text
    stored = resp.json()["data"]["snapshot"]
    assert stored["cargo_packages"][0]["cargo_name"] == "真实箱"
    assert stored["cargo_packages"][0]["length_mm"] == 1000
    assert stored["container_slots"][0]["code"] == "20GP"
    assert stored["rule_snapshot"]["profile_id"] == "generic"


def test_f04_forged_master_with_inconsistent_coords_is_rejected(app_env):
    """Forged master whose coords disagree with the parent master is rejected."""
    plan = _create_plan(app_env)
    forged_snap = {
        "cargo_count": 1,
        "cargo_packages": [{"cargo_id": "F04-1", "cargo_name": "伪造箱",
                            "length_mm": 100, "width_mm": 100, "height_mm": 100,
                            "gross_weight_kg": 1.0, "stackable": True,
                            "stackable_known": True, "package_count": 1}],
        "container_slots": [{"slot": 0, "code": "20GP"}],
        "rule_snapshot": {"profile_id": "generic", "version": "f04-v1", "profile": None},
        "per_bin": [{
            "slot": 0, "code": "20GP",
            "coords": [{**COORD, "length_mm": 100, "width_mm": 100, "height_mm": 100, "mass_kg": 1.0}],
            "unplaced": [], "placed": 1, "count": 1,
        }],
    }
    resp = app_env.post(
        f"/api/v1/loading/simple-packing/v351/plans/{plan['id']}/draft",
        json={"snapshot": forged_snap, "expected_plan_hash": plan["plan_hash"],
              "operator": "attacker"},
    )
    assert resp.status_code == 422, resp.text
    assert resp.json()["error"]["code"] == "PLAN_COORD_DIM_MISMATCH"


def test_f04_legitimate_layout_edit_still_works(app_env):
    """Only layout fields are client-controlled; a normal draft edit persists."""
    plan = _create_plan(app_env)
    snap = copy.deepcopy(plan["snapshot"])
    snap["per_bin"][0]["coords"][0]["x"] = 500  # legitimate layout change
    resp = app_env.post(
        f"/api/v1/loading/simple-packing/v351/plans/{plan['id']}/draft",
        json={"snapshot": snap, "expected_plan_hash": plan["plan_hash"],
              "operator": "planner"},
    )
    assert resp.status_code == 200, resp.text
    stored = resp.json()["data"]["snapshot"]
    assert stored["per_bin"][0]["coords"][0]["x"] == 500
    assert stored["cargo_packages"][0]["cargo_name"] == "真实箱"


def test_f04_authority_chain_confirm_still_works(app_env):
    """The authoritative /placements/confirm path is untouched by the fix."""
    plan = _create_plan(app_env)
    resp = app_env.post(
        f"/api/v1/loading/simple-packing/v351/plans/{plan['id']}/placements/move",
        json={"operation_id": "f04-move-0001",
              "expected_plan_hash": plan["plan_hash"],
              "cargo_id": "F04-1", "slot": 0,
              "x": 300, "y": 0, "z": 0, "rotated": False},
    )
    # move may legitimately reject on physics; it must not 404/500 (path intact).
    assert resp.status_code in (200, 422), resp.text
