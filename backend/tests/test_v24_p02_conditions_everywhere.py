"""Phase 2 wiring: one condition list, every entry point, and an honest echo.

The panel is a client of the condition library, not a second implementation of
it.  These tests pin the three things that make that true: the compile step is
shared, a condition no chosen solver can execute is refused before a run starts,
and both the single-container and the multi-container answers say which
conditions they actually used.
"""

from __future__ import annotations

import pytest

from app.services.loading import condition_library as lib
from app.services.loading.manifest import CargoPackage
from app.services.loading.multi_container import plan_multi_container


def _package(i: int, *, mass: float = 200.0, stackable: bool = True) -> CargoPackage:
    return CargoPackage(
        cargo_id=f"P{i}", description=f"Carton {i}", package_type="纸箱",
        quantity=1, package_count=1,
        length_mm=1200, width_mm=800, height_mm=700,
        gross_weight_kg=mass, net_weight_kg=None, can_rotate_90=True,
        stackable=stackable, stackable_known=True, max_stack_layers=2,
    )


def _payload(i: int, *, mass: float = 200.0) -> dict:
    """The same package as the wire form the endpoint accepts."""
    package = _package(i, mass=mass)
    return {key: getattr(package, key) for key in package.__dataclass_fields__}


def test_no_conditions_leaves_the_caller_s_strategy_alone():
    assert lib.compile_strategy(None, None) is None
    assert lib.compile_strategy(None, []) is None
    assert lib.compile_strategy({"strategy_code": "X"}, []) == {"strategy_code": "X"}


def test_the_only_solver_that_executes_them_is_chosen_and_flagged():
    strategy = lib.compile_strategy(None, [{"condition_id": "dense_arrangement"}])
    assert strategy["strategy_code"] == lib.N_LAYER_STRATEGY
    # The plan must not read as if an operator picked it.
    assert strategy["strategy_code_source"] == "CONDITION_DEFAULT"


def test_a_named_strategy_that_cannot_execute_a_condition_is_refused_up_front():
    """Refused here, not halfway through a multi-container run.

    ``build_plan`` raises the same objection, but by then the multi-container
    endpoint is already looping over slots and the operator gets a 500 instead of
    a sentence telling them which strategy to pick.
    """
    with pytest.raises(lib.ConditionSetError) as caught:
        lib.compile_strategy({"strategy_code": "TWO_LAYER_WEIGHT_AWARE"},
                             [{"condition_id": "same_size_stacking",
                               "parameters": {"mode": "only"}}])
    error = caught.value.errors[0]
    assert error.code == "CONDITION_STRATEGY_MISMATCH"
    assert "同尺寸叠放" in error.message
    assert lib.N_LAYER_STRATEGY in error.message


def test_every_container_in_a_multi_run_receives_the_condition():
    strategy = lib.compile_strategy(None, [
        {"condition_id": "same_size_stacking", "parameters": {"mode": "prefer"}},
        {"condition_id": "dense_arrangement"},
    ])
    # 60 cartons of 1200x800 do not fit one 40HC floor, so the run genuinely
    # uses both slots -- a one-container run would pass this test trivially.
    result = plan_multi_container(
        [_package(i) for i in range(1, 61)], ["40HC", "40HC"], strategy,
        {"defaults": {"container_count": 2, "container_types": ["40HC"]}},
    )
    assert result["ok"] is True, result.get("conflicts")
    used = [container for container in result["containers"]]
    assert len(used) == 2
    for container in used:
        ids = [item["condition_id"] for item in container["conditions"]]
        assert ids == ["same_size_stacking", "dense_arrangement"]
        # Not just echoed: the density block is what the ranking actually did.
        assert container["density"]["enabled"] is True
        assert container["same_size"]["mode"] == "preferred"


def test_the_multi_endpoint_says_which_conditions_it_used(app_env):
    profile = app_env.post("/api/v1/loading/customer-profiles", json={
        "name": "条件回执客户",
        "rules": [],
        "defaults": {"container_count": 2, "container_types": ["40HC"]},
    })
    assert profile.status_code == 201, profile.text
    profile_id = profile.json()["data"]["profile_id"]

    response = app_env.post(f"/api/v1/loading/customer-profiles/{profile_id}/plan", json={
        "packages": [_payload(i) for i in range(1, 5)],
        "container_codes": ["40HC", "40HC"],
        "conditions": [{"condition_id": "dense_arrangement"}],
    })
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert [item["condition_id"] for item in data["conditions"]] == ["dense_arrangement"]
    assert data["strategy_code_source"] == "CONDITION_DEFAULT"
    for container in data["containers"]:
        assert container["density"]["enabled"] is True


def test_a_run_that_sent_no_conditions_does_not_claim_an_empty_list(app_env):
    """Absent means "not asked", which is not the same as "asked for nothing".

    An older client that never sends the field must not start seeing
    ``conditions: []`` and read it as a deliberate choice.
    """
    profile = app_env.post("/api/v1/loading/customer-profiles", json={
        "name": "无条件下客户",
        "rules": [],
        "defaults": {"container_count": 1, "container_types": ["40HC"]},
    })
    assert profile.status_code == 201, profile.text
    profile_id = profile.json()["data"]["profile_id"]

    response = app_env.post(f"/api/v1/loading/customer-profiles/{profile_id}/plan", json={
        "packages": [_payload(1)],
        "container_codes": ["40HC"],
    })
    assert response.status_code == 200, response.text
    assert "conditions" not in response.json()["data"]


def test_a_bad_condition_stops_the_run_before_it_solves(app_env):
    profile = app_env.post("/api/v1/loading/customer-profiles", json={
        "name": "坏条件下客户",
        "rules": [],
        "defaults": {"container_count": 1, "container_types": ["40HC"]},
    })
    assert profile.status_code == 201, profile.text
    profile_id = profile.json()["data"]["profile_id"]

    response = app_env.post(f"/api/v1/loading/customer-profiles/{profile_id}/plan", json={
        "packages": [_payload(1)],
        "container_codes": ["40HC"],
        "conditions": [{"condition_id": "same_size_stacking",
                        "parameters": {"tolerance_mm": -5}}],
    })
    assert response.status_code == 422
    body = response.json()
    detail = body["error"]
    assert detail["code"] == "INVALID_CONDITIONS"
    # Per-entry errors travel twice: `errors` for the backend contract,
    # `details` for the shared client that lifts it into `ApiError.details`.
    assert detail["details"]
    assert detail["details"][0]["condition_id"] == "same_size_stacking"
