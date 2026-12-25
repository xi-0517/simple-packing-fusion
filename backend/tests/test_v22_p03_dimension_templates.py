"""P0.3: custom dimension templates are real rows, not browser preferences.

An operator's "20GP, usable length 5850" has to survive a cleared cache, be
visible from another machine, and be citable by a saved scenario.  That means a
database row and an API, not ``localStorage``.

The other half of the contract is isolation: creating, editing or deleting a
template must never move the built-in preset, and deleting one must never rewrite
a plan that already used it.
"""

from __future__ import annotations


def _create(app_env, **overrides):
    payload = {
        "name": "20GP 可用长度",
        "container_code": "20GP",
        "container_type": "dry",
        "internal_length_mm": 5850,
        "internal_width_mm": 2350,
        "internal_height_mm": 2350,
        "corner_height_mm": 2250,
        "note": "扣除箱头与门口余量后按可用长度装柜",
    }
    payload.update(overrides)
    return app_env.post("/api/v1/loading/container-templates", json=payload)


def _list(app_env):
    response = app_env.get("/api/v1/loading/container-templates")
    assert response.status_code == 200, response.text
    return response.json()["data"]


def test_a_template_is_created_and_reads_back(app_env):
    response = _create(app_env)

    assert response.status_code == 201, response.text
    row = response.json()["data"]
    assert row["name"] == "20GP 可用长度"
    assert row["internal_length_mm"] == 5850
    assert row["corner_height_mm"] == 2250
    # The capacity is reported so the UI can show what the template actually buys.
    assert row["capacity_m3"] < 33.2

    listed = _list(app_env)
    assert [item["template_id"] for item in listed] == [row["template_id"]]


def test_a_template_survives_a_new_request(app_env):
    """It is in the database, so a fresh call sees it without any client state."""
    created = _create(app_env).json()["data"]

    fetched = app_env.get(
        f"/api/v1/loading/container-templates/{created['template_id']}")

    assert fetched.status_code == 200
    assert fetched.json()["data"]["internal_length_mm"] == 5850


def test_a_template_never_moves_the_built_in_preset(app_env):
    _create(app_env)

    containers = app_env.get("/api/v1/loading/containers").json()["data"]
    twenty = next(item for item in containers if item["code"] == "20GP")

    assert twenty["internal_length_mm"] == 5850
    assert twenty["internal_height_mm"] == 2350


def test_two_templates_cannot_share_a_name(app_env):
    assert _create(app_env).status_code == 201

    second = _create(app_env)

    assert second.status_code == 409
    assert second.json()["error"]["code"] == "DUPLICATE_TEMPLATE_NAME"


def test_a_name_only_has_to_be_unique_within_its_own_scope(app_env):
    assert _create(app_env).status_code == 201

    other = _create(app_env, customer_id="customer-a")

    assert other.status_code == 201


def test_an_unknown_box_type_is_refused(app_env):
    response = _create(app_env, container_code="99XX")

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "UNKNOWN_CONTAINER"


def test_a_corner_height_above_the_internal_height_is_refused(app_env):
    response = _create(app_env, internal_height_mm=2000, corner_height_mm=2100)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "INVALID_DIMENSIONS"


def test_a_non_positive_dimension_is_refused(app_env):
    assert _create(app_env, internal_length_mm=0).status_code == 422
    assert _create(app_env, internal_width_mm=-10).status_code == 422


def test_a_template_can_be_edited(app_env):
    created = _create(app_env).json()["data"]

    updated = app_env.patch(
        f"/api/v1/loading/container-templates/{created['template_id']}",
        json={"name": "20GP 可用长度 v2", "internal_length_mm": 5870})

    assert updated.status_code == 200, updated.text
    row = updated.json()["data"]
    assert row["name"] == "20GP 可用长度 v2"
    assert row["internal_length_mm"] == 5870
    # Untouched fields keep their value.
    assert row["internal_width_mm"] == 2350


def test_lowering_the_height_below_an_existing_corner_height_is_refused(app_env):
    created = _create(app_env).json()["data"]

    response = app_env.patch(
        f"/api/v1/loading/container-templates/{created['template_id']}",
        json={"internal_height_mm": 2000})

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "INVALID_DIMENSIONS"


def test_a_template_can_be_deleted(app_env):
    created = _create(app_env).json()["data"]

    deleted = app_env.delete(
        f"/api/v1/loading/container-templates/{created['template_id']}")

    assert deleted.status_code == 200
    assert deleted.json()["data"]["deleted"] is True
    assert _list(app_env) == []


def test_deleting_twice_reports_the_template_is_gone(app_env):
    created = _create(app_env).json()["data"]
    app_env.delete(f"/api/v1/loading/container-templates/{created['template_id']}")

    again = app_env.delete(
        f"/api/v1/loading/container-templates/{created['template_id']}")

    assert again.status_code == 404


def test_a_deleted_template_leaves_saved_plans_alone(app_env):
    """History is the plan's own container block; a template is only an input."""
    created = _create(app_env).json()["data"]
    plan = {
        "status": "FEASIBLE",
        "container": {
            "code": "20GP", "internal_length_mm": 5850, "internal_width_mm": 2350,
            "internal_height_mm": 2350, "door_width_mm": 2340, "door_height_mm": 2280,
            "max_payload_kg": 28200, "corner_height_mm": 2250,
        },
        "solve": {"placements": [], "unplaced": []},
    }
    saved = app_env.post("/api/v1/loading/plans", json={
        "name": "模板溯源验证", "container_code": "20GP", "plan": plan,
        "input_data": {"slots": [{"code": "20GP", "template_id": created["template_id"],
                                  "template_name": created["name"],
                                  "overrides": {"internal_length_mm": 5850}}]},
    })
    assert saved.status_code == 201, saved.text
    plan_id = saved.json()["data"]["plan_id"]

    app_env.delete(f"/api/v1/loading/container-templates/{created['template_id']}")

    fetched = app_env.get(f"/api/v1/loading/plans/{plan_id}").json()["data"]
    assert fetched["plan"]["container"]["internal_length_mm"] == 5850
    # The slot is still traceable to the template that produced it, by name.
    assert fetched["input_data"]["slots"][0]["template_name"] == "20GP 可用长度"
