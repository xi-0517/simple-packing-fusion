"""CR-01 A — Rule Center V2 contract tests (synthetic data, isolated DB)."""
from __future__ import annotations

BASE = "/api/v1/rule-center/v2"


def _err(resp):
    """Extract the structured error code from the app error envelope."""
    body = resp.json()
    if isinstance(body.get("error"), dict) and body["error"].get("code"):
        return body["error"]["code"]
    detail = body.get("detail")
    if isinstance(detail, dict):
        return detail.get("code")
    return None


def _rule_payload(rule_id: str, **over):
    data = {
        "rule_id": rule_id,
        "rule_name": f"测试规则 {rule_id}",
        "rule_domain": "spatial_geometry",
        "severity": "HARD",
        "status": "DRAFT",
        "applicability": {},
        "preconditions": [],
        "parameters": {},
        "definition": {"effect_key": f"test.{rule_id}", "effect_value": True,
                       "message": "测试约束"},
        "source_type": "STANDARD",
        "source_reference": "unit-test",
        "evidence": [{"type": "SPEC", "ref": "unit-test"}],
        "override_policy": {"hard_cannot_be_overridden": True},
        "implementation_status": "IMPLEMENTED",
    }
    data.update(over)
    return data


def _approve(client, rule_id: str):
    for target in ("PROPOSED", "VALIDATED", "APPROVED"):
        resp = client.post(f"{BASE}/rules/{rule_id}/transition",
                           json={"new_status": target, "operator": "qa"})
        assert resp.status_code == 200, resp.text
    return resp.json()["data"]


def test_catalog_seeds_six_domains_with_honest_status(app_env):
    resp = app_env.get(f"{BASE}/catalog")
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert [d["key"] for d in data["rule_domains"]] == [
        "cargo_properties", "stacking_load_bearing", "weight_balance",
        "spatial_geometry", "loading_operations", "customer_expert_knowledge",
    ]
    assert data["severities"] == ["HARD", "CONDITIONAL", "SOFT", "ADVISORY"]
    assert data["statuses"] == ["DRAFT", "PROPOSED", "VALIDATED", "APPROVED", "DEPRECATED"]
    assert data["schema_version"] == "rc2.snapshot.v1"
    rules = {r["rule_id"]: r for r in data["rules"]}
    assert len(rules) >= 25
    # Catalog-only knowledge must never pretend to be an enforced APPROVED rule.
    for rule in rules.values():
        if rule["implementation_status"] == "CATALOG_ONLY":
            assert rule["status"] != "APPROVED", rule["rule_id"]
        assert rule["implementation_status"] in ("IMPLEMENTED", "PARTIAL", "CATALOG_ONLY")
    summary = data["summary"]
    assert summary["total_rules"] == len(rules)
    assert len(summary["catalog_only_rules"]) >= 1
    # Every domain has at least one rule.
    for domain in data["rule_domains"]:
        assert summary["by_domain"][domain["key"]]["total"] >= 1


def test_hard_rule_lifecycle_cannot_skip_validation(app_env):
    bad = _rule_payload("RC2-T-LIFECYCLE", status="APPROVED")
    resp = app_env.post(f"{BASE}/rules", json=bad)
    assert resp.status_code == 422, resp.text
    assert _err(resp) == "RULE_REQUIRES_VALIDATION"

    created = app_env.post(f"{BASE}/rules", json=_rule_payload("RC2-T-LIFECYCLE"))
    assert created.status_code == 200, created.text
    assert created.json()["data"]["status"] == "DRAFT"

    skip = app_env.post(f"{BASE}/rules/RC2-T-LIFECYCLE/transition",
                        json={"new_status": "APPROVED"})
    assert skip.status_code == 422
    assert _err(skip) == "RULE_TRANSITION_INVALID"

    # VALIDATED requires a definition and evidence.
    prop = app_env.post(f"{BASE}/rules/RC2-T-LIFECYCLE/transition",
                        json={"new_status": "PROPOSED"})
    assert prop.status_code == 200
    val = app_env.post(f"{BASE}/rules/RC2-T-LIFECYCLE/transition",
                       json={"new_status": "VALIDATED"})
    assert val.status_code == 200, val.text
    ok = app_env.post(f"{BASE}/rules/RC2-T-LIFECYCLE/transition",
                      json={"new_status": "APPROVED"}).json()["data"]
    assert ok["status"] == "APPROVED"
    assert ok["approval_status"] == "APPROVED"

    # A new version always starts as a fresh DRAFT.
    ver = app_env.post(f"{BASE}/rules/RC2-T-LIFECYCLE/versions",
                       json={"rule_name": "测试规则 v2", "definition": {
                           "effect_key": "test.RC2-T-LIFECYCLE", "effect_value": False,
                           "message": "v2"}})
    assert ver.status_code == 200, ver.text
    assert ver.json()["data"]["rule_version"] == 2
    assert ver.json()["data"]["status"] == "DRAFT"


def test_conflicting_hard_rules_reported_and_excluded(app_env):
    for rule_id, value in (("RC2-T-CONFLICT-A", 100), ("RC2-T-CONFLICT-B", 200)):
        payload = _rule_payload(rule_id, applicability={
            "cargo_fields": [{"field": "scenario_tag", "op": "eq", "value": "conflict"}],
        }, definition={"effect_key": "test.limit_mm", "effect_value": value,
                       "message": f"限值 {value}"})
        assert app_env.post(f"{BASE}/rules", json=payload).status_code == 200
        _approve(app_env, rule_id)
    resp = app_env.post(f"{BASE}/evaluate", json={
        "packages": [{"cargo_id": "C1", "scenario_tag": "conflict", "stackable": True,
                      "stackable_known": True, "max_top_load_kg": 500,
                      "top_load_bearing_known": True}],
    })
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["status"] == "CONFLICT"
    conflict = data["conflicts"][0]
    assert conflict["code"] == "HARD_RULE_CONFLICT"
    assert conflict["effect_key"] == "test.limit_mm"
    assert {r["rule_id"] for r in conflict["rules"]} == {"RC2-T-CONFLICT-A", "RC2-T-CONFLICT-B"}
    emitted = {item["rule_id"] for item in data["outputs"]["hard_constraints"]}
    assert "RC2-T-CONFLICT-A" not in emitted
    assert "RC2-T-CONFLICT-B" not in emitted
    assert data["is_authoritative"] is False
    assert data["snapshot_hash"]


def test_missing_evidence_stays_unknown_never_pass(app_env):
    resp = app_env.post(f"{BASE}/evaluate", json={
        "packages": [{"cargo_id": "P1", "length_mm": 600, "width_mm": 400,
                      "height_mm": 300, "gross_weight_kg": 12.0}],
    })
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    codes = {u["code"] for u in data["unknowns"]}
    assert "STACKABILITY_UNKNOWN" in codes
    assert "TOP_LOAD_UNKNOWN" in codes
    assert data["status"] in ("CONDITIONAL", "VIOLATION")
    assert data["is_authoritative"] is False


def test_conditional_flags_and_approved_exception(app_env):
    payload = _rule_payload(
        "RC2-T-COND", severity="CONDITIONAL",
        applicability={"cargo_fields": [{"field": "scenario_tag", "op": "eq", "value": "fragile-case"}]},
        definition={"effect_key": "test.fragile_stack", "effect_value": False,
                    "message": "易碎品上方默认不得压载",
                    "forbidden_when": [{"field": "fragile", "op": "eq", "value": True}]},
    )
    assert app_env.post(f"{BASE}/rules", json=payload).status_code == 200
    _approve(app_env, "RC2-T-COND")
    pkg = {"cargo_id": "F1", "scenario_tag": "fragile-case", "fragile": True,
           "stackable": True, "stackable_known": True, "max_top_load_kg": 100,
           "top_load_bearing_known": True}
    resp = app_env.post(f"{BASE}/evaluate", json={"packages": [pkg]})
    data = resp.json()["data"]
    assert any(f["rule_id"] == "RC2-T-COND" for f in data["outputs"]["conditional_flags"])
    assert data["status"] in ("CONDITIONAL", "VIOLATION")

    # With an approved exception for this rule + cargo the flag resolves, not silently ignored.
    resp2 = app_env.post(f"{BASE}/evaluate", json={
        "packages": [pkg],
        "context": {"approved_exceptions": [
            {"rule_id": "RC2-T-COND", "cargo_id": "F1", "reason": "客户书面豁免 #A-17"},
        ]},
    })
    data2 = resp2.json()["data"]
    assert not any(f["rule_id"] == "RC2-T-COND" for f in data2["outputs"]["conditional_flags"])
    resolved = [c for c in data2["outputs"]["conditional_requirements"]
                if c["rule_id"] == "RC2-T-COND"]
    assert resolved and resolved[0]["status"] == "RESOLVED_BY_APPROVED_EXCEPTION"


def test_evaluate_snapshot_is_deterministic_and_persistable(app_env):
    packages = [{"cargo_id": "S1", "stackable": True, "stackable_known": True,
                 "max_top_load_kg": 80, "top_load_bearing_known": True,
                 "max_stack_layers": 3, "length_mm": 800, "width_mm": 600,
                 "height_mm": 500, "gross_weight_kg": 30}]
    r1 = app_env.post(f"{BASE}/evaluate", json={"packages": packages})
    r2 = app_env.post(f"{BASE}/evaluate", json={"packages": packages})
    assert r1.json()["data"]["snapshot_hash"] == r2.json()["data"]["snapshot_hash"]
    assert r1.json()["data"]["snapshot_id"] is None

    r3 = app_env.post(f"{BASE}/evaluate", json={"packages": packages, "persist": True})
    d3 = r3.json()["data"]
    assert d3["persisted"] is True and d3["snapshot_id"]
    snap = app_env.get(f"{BASE}/snapshots/{d3['snapshot_id']}")
    assert snap.status_code == 200
    sdata = snap.json()["data"]
    assert sdata["snapshot_hash"] == d3["snapshot_hash"]
    assert sdata["is_authoritative"] is False
    assert sdata["outputs"]["hard_constraints"] == d3["outputs"]["hard_constraints"]


def test_expert_knowledge_cannot_be_hard_and_needs_review(app_env):
    rule_count_before = len(app_env.get(f"{BASE}/rules").json()["data"]["rules"])
    hard = app_env.post(f"{BASE}/experts", json={
        "title": "师傅经验：重货先装", "description": "铸件靠内",
        "severity_hint": "HARD",
    })
    assert hard.status_code == 422
    assert _err(hard) == "EXPERT_CANNOT_BE_HARD"

    created = app_env.post(f"{BASE}/experts", json={
        "title": "师傅经验：铸件木箱顶部加垫板", "description": "顶面集中载荷须加垫板分散",
        "recommended_action": "顶部加 15mm 胶合垫板",
        "cargo_types": ["CAST-CRATE"],
        "severity_hint": "ADVISORY",
    })
    assert created.status_code == 200, created.text
    entry = created.json()["data"]
    assert entry["status"] == "DRAFT"

    # Cannot approve without evidence/case.
    no_ev = app_env.post(f"{BASE}/experts/{entry['id']}/confirm",
                         json={"confirmed_by": "senior-qa", "status": "APPROVED"})
    assert no_ev.status_code == 422
    assert _err(no_ev) == "EXPERT_EVIDENCE_REQUIRED"

    confirmed = app_env.post(f"{BASE}/experts/{entry['id']}/confirm",
                             json={"confirmed_by": "senior-qa", "status": "APPROVED",
                                   "evidence_refs": ["SOP-2026-07"]})
    assert confirmed.status_code == 200
    assert confirmed.json()["data"]["confirmed_by"] == "senior-qa"

    promote_hard = app_env.post(f"{BASE}/experts/{entry['id']}/promote",
                                json={"severity": "HARD"})
    assert promote_hard.status_code == 422
    assert _err(promote_hard) == "EXPERT_CANNOT_BE_HARD"
    promote_soft = app_env.post(f"{BASE}/experts/{entry['id']}/promote",
                                json={"severity": "SOFT"})
    assert promote_soft.status_code == 200
    assert promote_soft.json()["data"]["severity_hint"] == "SOFT"

    # Approved expert entry contributes advisory messages only; rules table untouched.
    ev = app_env.post(f"{BASE}/evaluate", json={
        "packages": [{"cargo_id": "CAST-CRATE", "stackable": True, "stackable_known": True,
                      "max_top_load_kg": 800, "top_load_bearing_known": True}],
    }).json()["data"]
    assert any("垫板" in str(a.get("message")) for a in ev["outputs"]["advisory_messages"])
    rules_after = app_env.get(f"{BASE}/rules").json()["data"]["rules"]
    assert len(rules_after) == rule_count_before


def test_case_feedback_only_raises_pending_suggestions(app_env):
    rule_count_before = len(app_env.get(f"{BASE}/rules").json()["data"]["rules"])
    case = app_env.post(f"{BASE}/cases", json={
        "case_key": "CASE-2026-001",
        "original_plan": {"plan_hash": "abc"},
        "final_plan": {"plan_hash": "def"},
        "manual_changes": [{"cargo_id": "A", "from": [0, 0, 0], "to": [10, 0, 0]}],
        "unplaced_reasons": [{"cargo_id": "Z", "reason": "门洞净空不足"}],
        "verification_status": "UNVERIFIED",
    })
    assert case.status_code == 200, case.text
    case_id = case.json()["data"]["id"]
    resp = app_env.post(f"{BASE}/cases/{case_id}/suggestions")
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["rules_created"] == 0
    assert len(data["suggestions"]) == 2
    assert all(s["status"] == "PENDING_REVIEW" for s in data["suggestions"])
    rules_after = app_env.get(f"{BASE}/rules").json()["data"]["rules"]
    assert len(rules_after) == rule_count_before
