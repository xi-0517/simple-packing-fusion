"""Gate Z6 · 多方案候选 HTTP 层测试。

只验证三件事（不重复单测已覆盖的算法逻辑）：
  * 路由真实注册在 ``/api/v1`` 下（错前缀会掉进 SPA 兜底返回 405，不能当证据）；
  * 非法授权语义以 422 + 机器码返回，而不是静默降级成可搜索；
  * 合法请求返回结构化候选，且候选带可机读快照。
"""
from __future__ import annotations

import json

ENDPOINT = "/api/v1/loading/simple-packing/full-load/multi-plan"


def _pkgs(n: int = 4):
    return [{
        "package_id": f"B-{i + 1}", "cargo_name": "箱",
        "length_mm": 1000, "width_mm": 1000, "height_mm": 900,
        "weight_kg": 300, "quantity": 1,
    } for i in range(n)]


def test_preferred_without_allowed_codes_is_rejected_with_a_code(app_env):
    resp = app_env.post(ENDPOINT, json={
        "packages": _pkgs(), "mode": "PREFERRED", "fixed_codes": ["20GP"],
    })
    assert resp.status_code == 422, resp.text[:300]
    body = resp.json()
    assert body["error"]["code"] == "INVALID_PLAN_CONSTRAINT"
    assert "allowed_codes" in json.dumps(body, ensure_ascii=False)


def test_fixed_with_a_wider_count_range_is_rejected(app_env):
    resp = app_env.post(ENDPOINT, json={
        "packages": _pkgs(), "mode": "FIXED", "fixed_codes": ["20GP"],
        "min_count": 1, "max_count": 3,
    })
    assert resp.status_code == 422, resp.text[:300]
    assert resp.json()["error"]["code"] == "INVALID_PLAN_CONSTRAINT"


def test_empty_packages_is_rejected(app_env):
    resp = app_env.post(ENDPOINT, json={
        "packages": [], "mode": "FIXED", "fixed_codes": ["20GP"],
    })
    assert resp.status_code == 422, resp.text[:300]
    assert resp.json()["error"]["code"] == "PACKAGES_REQUIRED"


def test_fixed_mode_returns_exactly_the_requested_composition(app_env):
    resp = app_env.post(ENDPOINT, json={
        "packages": _pkgs(), "mode": "FIXED", "fixed_codes": ["20GP"],
        "deadline_seconds": 25, "per_candidate_seconds": 10,
        "options": {"multistart_starts": 1, "alns_iterations": 1,
                    "alns_seconds": 1, "time_budget_seconds": 2,
                    "search_restarts": 0, "fill_repair": False},
    })
    assert resp.status_code == 200, resp.text[:400]
    data = resp.json()["data"]
    assert data["constraint"]["mode"] == "FIXED"
    assert data["summary"]["alternatives_allowed"] is False
    assert len(data["candidates"]) == 1
    cand = data["candidates"][0]
    assert cand["composition"]["codes"] == ["20GP"]
    assert cand["composition"]["is_original"] is True
    assert cand["placement_signature"]
    assert "payload" in cand and "result" in cand["payload"]
    assert data["search"]["compositions_planned"] == 1


def test_route_is_registered_under_the_v1_prefix(app_env):
    # 405 说明请求落到了 SPA 兜底而不是真实路由
    resp = app_env.post("/api/loading/simple-packing/full-load/multi-plan", json={})
    assert resp.status_code in (404, 405)
    ok = app_env.post(ENDPOINT, json={"packages": [], "mode": "FIXED",
                                      "fixed_codes": ["20GP"]})
    assert ok.status_code == 422
