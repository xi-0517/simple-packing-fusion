"""V4.3/V4.5 independent 3D solver HTTP surface tests (isolated DB via app_env)."""
from __future__ import annotations


def _packages():
    return [
        {"cargo_id": "P1", "description": "carton", "length_mm": 600,
         "width_mm": 400, "height_mm": 300, "gross_weight_kg": 10,
         "package_count": 1, "gross_weight_basis": "per_package"},
        {"cargo_id": "P2", "description": "carton", "length_mm": 500,
         "width_mm": 400, "height_mm": 250, "gross_weight_kg": 8,
         "package_count": 1, "gross_weight_basis": "per_package"},
    ]


def test_solver3d_capabilities(app_env):
    r = app_env.get("/api/v1/loading/simple-packing/solver3d/capabilities")
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["is_authoritative_plan"] is False
    assert "ems" in data["strategies"] and "extreme_points" in data["strategies"]


def test_solver3d_solve_returns_canonical_candidate(app_env):
    r = app_env.post("/api/v1/loading/simple-packing/solver3d/solve", json={
        "packages": _packages(), "container_code": "20GP",
        "strategy": "compare", "time_limit_s": 0.8, "max_attempts": 4, "top_k": 2,
    })
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["is_authoritative_plan"] is False
    assert data["legal_candidate_count"] >= 1
    best = data["best"]
    assert best["placed_count"] == 2
    assert best["validator"]["passed"] is True
    assert best["display_status"] in ("DELIVERABLE", "LOCAL_FEASIBLE_DIAGNOSTIC")
    canonical = best["canonical_preview"]
    assert canonical["module"] == "simple_packing_solver3d"
    assert canonical["is_authoritative_plan"] is False
    per_bin = canonical["result"]["per_bin"]
    assert per_bin and len(per_bin[0]["coords"]) == 2
    assert per_bin[0]["unplaced"] == []
    assert "validator" in canonical and "metrics" in canonical


def test_solver3d_solve_with_ruleset_id_uses_compiled_constraints(app_env):
    ruleset = {
        "name": "限高规则", "container_codes": ["20GP"],
        "rules": [{
            "rule_id": "R1", "name": "限高750", "severity": "HARD",
            "condition": {"field": "package_type", "op": "equals", "value": "carton"},
            "actions": [{"action": "set_hard_height_limit_mm", "value": 750}],
        }],
    }
    rid = app_env.post("/api/v1/rule-center/rule-sets", json=ruleset).json()["data"]["id"]
    r = app_env.post("/api/v1/loading/simple-packing/solver3d/solve", json={
        "packages": _packages(), "container_code": "20GP",
        "strategy": "ems", "time_limit_s": 0.6, "max_attempts": 1, "top_k": 1,
        "ruleset_id": rid,
    })
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["ruleset"]["ruleset_id"] == rid
    assert data["ruleset"]["active_rule_ids"] == ["R1"]
    assert data["constraints_passed"]["hard_height_limit_mm"] == 750.0
    assert data["config"]["hard_height_limit_mm"] == 750.0


def test_solver3d_solve_validation_errors(app_env):
    r = app_env.post("/api/v1/loading/simple-packing/solver3d/solve", json={
        "packages": [], "container_code": "20GP",
    })
    assert r.status_code == 422
    r = app_env.post("/api/v1/loading/simple-packing/solver3d/solve", json={
        "packages": _packages(), "container_code": "20GP", "strategy": "nope",
    })
    assert r.status_code == 422
    r = app_env.post("/api/v1/loading/simple-packing/solver3d/solve", json={
        "packages": _packages(), "container_code": "20GP", "ruleset_id": "missing",
    })
    assert r.status_code == 404
