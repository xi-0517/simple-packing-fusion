"""V3.1 双方案装箱：搜索控制、规则副本隔离、哈希与 Shadow 验收。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.services.loading import dual_plan_service as dual
from app.services.loading.plan_hash import compute_plan_hash, verify_plan_hash
from app.services.loading.plan_service import build_plan
from app.services.loading.container_specs import get_profile
from app.services.loading.manifest import CargoPackage

ROOT = Path(__file__).resolve().parents[2]
RAW = ROOT / "reports" / "V3.1" / "research" / "00_raw_data.json"
PROFILE = ROOT / "backend" / "app" / "resources" / "sample_customer_profile.json"


def _pkg(cid: str, mass: float = 180.0) -> CargoPackage:
    return CargoPackage(
        cargo_id=cid, description=cid, package_type="Box", quantity=1,
        package_count=1, length_mm=1000, width_mm=800, height_mm=700,
        gross_weight_kg=mass, net_weight_kg=None, can_rotate_90=True,
        stackable=True, stackable_known=True,
        max_top_load_kg=800, max_stack_layers=3,
    )


def test_plan_kind_context_changes_hash_but_keeps_history_compatible():
    plan = {"status": "CONDITIONAL", "container": {"code": "20GP"}}
    legacy = compute_plan_hash(plan)
    strict = dict(plan, plan_kind=dual.PLAN_KIND_STRICT)
    strict["plan_hash"] = compute_plan_hash(strict)
    evaluation = dict(plan, plan_kind=dual.PLAN_KIND_EVALUATION)
    evaluation["plan_hash"] = compute_plan_hash(evaluation)
    assert legacy != compute_plan_hash(strict)
    assert compute_plan_hash(strict) != compute_plan_hash(evaluation)
    assert verify_plan_hash(strict)["status"] == "MATCH"
    assert verify_plan_hash(evaluation)["status"] == "MATCH"
    assert verify_plan_hash(plan)["status"] == "MISSING"


def test_search_seed_is_search_control_only_and_default_is_unchanged():
    packages = [_pkg("P1"), _pkg("P2"), _pkg("P3")]
    container = get_profile("20GP")
    default = build_plan([], packages, container,
                         strategy_options={"strategy_code": "N_LAYER_CONSTRAINT_AWARE"})
    explicit = build_plan([], packages, container,
                          strategy_options={"strategy_code": "N_LAYER_CONSTRAINT_AWARE"},
                          search_seed=20261103, search_restarts=4000)
    assert default["summary"]["placed_count"] == explicit["summary"]["placed_count"]
    assert "search_control" not in default["strategy"]
    assert explicit["strategy"]["search_control"]["scope"] == "SEARCH_ONLY_NO_RULE_CHANGE"
    # 显式 seed 会写入 search_control 并因此改变内容哈希，这是可追溯性要求；
    # 不传参时行为与旧版完全一致。
    assert default["plan_hash"] != explicit["plan_hash"]


def test_exception_catalog_rejects_unapproved_and_absolute_hard_paths():
    profile = json.loads(PROFILE.read_text(encoding="utf-8"))
    variant, applied = dual.apply_approved_exceptions(profile, [])
    assert applied == []
    assert dual.rules_hash(variant) == dual.rules_hash(profile)
    with pytest.raises(dual.DualPlanError) as exc:
        dual.apply_approved_exceptions(profile, [{"exception_id": "JS_STACKING_APPROVAL"}])
    assert exc.value.code == "APPROVAL_REQUIRED"
    with pytest.raises(dual.DualPlanError) as exc:
        dual.apply_approved_exceptions(profile, [{
            "exception_id": "HARD_HEIGHT_LIMIT_APPROVAL",
            "target_path": "container.internal_length_mm",
            "approval_id": "A1", "approved_by": "x", "reason": "r", "approved_at": "t",
        }])
    assert exc.value.code == "ABSOLUTE_HARD_CONSTRAINT"


def test_demo2026001_shadow_base_and_multi_start_are_both_reproduced():
    profile = json.loads(PROFILE.read_text(encoding="utf-8"))
    raw = json.loads(RAW.read_text(encoding="utf-8"))
    out = dual.build_dual_plan(
        rows=None, packages=raw["packages"], profile=profile,
        container_codes=["20GP", "20GP", "20GP"], attempts=2, mode="shadow")
    base = out["base_summaries"]["strict"]
    assert base["placed_count"] == 79
    assert base["unplaced"] == ["JS-2"]
    assert out["comparison"]["scheme_a"]["placed_count"] == 80
    assert out["comparison"]["scheme_b"]["placed_count"] == 80
    assert out["rule_snapshots_equal"] is True
    assert out["comparison"]["rule_diff"] == []
    assert out["comparison"]["newly_loaded_cargo_ids"] == []
    assert out["strict"]["plan_hash"] != out["evaluation"]["plan_hash"]
    assert "STACK_DATA_MISSING" in out["verification"]["strict"]["evidence_codes"]
    assert out["comparison"]["scheme_a"]["safety"]["delivery_eligible"] is False
    assert "生产 Base 复现" in out["report_html"]


def test_dual_api_saves_two_independent_plans(app_env):
    client = app_env
    packages = [_pkg(f"D{i}") for i in range(4)]
    payload = {
        "name": "双方案影子验收",
        "packages": [p.__dict__ for p in packages],
        "container_codes": ["20GP"],
        "attempts": 1,
        "mode": "shadow",
    }
    response = client.post("/api/v1/loading/dual-plans", json=payload)
    assert response.status_code == 201, response.text
    data = response.json()["data"]
    assert len(data["plans"]) == 2
    assert data["plans"][0]["plan_id"] != data["plans"][1]["plan_id"]
    assert data["hashes_differ"] is True
    pair_id = data["pair_id"]
    detail = client.get(f"/api/v1/loading/dual-plans/{data['plans'][0]['plan_id']}")
    assert detail.status_code == 200, detail.text
    detail_data = detail.json()["data"]
    assert detail_data["pair_id"] == pair_id
    assert len(detail_data["plans"]) == 2
    assert all(p["plan_hash_check"]["status"] == "MATCH" for p in detail_data["plans"])
    report = client.get(f"/api/v1/loading/dual-plans/{data['plans'][0]['plan_id']}/report")
    assert report.status_code == 200
    assert "双方案装箱与客户规则差异报告" in report.text


def test_dual_api_rejects_non_shadow_mode(app_env):
    client = app_env
    payload = {
        "packages": [_pkg("D1").__dict__], "container_codes": ["20GP"],
        "attempts": 1, "mode": "production",
    }
    response = client.post("/api/v1/loading/dual-plans/solve", json=payload)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "DUAL_PLAN_MODE_NOT_ENABLED"


def test_build_comparison_uses_each_schemes_own_result():
    """Regression: scheme B stats must come from eval_result + eval plan, not strict."""
    from app.services.loading.dual_plan_service import build_comparison

    def fake_result(cid, count, status):
        return {
            "containers": [{"container_label": "C1", "summary": {"placed_count": count},
                            "solve": {"placements": []}}],
            "container_slots": [{"label": "C1", "remaining_length_mm": 100,
                                 "volume_utilization": 0.5}],
            "package_count": 10, "placed_count": count, "unplaced": [],
            "status": status,
        }

    strict = {"plan_hash": "A_HASH", "search_control_summary": {"elapsed_seconds": 1.0}}
    evaluation = {"plan_hash": "B_HASH", "search_control_summary": {"elapsed_seconds": 2.0}}
    strict_result = fake_result("A", 7, "PARTIAL")
    eval_result = fake_result("B", 9, "FEASIBLE")
    verify = {"geometry_valid": True, "physical_safety_ok": True,
              "evidence_sufficient": False, "delivery_eligible": False}
    out = build_comparison(strict, evaluation, strict_result, eval_result,
                           [], verify, verify)
    assert out["scheme_a"]["plan_hash"] == "A_HASH"
    assert out["scheme_b"]["plan_hash"] == "B_HASH"
    assert out["scheme_a"]["placed_count"] == 7
    assert out["scheme_b"]["placed_count"] == 9
    assert out["scheme_a"]["status"] == "PARTIAL"
    assert out["scheme_b"]["status"] == "FEASIBLE"
    assert out["scheme_a"]["elapsed_seconds"] == 1.0
    assert out["scheme_b"]["elapsed_seconds"] == 2.0
