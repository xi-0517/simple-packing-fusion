"""Customer-adaptive rule engine and multi-container tests."""

from __future__ import annotations

from app.services.loading.customer_rules import matches_conditions, resolve_rules
from app.services.loading.manifest import CargoPackage
from app.services.loading.multi_container import plan_multi_container
from app.services.loading.scenario_validation import validate_sample_scenario


def pkg(i: int, *, case: str = "C-1", remarks: str = "", color: str = "white",
        mass: float = 100, stackable: bool = False) -> CargoPackage:
    return CargoPackage(
        cargo_id=f"C{i}", description=f"Case {i}", package_type="Box",
        quantity=1, package_count=1, length_mm=1200, width_mm=800, height_mm=600,
        gross_weight_kg=mass, net_weight_kg=None, can_rotate_90=True,
        stackable=stackable, stackable_known=True, max_top_load_kg=None,
        max_stack_layers=None, case_id=case, color_group=color, remarks=remarks,
    )


def rule(rule_id: str, conditions: dict, actions: list[dict], priority: int = 10,
         constraint_type: str = "HARD") -> dict:
    return {
        "rule_id": rule_id, "rule_name": rule_id, "priority": priority,
        "target_entity": "CargoCase", "constraint_type": constraint_type,
        "conditions": conditions, "actions": actions,
    }


def test_rule_operators_and_and_or():
    entity = {"case_id": "ZY-3", "remarks": "P（双层）", "package_quantity": 2,
              "fill_color": "rgb:FFFF00"}
    conditions = {"all": [
        {"field": "case_id", "op": "starts_with", "value": "ZY"},
        {"any": [
            {"field": "remarks", "op": "contains", "value": "P（双层）"},
            {"field": "package_quantity", "op": "greater_than", "value": 10},
        ]},
        {"field": "fill_color", "op": "fill_color_equals", "value": "rgb:FFFF00"},
    ]}
    assert matches_conditions(entity, conditions) is True


def test_rule_priority_and_explanation():
    entity = {"case_id": "ZY-1", "remarks": "P（双层）"}
    rules = [
        rule("base", {"field": "case_id", "op": "starts_with", "value": "ZY"},
             [{"action": "force_stack"}], priority=10),
        rule("high", {"field": "remarks", "op": "contains", "value": "P（双层）"},
             [{"action": "set_max_layers", "value": 2}], priority=20),
    ]
    result = resolve_rules(entity, rules)
    assert [r["rule_id"] for r in result.matched_rules] == ["high", "base"]
    assert result.constraints["max_layers"] == 2


def test_rule_conflict_is_never_silently_resolved():
    entity = {"case_id": "ZY-1"}
    rules = [
        rule("force", {"field": "case_id", "op": "starts_with", "value": "ZY"},
             [{"action": "force_stack"}], priority=100),
        rule("forbid", {"field": "case_id", "op": "starts_with", "value": "ZY"},
             [{"action": "prohibit_stack"}], priority=200),
    ]
    result = resolve_rules(entity, rules)
    assert any(c["code"] == "RULE_CONFLICT" for c in result.conflicts)


def test_sample_validator_enforces_zy_zz_and_three_layers():
    profile = {"defaults": {"stack_compatibility": {
        "ZY": {"allowed_with": ["ZY", "ZZ"], "exact_layers": 2},
        "ZZ": {"allowed_with": ["ZY", "ZZ"], "exact_layers": 2},
        "XY": {"allowed_with": ["XY"], "min_layers": 2, "max_layers": 3},
    }}}
    cases = [
        {"cargo_id": "ZY-1", "case_id": "ZY-1", "gross_weight_kg": 500, "height_mm": 800},
        {"cargo_id": "ZZ-1", "case_id": "ZZ-1", "gross_weight_kg": 400, "height_mm": 800},
    ]
    plan = {"solve": {"placements": [
        {"cargo_id": "ZY-1", "stack_id": "S1", "tier": 0, "height_mm": 800,
         "gross_weight_kg": 500, "support_below": True},
        {"cargo_id": "ZZ-1", "stack_id": "S1", "tier": 1, "height_mm": 800,
         "gross_weight_kg": 400, "support_below": True},
    ]}}
    assert validate_sample_scenario(plan, cases, profile)["status"] == "VALID"

    # ZY+ZY is now allowed; a single ZY is not.
    zy2 = {"solve": {"placements": [
        {"cargo_id": "ZY-1", "stack_id": "S1", "tier": 0, "height_mm": 800,
         "gross_weight_kg": 500, "support_below": True},
        {"cargo_id": "ZY-2", "stack_id": "S1", "tier": 1, "height_mm": 800,
         "gross_weight_kg": 400, "support_below": True},
    ]}}
    assert validate_sample_scenario(zy2, cases + [
        {"cargo_id": "ZY-2", "case_id": "ZY-2", "gross_weight_kg": 400, "height_mm": 800}], profile)["status"] == "VALID"
    single = {"solve": {"placements": [
        {"cargo_id": "ZY-1", "stack_id": "S1", "tier": 0, "height_mm": 800,
         "gross_weight_kg": 500, "support_below": True}]}}
    result = validate_sample_scenario(single, cases, profile)
    assert any(e["code"] == "ZY_ZZ_MUST_BE_EXACT_TWO" for e in result["errors"])

    xy_cases = [{"cargo_id": f"XY-{i}", "case_id": f"XY-{i}", "gross_weight_kg": 100, "height_mm": 600}
                for i in range(1, 4)]
    xy_plan = {"solve": {"placements": [
        {"cargo_id": f"XY-{i}", "stack_id": "S1", "tier": i - 1, "height_mm": 600,
         "gross_weight_kg": 100, "support_below": True} for i in range(1, 4)
    ]}}
    assert validate_sample_scenario(xy_plan, xy_cases, profile)["status"] == "VALID"
    four = {"solve": {"placements": xy_plan["solve"]["placements"] + [
        {"cargo_id": "XY-4", "stack_id": "S1", "tier": 3, "height_mm": 600,
         "gross_weight_kg": 100, "support_below": True}]}}
    result = validate_sample_scenario(four, xy_cases + [{"cargo_id": "XY-4", "case_id": "XY-4",
                                                          "gross_weight_kg": 100, "height_mm": 600}], profile)
    assert any(e["code"] in ("XY_MAX_THREE_LAYERS", "MAX_LAYERS_EXCEEDED") for e in result["errors"])


def test_ls_allows_three_layers():
    profile = {"defaults": {"stack_compatibility": {
        "LS": {"allowed_with": ["LS"], "min_layers": 2, "max_layers": 4,
               "four_layer_only_height_mm": 500},
    }, "dlls_ls_four_layer_height_mm": 500}}
    cases = [{"cargo_id": f"LS-{i}", "case_id": f"LS-{i}", "gross_weight_kg": 100,
              "height_mm": 700} for i in range(1, 4)]
    plan = {"solve": {"placements": [
        {"cargo_id": f"LS-{i}", "stack_id": "S1", "tier": i - 1, "height_mm": 700,
         "gross_weight_kg": 100, "support_below": True} for i in range(1, 4)
    ]}}
    assert validate_sample_scenario(plan, cases, profile)["status"] == "VALID"
    four = {"solve": {"placements": plan["solve"]["placements"] + [
        {"cargo_id": "LS-4", "stack_id": "S1", "tier": 3, "height_mm": 700,
         "gross_weight_kg": 100, "support_below": True}]}}
    result = validate_sample_scenario(four, cases + [{"cargo_id": "LS-4", "case_id": "LS-4",
                                                       "gross_weight_kg": 100, "height_mm": 700}], profile)
    assert any(e["code"] == "FOUR_LAYER_HEIGHT_NOT_500" for e in result["errors"])


def test_virtual_customer_a_b_c_use_same_engine():
    packages = [pkg(i, case=f"A-{i}") for i in range(4)]
    profile_a = {"name": "Customer A", "rules": [
        rule("A2", {"field": "case_id", "op": "starts_with", "value": "A"},
             [{"action": "prohibit_stack"}])],
        "defaults": {"container_count": 2, "container_types": ["20GP"],
                     "strategy": {"strategy_code": "TWO_LAYER_WEIGHT_AWARE"}},
        "objectives": []}
    result_a = plan_multi_container(packages, None, None, profile_a)
    assert result_a["placed_count"] == 4
    assert result_a["container_count"] <= 2

    profile_b = {"name": "Customer B", "rules": [
        rule("B4", {"field": "case_id", "op": "starts_with", "value": "A"},
             [{"action": "allow_stack"}, {"action": "set_max_layers", "value": 4}])],
        "defaults": {"container_count": 4, "container_types": ["20GP"],
                     "preferred_height_mm": 2000, "enable_color_grouping": True,
                     "strategy": {"strategy_code": "TWO_LAYER_WEIGHT_AWARE"}},
        "objectives": ["same_color_preference", "same_color_same_container"]}
    result_b = plan_multi_container(packages, None, None, profile_b)
    assert result_b["placed_count"] == 4
    assert result_b["container_count"] <= 4

    profile_c = {"name": "Customer C", "rules": [
        rule("Cno", {"field": "case_id", "op": "starts_with", "value": "A"},
             [{"action": "prohibit_stack"}])],
        "defaults": {"container_count": 1, "container_types": ["40HC"],
                     "strategy": {"strategy_code": "ONE_SIDE_COMPACT"}},
        "objectives": []}
    result_c = plan_multi_container(packages, None, None, profile_c)
    assert result_c["placed_count"] == 4
    assert result_c["container_count"] == 1


def test_multi_container_rule_conflict_blocks_plan():
    profile = {"name": "Conflict", "rules": [
        rule("force", {"field": "case_id", "op": "starts_with", "value": "C"},
             [{"action": "force_stack"}], priority=10),
        rule("forbid", {"field": "case_id", "op": "starts_with", "value": "C"},
             [{"action": "prohibit_stack"}], priority=20),
    ], "defaults": {"container_count": 1, "container_types": ["40HC"]}}
    result = plan_multi_container([pkg(1)], None, None, profile)
    assert result["ok"] is False
    assert any(c["code"] == "RULE_CONFLICT" for c in result["conflicts"])


def test_profile_versions_and_disable(app_env):
    payload = {
        "name": "虚拟客户 A", "aliases": ["VA"],
        "rules": [rule("R", {"field": "case_id", "op": "starts_with", "value": "A"},
                       [{"action": "prohibit_stack"}])],
        "defaults": {"container_count": 1, "container_types": ["40HC"]},
        "objectives": ["minimize_container_count"],
    }
    created = app_env.post("/api/v1/loading/customer-profiles", json=payload)
    assert created.status_code == 201, created.text
    first = created.json()["data"]
    updated = app_env.put(f"/api/v1/loading/customer-profiles/{first['profile_id']}",
                          json={"defaults": {**first["defaults"], "container_count": 2}})
    assert updated.status_code == 200, updated.text
    second = updated.json()["data"]
    assert second["version"] == first["version"] + 1
    versions = app_env.get("/api/v1/loading/customer-profiles").json()["data"]
    assert any(v["profile_id"] == second["profile_id"] for v in versions)
    archived = app_env.delete(f"/api/v1/loading/customer-profiles/{second['profile_id']}")
    assert archived.status_code == 200
    active = app_env.get("/api/v1/loading/customer-profiles").json()["data"]
    assert not any(v["profile_id"] == second["profile_id"] for v in active)


def test_sample_seed_is_data_only(app_env):
    seeded = app_env.post("/api/v1/loading/customer-profiles/seed-sample")
    assert seeded.status_code == 201, seeded.text
    profile = seeded.json()["data"]
    assert profile["name"] == "示例贸易"
    assert profile["defaults"]["hard_height_limit_mm"] == 2150
    assert len(profile["rules"]) >= 5
    assert any(r["action"] == "force_stack" for r in profile["rules"][0]["actions"])


def test_profile_explain_import_export_and_plan(app_env):
    created = app_env.post("/api/v1/loading/customer-profiles", json={
        "name": "虚拟客户 X", "rules": [
            rule("X", {"field": "case_id", "op": "starts_with", "value": "X"},
                 [{"action": "force_stack"}, {"action": "set_max_layers", "value": 2}])],
        "defaults": {"container_count": 1, "container_types": ["40HC"],
                     "strategy": {"strategy_code": "TWO_LAYER_WEIGHT_AWARE"}},
        "objectives": ["maximize_loaded_packages"],
    })
    assert created.status_code == 201, created.text
    profile = created.json()["data"]
    package = pkg(1, case="X-1").to_dict()
    explained = app_env.post(
        f"/api/v1/loading/customer-profiles/{profile['profile_id']}/explain",
        json={"packages": [package]})
    assert explained.status_code == 200, explained.text
    assert explained.json()["data"]["explanations"][0]["matched_rules"][0]["rule_id"] == "X"

    exported = app_env.get(f"/api/v1/loading/customer-profiles/{profile['profile_id']}/export")
    assert exported.status_code == 200
    imported = app_env.post("/api/v1/loading/customer-profiles/import",
                            json=exported.json()["data"])
    assert imported.status_code == 201, imported.text
    assert imported.json()["data"]["rules"][0]["rule_id"] == "X"

    planned = app_env.post(
        f"/api/v1/loading/customer-profiles/{profile['profile_id']}/plan",
        json={"packages": [package]})
    assert planned.status_code == 200, planned.text
    data = planned.json()["data"]
    assert data["placed_count"] == 1
    assert data["profile_version"] == profile["version"]
    assert data["profile_snapshot"]["rules"][0]["rule_id"] == "X"

    container_plan = data["containers"][0]
    saved = app_env.post("/api/v1/loading/plans", json={
        "name": "客户规则快照测试", "container_code": container_plan["container"]["code"],
        "plan": container_plan, "customer_profile_id": profile["profile_id"],
        "customer_profile_version": profile["version"],
        "customer_profile_snapshot": data["profile_snapshot"],
    })
    assert saved.status_code == 201, saved.text
    plan_id = saved.json()["data"]["plan_id"]
    fetched = app_env.get(f"/api/v1/loading/plans/{plan_id}")
    assert fetched.status_code == 200, fetched.text
    assert fetched.json()["data"]["customer_profile_snapshot"]["rules"][0]["rule_id"] == "X"
