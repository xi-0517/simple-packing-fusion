"""Phase 4: a condition scoped to C2 must not change how C1 is solved.

The condition library understands ``applies_to``; the multi-container solver did
not.  It took one plan-wide strategy and handed the same copy to every box, so a
condition the operator attached to the second container also ran in the first,
and the plan-level echo made that look intentional.

The fix recompiles the conditions once per slot from the frozen echo.  Three
things are pinned here: the second box really gets the condition, the first box
really does not, and a label naming a box that does not exist is refused rather
than accepted as a condition that applies nowhere.
"""

from __future__ import annotations

import pytest

from app.services.loading import condition_library as lib
from app.services.loading.condition_library import ConditionSetError
from app.services.loading.manifest import CargoPackage
from app.services.loading.multi_container import plan_multi_container


def _package(i: int) -> CargoPackage:
    return CargoPackage(
        cargo_id=f"P{i}", description=f"Carton {i}", package_type="纸箱",
        quantity=1, package_count=1,
        length_mm=1000, width_mm=800, height_mm=700,
        gross_weight_kg=200.0, net_weight_kg=None, can_rotate_90=True,
        stackable=False,
    )


def _strategy(conditions: list[dict]) -> dict:
    return lib.compile_strategy(None, conditions)


def _two_boxes():
    """Two boxes that are both used, without relying on an allocator heuristic."""
    return [_package(i) for i in range(1, 5)], [["P1", "P2"], ["P3", "P4"]]


def test_a_condition_scoped_to_the_second_box_does_not_reach_the_first():
    conditions = [
        {"condition_id": "same_size_stacking",
         "parameters": {"mode": "only", "tolerance_mm": 25},
         "applies_to": ["C2"]},
        {"condition_id": "dense_arrangement"},
    ]
    packages, assignment = _two_boxes()
    result = plan_multi_container(
        packages, ["20GP", "20GP"], _strategy(conditions), None,
        assignment=assignment,
    )
    by_label = {c["container_label"]: c for c in result["containers"]}
    assert by_label["C1"]["conditions_scope"]["applied"] == ["dense_arrangement"]
    assert by_label["C2"]["conditions_scope"]["applied"] == [
        "same_size_stacking", "dense_arrangement"]

    # The per-box echo is what the solver saw, not a copy of the plan-level one.
    assert by_label["C1"]["conditions"] is None or all(
        item["condition_id"] != "same_size_stacking"
        for item in (by_label["C1"]["conditions"] or []))
    assert any(item["condition_id"] == "same_size_stacking"
               for item in by_label["C2"]["conditions"])
    # C1's solver options must not still carry the C2-only stacking rule.
    assert by_label["C1"]["options"].get("same_size_stacking") is None

    scope = result["condition_scope"]
    assert [row["label"] for row in scope] == ["C1", "C2"]
    assert scope[0]["applied"] == ["dense_arrangement"]
    assert scope[1]["run_total"] == 2


def test_a_condition_without_applies_to_runs_in_every_box():
    packages, assignment = _two_boxes()
    result = plan_multi_container(
        packages, ["20GP", "20GP"],
        _strategy([{"condition_id": "dense_arrangement"}]), None,
        assignment=assignment,
    )
    for row in result["condition_scope"]:
        assert row["applied"] == ["dense_arrangement"]


def test_an_unknown_slot_label_is_refused():
    packages, assignment = _two_boxes()
    with pytest.raises(ConditionSetError) as caught:
        plan_multi_container(
            packages, ["20GP", "20GP"],
            _strategy([{"condition_id": "dense_arrangement",
                        "applies_to": ["C9"]}]), None,
            assignment=assignment,
        )
    assert caught.value.errors[0].code == lib.E_UNKNOWN_SCOPE


def test_a_plan_without_conditions_has_no_scope_receipt():
    result = plan_multi_container(
        [_package(1)], ["20GP"], None, None)
    assert result["condition_scope"] is None


def test_the_endpoint_refuses_a_scope_label_that_does_not_exist(app_env):
    """A typo in applies_to is a 422 with the reason, never a 500."""
    profile = app_env.post("/api/v1/loading/customer-profiles", json={
        "name": "柜位范围客户", "rules": [],
        "defaults": {"container_count": 2, "container_types": ["20GP"]},
    })
    assert profile.status_code == 201, profile.text
    profile_id = profile.json()["data"]["profile_id"]

    payload = lambda i: {  # noqa: E731 - small local wire shape
        key: getattr(_package(i), key) for key in _package(i).__dataclass_fields__
    }
    response = app_env.post(f"/api/v1/loading/customer-profiles/{profile_id}/plan", json={
        "packages": [payload(1), payload(2)],
        "container_codes": ["20GP", "20GP"],
        "conditions": [{"condition_id": "dense_arrangement", "applies_to": ["C9"]}],
    })
    assert response.status_code == 422, response.text
    assert response.json()["error"]["details"]
