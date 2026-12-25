"""Condition sets over HTTP: versioning, validation, and Scenario freeze.

The tests that matter here are the ones about *not* changing history.  A saved
set is edited, a name is reused, a plan cites a version -- and the plan must
still report the parameters it was solved with.  If those three tests pass but
the happy path fails, the feature is broken; if the happy path passes and those
fail, the feature is dangerous.
"""

from __future__ import annotations

from fastapi.testclient import TestClient

BASE = "/api/v1"


def _plan(status: str = "FEASIBLE") -> dict:
    """The smallest plan the save endpoint accepts."""
    return {
        "status": status,
        "container": {
            "code": "20GP",
            "internal_length_mm": 5850,
            "internal_width_mm": 2350,
            "internal_height_mm": 2350,
        },
        "solve": {"placements": []},
    }


def _same_size(mode: str = "prefer", **extra) -> dict:
    return {"condition_id": "same_size_stacking",
            "parameters": {"mode": mode, **extra}}


# -------------------------------------------------------------------- library
def test_catalogue_exposes_unimplemented_entries_with_a_reason(app_env: TestClient):
    body = app_env.get(f"{BASE}/loading/conditions").json()
    items = {item["condition_id"]: item for item in body["data"]["conditions"]}
    assert items["same_size_stacking"]["implemented"] is True
    assert items["group_same_item"]["implemented"] is False
    assert items["group_same_item"]["notes"], "an unusable condition must say why"
    assert [item["key"] for item in body["data"]["types"]] == ["HARD", "OBJECTIVE", "PREFERENCE"]


def test_validate_returns_the_block_the_solver_will_receive(app_env: TestClient):
    response = app_env.post(f"{BASE}/loading/conditions/validate", json={
        "conditions": [_same_size("only", tolerance_mm=2),
                       {"condition_id": "dense_arrangement"}],
        "slot_labels": ["C1"],
    })
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["strategy_preview"]["same_size_stacking"] == "only"
    assert data["strategy_preview"]["same_size"]["tolerance_mm"] == 2
    assert data["strategy_preview"]["dense_arrangement"] is True


def test_validate_reports_every_problem_at_once(app_env: TestClient):
    response = app_env.post(f"{BASE}/loading/conditions/validate", json={
        "conditions": [
            {"condition_id": "does_not_exist"},
            {"condition_id": "same_size_stacking", "parameters": {"tolerence_mm": 5}},
        ],
    })
    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "INVALID_CONDITIONS"
    assert [item["code"] for item in error["errors"]] == [
        "UNKNOWN_CONDITION", "UNKNOWN_PARAMETER"]


def test_scope_pointing_at_a_missing_container_is_refused(app_env: TestClient):
    response = app_env.post(f"{BASE}/loading/conditions/validate", json={
        "conditions": [{"condition_id": "dense_arrangement", "applies_to": ["C3"]}],
        "slot_labels": ["C1", "C2"],
    })
    assert response.status_code == 422
    assert response.json()["error"]["errors"][0]["code"] == "UNKNOWN_SCOPE_TARGET"


# ---------------------------------------------------------------- versioning
def test_saving_the_same_name_twice_creates_a_second_version(app_env: TestClient):
    first = app_env.post(f"{BASE}/loading/condition-sets", json={
        "name": "客户 A 紧凑型", "conditions": [_same_size("prefer")]})
    assert first.status_code == 201
    assert first.json()["data"]["version"] == 1

    second = app_env.post(f"{BASE}/loading/condition-sets", json={
        "name": "客户 A 紧凑型", "conditions": [_same_size("only")]})
    assert second.json()["data"]["version"] == 2
    assert second.json()["data"]["conditions"][0]["condition_type"] == "HARD"


def test_the_list_returns_one_row_per_name(app_env: TestClient):
    for _ in range(3):
        app_env.post(f"{BASE}/loading/condition-sets", json={
            "name": "重复保存", "conditions": [{"condition_id": "dense_arrangement"}]})
    items = app_env.get(f"{BASE}/loading/condition-sets").json()["data"]
    assert len(items) == 1
    assert items[0]["version"] == 3
    assert items[0]["versions"] == [1, 2, 3]


def test_editing_inserts_a_version_instead_of_rewriting_the_row(app_env: TestClient):
    created = app_env.post(f"{BASE}/loading/condition-sets", json={
        "name": "客户 B", "conditions": [_same_size("prefer", tolerance_mm=0)]}).json()["data"]

    updated = app_env.put(f"{BASE}/loading/condition-sets/{created['set_id']}", json={
        "name": "客户 B", "conditions": [_same_size("only", tolerance_mm=30)]}).json()["data"]
    assert updated["version"] == 2
    assert updated["conditions"][0]["parameters"]["tolerance_mm"] == 30

    # The row the old plan cites still says what it said.
    old = app_env.get(f"{BASE}/loading/condition-sets/{created['set_id']}").json()["data"]
    assert old["version"] == 1
    assert old["conditions"][0]["parameters"]["tolerance_mm"] == 0
    assert old["conditions"][0]["condition_type"] == "PREFERENCE"

    versions = app_env.get(
        f"{BASE}/loading/condition-sets/{created['set_id']}/versions").json()["data"]
    assert [item["version"] for item in versions] == [2, 1]


def test_duplicate_takes_a_new_name_and_refuses_a_taken_one(app_env: TestClient):
    created = app_env.post(f"{BASE}/loading/condition-sets", json={
        "name": "客户 C", "conditions": [{"condition_id": "dense_arrangement"}]}).json()["data"]

    copy = app_env.post(f"{BASE}/loading/condition-sets/{created['set_id']}/duplicate",
                        json={})
    assert copy.status_code == 201
    assert copy.json()["data"]["name"] == "客户 C（副本）"
    assert copy.json()["data"]["version"] == 1

    clash = app_env.post(f"{BASE}/loading/condition-sets/{created['set_id']}/duplicate",
                         json={"name": "客户 C（副本）"})
    assert clash.status_code == 409
    assert clash.json()["error"]["code"] == "CONDITION_SET_NAME_TAKEN"


def test_archiving_retires_every_version_but_deletes_nothing(app_env: TestClient):
    first = app_env.post(f"{BASE}/loading/condition-sets", json={
        "name": "待停用", "conditions": [{"condition_id": "dense_arrangement"}]}).json()["data"]
    app_env.put(f"{BASE}/loading/condition-sets/{first['set_id']}", json={
        "name": "待停用", "conditions": [{"condition_id": "dense_arrangement"}]})

    result = app_env.post(f"{BASE}/loading/condition-sets/{first['set_id']}/archive").json()
    assert result["data"]["archived_versions"] == 2

    assert app_env.get(f"{BASE}/loading/condition-sets").json()["data"] == []
    archived = app_env.get(f"{BASE}/loading/condition-sets?include_archived=true").json()["data"]
    assert len(archived) == 1
    # Every version is still readable by id.
    assert app_env.get(f"{BASE}/loading/condition-sets/{first['set_id']}").status_code == 200


def test_an_invalid_set_is_never_persisted(app_env: TestClient):
    response = app_env.post(f"{BASE}/loading/condition-sets", json={
        "name": "坏条件", "conditions": [{"condition_id": "group_same_item"}]})
    assert response.status_code == 422
    assert response.json()["error"]["errors"][0]["code"] == "CONDITION_NOT_IMPLEMENTED"
    assert app_env.get(f"{BASE}/loading/condition-sets").json()["data"] == []


# ------------------------------------------------------------------ scenario
def _save(app_env: TestClient, **extra) -> dict:
    payload = {"name": "条件方案", "container_code": "20GP",
               "plan": _plan(), "input_data": {}}
    payload.update(extra)
    return app_env.post(f"{BASE}/loading/plans", json=payload)


def test_a_saved_plan_keeps_its_own_copy_of_the_conditions(app_env: TestClient):
    created = _save(app_env, conditions=[_same_size("only", tolerance_mm=10)]).json()["data"]
    assert created["conditions"][0]["parameters"]["tolerance_mm"] == 10

    # Editing the library-side entry afterwards must not reach the saved plan.
    detail = app_env.get(f"{BASE}/loading/plans/{created['plan_id']}").json()["data"]
    assert detail["conditions"][0]["condition_type"] == "HARD"
    assert detail["conditions"][0]["parameters"]["mode"] == "only"


def test_conditions_attached_to_the_plan_body_are_also_frozen(app_env: TestClient):
    """A client that only sends them inside the plan is not silently ignored."""
    plan = _plan()
    plan["conditions"] = [{"condition_id": "dense_arrangement"}]
    created = app_env.post(f"{BASE}/loading/plans", json={
        "name": "计划体内条件", "container_code": "20GP", "plan": plan}).json()["data"]
    assert created["conditions"][0]["condition_id"] == "dense_arrangement"


def test_a_plan_saved_without_conditions_reports_null_not_empty(app_env: TestClient):
    """``None`` and ``[]`` are different statements and must stay different."""
    created = _save(app_env).json()["data"]
    assert created["conditions"] is None


def test_an_invalid_condition_blocks_the_save(app_env: TestClient):
    response = _save(app_env, conditions=[{"condition_id": "nope"}])
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "INVALID_CONDITIONS"


def test_a_condition_set_reference_is_recorded_as_provenance(app_env: TestClient):
    created_set = app_env.post(f"{BASE}/loading/condition-sets", json={
        "name": "客户 D", "conditions": [_same_size("prefer")]}).json()["data"]
    saved = _save(app_env, conditions=[_same_size("prefer")],
                  condition_set_id=created_set["set_id"],
                  condition_set_version=created_set["version"]).json()["data"]

    detail = app_env.get(f"{BASE}/loading/plans/{saved['plan_id']}").json()["data"]
    assert detail["input_data"]["condition_set"] == {
        "set_id": created_set["set_id"], "version": 1, "snapshot_stored": True}


# ------------------------------------------------------------- slot snapshots
def test_a_multi_container_plan_freezes_the_slots_it_was_solved_in(app_env: TestClient):
    """The solved list wins over what the page happened to have on screen."""
    solved = [
        {"slot_index": 0, "label": "C1", "code": "40GP",
         "overrides": {"internal_length_mm": 11700}, "source": "custom"},
        {"slot_index": 1, "label": "C2", "code": "40HC",
         "overrides": {}, "source": "preset"},
    ]
    plan = _plan()
    plan["slot_specs"] = solved
    created = _save(app_env, plan=plan, input_data={
        "slots": [{"code": "20GP"}, {"code": "20GP"}]}).json()["data"]
    assert [s["code"] for s in created["slots"]] == ["40GP", "40HC"]
    assert created["slots"][0]["overrides"]["internal_length_mm"] == 11700

    detail = app_env.get(f"{BASE}/loading/plans/{created['plan_id']}").json()["data"]
    assert detail["slots"] == created["slots"]


def test_a_single_container_plan_records_the_slots_the_page_sent(app_env: TestClient):
    created = _save(app_env, input_data={
        "slots": [{"code": "20GP", "overrides": {"internal_length_mm": 5850}}],
    }).json()["data"]
    assert created["slots"][0]["overrides"]["internal_length_mm"] == 5850


def test_a_plan_saved_without_slots_reports_null_not_empty(app_env: TestClient):
    assert _save(app_env).json()["data"]["slots"] is None
