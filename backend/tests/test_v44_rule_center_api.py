"""V4.4 rule centre HTTP API tests (isolated DB via app_env)."""
from __future__ import annotations


def _ruleset():
    return {
        "name": "客户A规则",
        "description": "API 测试",
        "customer_name": "客户A",
        "container_codes": ["20GP"],
        "rules": [
            {
                "rule_id": "R1", "name": "限高2100", "severity": "HARD",
                "priority": 10, "enabled": True,
                "condition": {"logic": "AND", "children": [
                    {"field": "package_type", "op": "equals", "value": "carton"},
                ]},
                "actions": [{"action": "set_hard_height_limit_mm", "value": 2100}],
            },
            {
                "rule_id": "R2", "name": "人工确认", "severity": "HARD",
                "priority": 5, "enabled": True,
                "condition": {"field": "package_type", "op": "equals", "value": "glass"},
                "actions": [{"action": "require_manual_confirmation"}],
            },
        ],
    }


def test_capabilities_endpoint_exposes_unified_matrix(app_env):
    r = app_env.get("/api/v1/rule-center/capabilities")
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["policy"]["unknown_fails_closed"] is True
    assert "set_hard_height_limit_mm" in data["actions"]
    assert data["actions"]["set_hard_height_limit_mm"]["solver_3d_support"] == "supported"
    assert data["frontend"]["condition_groups"] == ["AND", "OR"]


def test_compile_preview_does_not_persist(app_env):
    r = app_env.post("/api/v1/rule-center/compile-preview", json=_ruleset())
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["is_authoritative_plan"] is False
    statuses = {s["rule_id"]: s for s in data["compile"]["rule_statuses"]}
    assert statuses["R1"]["status"] == "ACTIVE"
    assert statuses["R2"]["status"] in ("REVIEW", "UNSUPPORTED")
    listing = app_env.get("/api/v1/rule-center/rule-sets").json()["data"]["rule_sets"]
    assert listing == []


def test_create_list_get_detail_and_versions_append_only(app_env):
    r = app_env.post("/api/v1/rule-center/rule-sets", json={**_ruleset(), "operator": "tester"})
    assert r.status_code == 200, r.text
    created = r.json()["data"]
    rid = created["id"]
    assert created["current_version"] == 1
    assert created["created_by"] == "tester"
    assert created["compile"]["active_rule_ids"] == ["R1"]

    listing = app_env.get("/api/v1/rule-center/rule-sets").json()["data"]["rule_sets"]
    assert any(x["id"] == rid for x in listing)

    v1 = created["versions"][0]
    payload = _ruleset()
    payload["rules"] = payload["rules"][:1]
    payload["note"] = "移除人工确认规则"
    r2 = app_env.post(f"/api/v1/rule-center/rule-sets/{rid}/versions", json=payload)
    assert r2.status_code == 200, r2.text
    updated = r2.json()["data"]
    assert updated["current_version"] == 2
    versions = app_env.get(f"/api/v1/rule-center/rule-sets/{rid}/versions").json()["data"]["versions"]
    assert [v["version"] for v in versions] == [2, 1]
    old = [v for v in versions if v["version"] == 1][0]
    assert old["content_hash"] == v1["content_hash"]
    assert old["note"] == "初始版本"
    assert [v for v in versions if v["version"] == 2][0]["note"] == "移除人工确认规则"

    # Enable/disable flips only the set flag.
    r3 = app_env.post(f"/api/v1/rule-center/rule-sets/{rid}/enabled", json={"enabled": False})
    assert r3.status_code == 200
    assert r3.json()["data"]["enabled"] is False
    detail = app_env.get(f"/api/v1/rule-center/rule-sets/{rid}").json()["data"]
    assert len(detail["versions"]) == 2


def test_validation_errors_return_422_and_missing_404(app_env):
    bad = _ruleset()
    bad["rules"][0]["actions"] = [{"action": "not_real", "value": 1}]
    r = app_env.post("/api/v1/rule-center/rule-sets", json=bad)
    assert r.status_code == 422
    r = app_env.get("/api/v1/rule-center/rule-sets/missing-id")
    assert r.status_code == 404
    r = app_env.post("/api/v1/rule-center/rule-sets/missing-id/versions", json=_ruleset())
    assert r.status_code == 404


def test_test_endpoint_matches_and_optionally_runs_solver(app_env):
    rid = app_env.post("/api/v1/rule-center/rule-sets", json=_ruleset()).json()["data"]["id"]
    body = {
        "container_code": "20GP",
        "run_solver": True,
        "strategy": "ems",
        "time_limit_s": 0.5,
        "max_attempts": 1,
        "operator": "tester",
        "packages": [
            {"cargo_id": "P1", "package_type": "carton", "height_mm": 300,
             "length_mm": 400, "width_mm": 300, "gross_weight_kg": 10,
             "package_count": 1, "gross_weight_basis": "per_package"},
            {"cargo_id": "P2", "package_type": "glass", "height_mm": 200,
             "length_mm": 300, "width_mm": 200, "gross_weight_kg": 5,
             "package_count": 1, "gross_weight_basis": "per_package"},
        ],
    }
    r = app_env.post(f"/api/v1/rule-center/rule-sets/{rid}/test", json=body)
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["test_run_id"]
    by_rule = {x["rule_id"]: x for x in data["rule_results"]}
    assert by_rule["R1"]["matched_ids"] == ["P1"]
    assert by_rule["R2"]["matched_ids"] == ["P2"]
    assert data["solver_run"]["ran"] is True
    assert data["solver_run"]["best_placed_count"] == 2
    assert data["summary"]["solver_passed"] is True

    runs = app_env.get(f"/api/v1/rule-center/rule-sets/{rid}/test-runs").json()["data"]["test_runs"]
    assert len(runs) == 1 and runs[0]["id"] == data["test_run_id"]


def test_test_endpoint_rejects_ruleset_not_applicable_to_container(app_env):
    rid = app_env.post("/api/v1/rule-center/rule-sets", json=_ruleset()).json()["data"]["id"]
    r = app_env.post(f"/api/v1/rule-center/rule-sets/{rid}/test", json={
        "container_code": "40GP", "run_solver": True,
        "packages": [{"cargo_id": "P1", "package_type": "carton", "height_mm": 300,
                      "length_mm": 400, "width_mm": 300, "gross_weight_kg": 10,
                      "package_count": 1, "gross_weight_basis": "per_package"}],
    })
    assert r.status_code == 422
