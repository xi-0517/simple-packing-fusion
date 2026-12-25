"""V4.4 autonomous business rule centre — service unit tests."""
from __future__ import annotations

import pytest

from app.services.rule_center import (
    RULE_CENTER_VERSION,
    action_capability,
    append_version,
    compile_content,
    create_ruleset,
    get_ruleset,
    list_rulesets,
    list_test_runs,
    matrix_snapshot,
    normalize_condition,
    set_enabled,
    test_ruleset as run_ruleset_test,
)
from app.services.rule_center.service import (
    normalize_rule, rules_for_compiler, validate_ruleset_content,
)


def _sample_rules():
    return {
        "name": "客户A规则",
        "description": "测试规则集",
        "customer_name": "客户A",
        "container_codes": ["20GP"],
        "rules": [
            {
                "rule_id": "R1", "name": "限高2100", "severity": "HARD",
                "priority": 10, "enabled": True,
                "condition": {"logic": "AND", "children": [
                    {"field": "package_type", "op": "equals", "value": "carton"},
                    {"logic": "OR", "children": [
                        {"field": "height_mm", "op": "greater_than", "value": 100},
                        {"field": "remarks", "op": "contains", "value": "高"},
                    ]},
                ]},
                "actions": [{"action": "set_hard_height_limit_mm", "value": 2100}],
            },
            {
                "rule_id": "R2", "name": "人工确认", "severity": "HARD",
                "priority": 5, "enabled": True,
                "condition": {"field": "package_type", "op": "equals", "value": "glass"},
                "actions": [{"action": "require_manual_confirmation"}],
            },
            {
                "rule_id": "R3", "name": "分柜偏好", "severity": "PREFERENCE",
                "priority": 1, "enabled": True,
                "condition": {"field": "package_type", "op": "equals", "value": "carton"},
                "actions": [{"action": "set_color_group", "value": "BLUE"}],
            },
            {
                "rule_id": "R4", "name": "停用规则", "severity": "HARD",
                "priority": 99, "enabled": False,
                "condition": {"field": "package_type", "op": "equals", "value": "carton"},
                "actions": [{"action": "set_hard_height_limit_mm", "value": 1000}],
            },
        ],
    }


# ---------------------------------------------------------------------------
# Normalisation / validation
# ---------------------------------------------------------------------------

def test_normalize_condition_supports_nested_and_or_and_not():
    cond = normalize_condition({
        "logic": "and",
        "children": [
            {"field": "package_type", "op": "equals", "value": "carton"},
            {"logic": "OR", "children": [
                {"field": "height_mm", "op": "greater_than", "value": 100},
                {"field": "remarks", "op": "is_not_empty"},
            ]},
        ],
    })
    assert "all" in cond and len(cond["all"]) == 2
    inner = cond["all"][1]
    assert "any" in inner and len(inner["any"]) == 2
    # Production shape is idempotent.
    again = normalize_condition(cond)
    assert again == cond
    assert normalize_condition({"not": {"field": "fragile", "op": "equals", "value": True}}) == {
        "not": {"field": "fragile", "op": "equals", "value": True}}
    assert normalize_condition({"logic": "AND", "children": []}) is None
    with pytest.raises(ValueError):
        normalize_condition({"logic": "XOR", "children": []})
    with pytest.raises(ValueError):
        normalize_condition({"op": "equals", "value": 1})


def test_normalize_rule_severity_and_actions():
    r = normalize_rule({
        "rule_id": "R9", "name": "偏好", "severity": "optimization",
        "condition": {"field": "package_type", "op": "equals", "value": "a"},
        "actions": [{"action": "set_color_group", "value": "RED"}],
    }, 0)
    assert r["severity"] == "PREFERENCE"
    assert r["version"] == "1"
    assert r["conditions_prod"] is not None
    with pytest.raises(ValueError):
        normalize_rule({"rule_id": "X", "severity": "HARD", "actions": []})
    with pytest.raises(ValueError):
        normalize_rule({"rule_id": "X", "severity": "SOMETHING",
                        "actions": [{"action": "set_color_group", "value": "R"}]})


def test_validate_ruleset_rejects_duplicate_ids_and_unknown_action():
    content = validate_ruleset_content(_sample_rules())
    assert content["customer_name"] == "客户A"
    assert content["container_codes"] == ["20GP"]
    assert len(content["rules"]) == 4
    bad = _sample_rules()
    bad["rules"][1]["rule_id"] = "R1"
    with pytest.raises(ValueError):
        validate_ruleset_content(bad)
    bad2 = _sample_rules()
    bad2["rules"][0]["actions"] = [{"action": "definitely_not_an_action", "value": 1}]
    with pytest.raises(ValueError):
        validate_ruleset_content(bad2)


def test_rules_for_compiler_skips_disabled_and_maps_preference_to_soft():
    content = validate_ruleset_content(_sample_rules())
    rules = rules_for_compiler(content)
    ids = [r["rule_id"] for r in rules]
    assert "R4" not in ids
    by_id = {r["rule_id"]: r for r in rules}
    assert by_id["R1"]["constraint_type"] == "HARD"
    assert by_id["R3"]["constraint_type"] == "SOFT"


# ---------------------------------------------------------------------------
# Compilation & capability honesty
# ---------------------------------------------------------------------------

def test_compile_marks_active_review_unsupported_disabled_correctly():
    content = validate_ruleset_content(_sample_rules())
    compiled = compile_content(content)
    statuses = {s["rule_id"]: s for s in compiled["rule_statuses"]}
    # R1: HARD + compiler emitted hard_height_limit_mm + Validator supports + 3D solver supports.
    assert statuses["R1"]["status"] == "ACTIVE"
    assert statuses["R1"]["effective"] is True
    assert statuses["R1"]["execution_evidence"]["validator_constraints_keys"] == ["hard_height_limit_mm"]
    assert statuses["R1"]["execution_evidence"]["passed_to_solver"] is True
    # R2: no_upside_down is not supported by any solver/validator -> REVIEW/UNSUPPORTED, never active.
    assert statuses["R2"]["status"] in ("REVIEW", "UNSUPPORTED")
    assert statuses["R2"]["effective"] is False
    # R3: PREFERENCE maps to SOFT; color group only changes a legacy option, not an
    # enforceable selection input for the 3D solver -> not ACTIVE, scope preference-only.
    assert statuses["R3"]["status"] in ("REVIEW", "PARTIAL")
    assert statuses["R3"]["effective"] is False
    assert statuses["R3"]["execution_evidence"]["scope"] == "SELECTION_PREFERENCE_ONLY"
    # R4 disabled -> not part of compiler input, not active.
    assert statuses["R4"]["status"] == "DISABLED"
    assert compiled["active_rule_ids"] == ["R1"]
    assert "R4" in compiled["disabled_rule_ids"]
    assert compiled["rule_count"] == 4
    assert compiled["validator_constraints"]["hard_height_limit_mm"] == 2100.0
    assert compiled["authority_note"]


def test_compile_reports_execution_evidence_never_fakes_emission():
    content = validate_ruleset_content({"rules": [{
        "rule_id": "H1", "severity": "HARD",
        "condition": {"field": "case_id", "op": "starts_with", "value": "AB"},
        "actions": [{"action": "set_max_layers", "value": 2}],
    }]})
    compiled = compile_content(content)
    st = compiled["rule_statuses"][0]
    # group mapping is emitted as validator constraints, but max_stack_layers is only
    # PARTIAL for solver3d and not authoritative in validator -> cannot be ACTIVE.
    assert st["status"] != "ACTIVE"
    assert st["effective"] is False
    assert "group_prefixes" in compiled["validator_constraints"]
    assert "AB" in compiled["validator_constraints"]["group_prefixes"]


def test_capability_matrix_has_four_columns_and_policy():
    snap = matrix_snapshot()
    assert snap["capability_version"].startswith("v4.4")
    assert snap["policy"]["unknown_fails_closed"] is True
    for name in ("set_hard_height_limit_mm", "set_max_layers", "require_manual_confirmation",
                 "set_color_group", "set_min_support_ratio"):
        cap = snap["actions"][name]
        for key in ("frontend_configurable", "compiler_supported", "solver_2d_support",
                    "solver_3d_support", "validator_support", "effect"):
            assert key in cap, (name, key)
    assert snap["actions"]["set_hard_height_limit_mm"]["solver_3d_support"] == "supported"
    assert snap["actions"]["require_manual_confirmation"]["solver_3d_support"] == "unsupported"
    assert snap["actions"]["require_manual_confirmation"]["validator_support"] in ("unsupported", "unknown")
    assert action_capability("unknown_thing")["effect"] == "unknown_action"
    assert snap["frontend"]["condition_groups"] == ["AND", "OR"]
    assert [s["value"] for s in snap["frontend"]["severities"]] == ["HARD", "SOFT", "PREFERENCE"]


# ---------------------------------------------------------------------------
# Append-only persistence
# ---------------------------------------------------------------------------

def test_create_append_version_is_append_only(app_env):
    # Use the API's isolated DB dependency through the service layer.
    from app.db.session import SessionLocal
    db = SessionLocal()
    try:
        created = create_ruleset(db, _sample_rules(), "tester")
        rid = created["id"]
        assert created["current_version"] == 1
        v1 = created["versions"][0]
        v1_hash = v1["content_hash"]
        assert created["enabled"] is True
        assert created["is_authoritative_plan"] is False

        updated_payload = _sample_rules()
        updated_payload["rules"] = updated_payload["rules"][:1]
        updated_payload["name"] = "客户A规则-精简"
        updated_payload["note"] = "精简"
        second = append_version(db, rid, updated_payload, "tester2")
        assert second["current_version"] == 2
        versions = second["versions"]
        assert len(versions) == 2
        assert {v["version"] for v in versions} == {1, 2}
        # Historical version content/hash is untouched.
        old = [v for v in versions if v["version"] == 1][0]
        assert old["content_hash"] == v1_hash
        assert old["note"] == "初始版本"

        third = append_version(db, rid, updated_payload, "tester2")
        assert third["current_version"] == 3
        assert [v["version"] for v in third["versions"]] == [3, 2, 1]

        # Disable only flips the pointer flag; versions stay intact.
        disabled = set_enabled(db, rid, False, "tester")
        assert disabled["enabled"] is False
        assert len(disabled["versions"]) == 3

        listed = list_rulesets(db)
        row = [r for r in listed if r["id"] == rid][0]
        assert row["current_version"] == 3
        assert row["active_rule_count"] == 1
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Rule testing / simulation
# ---------------------------------------------------------------------------

def test_test_ruleset_matches_sample_cargo_and_records_run(app_env):
    from app.db.session import SessionLocal
    db = SessionLocal()
    try:
        created = create_ruleset(db, _sample_rules(), "tester")
        rid = created["id"]
        packages = {
            "container_code": "20GP",
            "packages": [
                {"cargo_id": "P1", "package_type": "carton", "height_mm": 500,
                 "length_mm": 400, "width_mm": 300, "gross_weight_kg": 10,
                 "remarks": "", "package_count": 1, "gross_weight_basis": "per_package"},
                {"cargo_id": "P2", "package_type": "glass", "height_mm": 200,
                 "length_mm": 300, "width_mm": 200, "gross_weight_kg": 5,
                 "remarks": "", "package_count": 1, "gross_weight_basis": "per_package"},
            ],
            "run_solver": False,
        }
        result = run_ruleset_test(db, rid, packages, "operator1")
        assert result["test_run_id"]
        assert result["input_hash"]
        by_rule = {r["rule_id"]: r for r in result["rule_results"]}
        assert set(by_rule["R1"]["matched_ids"]) == {"P1"}
        assert by_rule["R3"]["matched_ids"] == ["P1"]
        assert by_rule["R2"]["matched_ids"] == ["P2"]
        assert result["summary"]["active_rules"] == 1
        assert result["summary"]["solver_ran"] is False
        # Run persisted append-only.
        runs = list_test_runs(db, rid)
        assert len(runs) == 1 and runs[0]["id"] == result["test_run_id"]
        assert runs[0]["created_by"] == "operator1"
    finally:
        db.close()


def test_test_ruleset_run_solver_uses_validator_and_rejects_wrong_container(app_env):
    from app.db.session import SessionLocal
    db = SessionLocal()
    try:
        created = create_ruleset(db, _sample_rules(), "tester")
        rid = created["id"]
        packages = [
            {"cargo_id": "P1", "package_type": "carton", "height_mm": 500,
             "length_mm": 400, "width_mm": 300, "gross_weight_kg": 10,
             "package_count": 1, "gross_weight_basis": "per_package"},
        ]
        result = run_ruleset_test(db, rid, {
            "packages": packages, "container_code": "20GP",
            "run_solver": True, "strategy": "ems", "time_limit_s": 0.5,
            "max_attempts": 1,
        }, "operator1")
        solver_run = result["solver_run"]
        assert solver_run["ran"] is True
        assert solver_run["best_placed_count"] == 1
        assert solver_run["validator"]["passed"] is True
        assert solver_run["solver_options_not_implemented"] is not None
        # Ruleset only applies to 20GP; 40GP must raise a validation error.
        with pytest.raises(ValueError):
            run_ruleset_test(db, rid, {
                "packages": packages, "container_code": "40GP", "run_solver": True,
            }, "operator1")
    finally:
        db.close()
