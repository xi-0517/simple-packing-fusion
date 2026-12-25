"""The wire contract the loading-preference panel depends on.

The panel is only as honest as the endpoint behind it, so these tests drive the
real API with the exact body the page builds (`loading_preferences` as its own
field on `/loading/solve`, nested inside `strategy` on the profile-plan endpoint)
and check what comes back:

* no preference block -> no receipt, and the request is the old one;
* N-layer strategy -> the receipt says `solver_executed`, with per-package
  distances that match the emitted coordinates;
* two-layer strategy -> `solver_executed=false` plus the reason code, never a
  silent success;
* a line id on a multi-package line -> unresolved, which is why the panel offers
  the expanded package ids instead of the manifest row id.
"""

from __future__ import annotations

import pytest

from app.services.loading.manifest import CargoPackage


def _package(name: str, *, length=1170.0, width=2350.0, height=800.0,
             mass=200.0, count=1.0) -> CargoPackage:
    return CargoPackage(
        cargo_id=name, description=name, package_type="CTN", quantity=count,
        package_count=count, length_mm=length, width_mm=width, height_mm=height,
        gross_weight_kg=mass, net_weight_kg=mass * 0.9,
        planning_mass_kg=mass, planning_mass_basis="per_package",
        physical_package_id=f"{name}-BOX", case_id=name, source_line_id=name,
        can_rotate_90=False,
    )


def _wire(package: CargoPackage) -> dict:
    return {key: getattr(package, key) for key in package.__dataclass_fields__}


#: Five 1170 mm cartons fill a 5850 mm 20GP exactly, so "distance to the door" is
#: the arrangement's own answer rather than an artefact of the centring step.
FIVE = [_package(name) for name in ("A-1", "B-1", "C-1", "D-1", "Z-1")]

N_LAYER = {
    "strategy_code": "N_LAYER_CONSTRAINT_AWARE", "target_layers": 1,
    "merge_singles": False, "top_off_singles": False,
    "allow_rotation": True, "trial_mode": True,
}


def _preferences(**overrides) -> dict:
    payload = {
        "version": 1,
        "enabled": True,
        "oversized_near_door": {
            "enabled": False, "package_ids": [], "tags": ["OVERSIZED", "OVERLENGTH"],
            "length_threshold_mm": None, "preferred_zone": "DOOR_ZONE", "priority": "SOFT",
        },
        "bulky_first_inside": {
            "enabled": False, "package_ids": [], "tags": ["BULKY"],
            "volume_threshold_m3": None, "loading_order": "FIRST",
            "preferred_zone": "INNER_ZONE", "priority": "SOFT",
        },
        "inspection_reserved_near_door": {
            "enabled": False, "reserved_package_ids": [], "required_count": None,
            "loading_order": "LAST", "preferred_zone": "DOOR_ZONE",
            "keep_accessible": True, "avoid_obstruction": True,
            "avoid_top_load": True, "priority": "SOFT",
        },
        "conflict_policy": "FLAG_AND_REQUIRE_MANUAL",
    }
    payload.update(overrides)
    return payload


def _solve(app_env, *, package_list, strategy, preferences=None):
    body = {
        "rows": [],
        "packages": [_wire(item) for item in package_list],
        "container_code": "20GP",
        "allow_stacking": True,
        "strategy": strategy,
    }
    if preferences is not None:
        body["loading_preferences"] = preferences
    return app_env.post("/api/v1/loading/solve", json=body)


def _door_distance(plan: dict, cargo_id: str) -> float:
    piece = next(item for item in plan["cargo_coordinates"]
                 if item["cargo_id"] == cargo_id)
    return plan["container"]["internal_length_mm"] - (piece["x"] + piece["length_mm"])


def test_no_preference_block_means_no_receipt(app_env):
    """An older client must keep the old request and the old response."""
    response = _solve(app_env, package_list=FIVE, strategy=N_LAYER)
    assert response.status_code == 200, response.text
    plan = response.json()["data"]
    assert "loading_preferences" not in plan


def test_n_layer_executes_the_door_preference(app_env):
    preferences = _preferences(oversized_near_door={
        "enabled": True, "package_ids": ["Z-1"], "tags": ["OVERSIZED", "OVERLENGTH"],
        "length_threshold_mm": None, "preferred_zone": "DOOR_ZONE", "priority": "SOFT",
    })
    baseline = _solve(app_env, package_list=FIVE, strategy=N_LAYER).json()["data"]
    response = _solve(app_env, package_list=FIVE, strategy=N_LAYER,
                      preferences=preferences)
    assert response.status_code == 200, response.text
    plan = response.json()["data"]

    receipt = plan["loading_preferences"]
    assert receipt["solver_executed"] is True
    assert receipt["strategy_code"] == "N_LAYER_CONSTRAINT_AWARE"
    assert receipt["execution_scope"]["dynamic_loading_simulation_executed"] is False
    entry = receipt["rules"]["oversized_near_door"]["preferences"][0]
    assert entry["cargo_id"] == "Z-1"
    assert entry["preferred_zone"] == "DOOR_ZONE"
    # Measured from the coordinates the plan emitted, not from the input order.
    assert entry["door_distance_mm"] == pytest.approx(_door_distance(plan, "Z-1"))
    assert entry["satisfied"] is True
    # The preference moved the piece; it did not change how much got loaded.
    assert plan["summary"]["placed_count"] == baseline["summary"]["placed_count"]
    assert plan["status"] == baseline["status"]


def test_unsupported_strategy_reports_not_executed(app_env):
    """A twin-layer run must say so instead of showing a satisfied preference."""
    preferences = _preferences(oversized_near_door={
        "enabled": True, "package_ids": ["Z-1"], "tags": ["OVERSIZED", "OVERLENGTH"],
        "length_threshold_mm": None, "preferred_zone": "DOOR_ZONE", "priority": "SOFT",
    })
    strategy = {"strategy_code": "TWO_LAYER_WEIGHT_AWARE", "target_layers": 2,
                "max_stack_layers": 2, "allow_rotation": True, "trial_mode": True}
    response = _solve(app_env, package_list=FIVE, strategy=strategy,
                      preferences=preferences)
    assert response.status_code == 200, response.text
    receipt = response.json()["data"]["loading_preferences"]
    assert receipt["solver_executed"] is False
    assert receipt["execution_scope"]["solver_position_preference_executed"] is False
    codes = {item["code"] for item in receipt["findings"]}
    assert "PREFERENCE_NOT_EXECUTED_BY_STRATEGY" in codes
    assert receipt["recommended_loading_sequence"] is None


def test_a_line_id_on_a_multi_package_line_is_unresolved(app_env):
    """Why the panel offers expanded ids: a 3-package line id resolves to nothing."""
    line = _package("L-9", count=3.0)
    preferences = _preferences(bulky_first_inside={
        "enabled": True, "package_ids": ["L-9"], "tags": ["BULKY"],
        "volume_threshold_m3": None, "loading_order": "FIRST",
        "preferred_zone": "INNER_ZONE", "priority": "SOFT",
    })
    response = _solve(app_env, package_list=[line, _package("M-1")],
                      strategy=N_LAYER, preferences=preferences)
    assert response.status_code == 200, response.text
    receipt = response.json()["data"]["loading_preferences"]
    assert receipt["rules"]["bulky_first_inside"]["matched_package_count"] == 0
    codes = {item["code"] for item in receipt["findings"]}
    assert "PREFERENCE_PACKAGE_ID_UNRESOLVED" in codes
    # And it is still not a success: the run says nothing was matched.
    assert receipt["execution_scope"]["solver_position_preference_executed"] is False


def test_inspection_with_only_a_count_requires_a_selection(app_env):
    preferences = _preferences(inspection_reserved_near_door={
        "enabled": True, "reserved_package_ids": [], "required_count": 2,
        "loading_order": "LAST", "preferred_zone": "DOOR_ZONE",
        "keep_accessible": True, "avoid_obstruction": True,
        "avoid_top_load": True, "priority": "SOFT",
    })
    response = _solve(app_env, package_list=FIVE, strategy=N_LAYER,
                      preferences=preferences)
    assert response.status_code == 200, response.text
    receipt = response.json()["data"]["loading_preferences"]
    codes = {item["code"] for item in receipt["findings"]}
    assert "INSPECTION_SELECTION_REQUIRED" in codes
    assert receipt["rules"]["inspection_reserved_near_door"]["matched_package_count"] == 0


def test_profile_plan_endpoint_carries_preferences_inside_strategy(app_env):
    """The body the page sends for "生成多柜方案": strategy carries the block."""
    profile = app_env.post("/api/v1/loading/customer-profiles", json={
        "name": "偏好联调客户", "rules": [],
        "defaults": {"container_count": 1, "container_types": ["20GP"]},
    })
    assert profile.status_code == 201, profile.text
    profile_id = profile.json()["data"]["profile_id"]

    preferences = _preferences(oversized_near_door={
        "enabled": True, "package_ids": ["Z-1"], "tags": ["OVERSIZED", "OVERLENGTH"],
        "length_threshold_mm": None, "preferred_zone": "DOOR_ZONE", "priority": "SOFT",
    })
    response = app_env.post(
        f"/api/v1/loading/customer-profiles/{profile_id}/plan",
        json={
            "packages": [_wire(item) for item in FIVE],
            "container_codes": ["20GP"],
            "strategy": {**N_LAYER, "loading_preferences": preferences},
            "allow_stacking": True,
        })
    assert response.status_code == 200, response.text
    containers = response.json()["data"]["containers"]
    assert containers, "no container was solved"
    receipt = containers[0]["loading_preferences"]
    assert receipt["solver_executed"] is True
    assert receipt["rules"]["oversized_near_door"]["matched_package_count"] == 1
    assert receipt["rules"]["oversized_near_door"]["satisfied_count"] == 1
