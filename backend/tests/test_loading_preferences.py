"""Phase A/B-Correction: optional loading preferences (data layer only)."""
from __future__ import annotations

import copy

from app.services.loading import loading_preferences as lp
from app.services.loading.manifest import CargoPackage


def _package(pid, *, length=1000.0, width=800.0, height=600.0, tags=None):
    return CargoPackage(
        cargo_id=pid, description=pid, package_type="Box", quantity=1,
        package_count=1, length_mm=length, width_mm=width, height_mm=height,
        gross_weight_kg=None, net_weight_kg=None,
        physical_package_id=f"PHYS#{pid}",
        rule_constraints={"tags": tags or []},
    )


def _config(**overrides):
    cfg = lp.default_config()
    cfg["enabled"] = True
    for rule, values in overrides.items():
        cfg[rule]["enabled"] = True
        cfg[rule].update(values)
    return cfg


def test_23_default_off_has_no_effect():
    packages = [_package("A", tags=["OVERSIZED"])]
    result = lp.evaluate_packages(lp.default_config(), packages)
    assert not result.enabled and result.matches == []
    assert packages[0].rule_constraints == {"tags": ["OVERSIZED"]}


def test_24_25_explicit_ids_for_oversized_and_overlength():
    packages = [_package("A"), _package("B"), _package("C")]
    cfg = _config(**{lp.RULE_OVERSIZED: {"package_ids": ["A", "B"]}})
    result = lp.evaluate_packages(cfg, packages)
    assert {m.package_id for m in result.matches} == {"PHYS#A", "PHYS#B"}
    assert all(m.preferred_zone == lp.DOOR_ZONE for m in result.matches)
    assert all(m.basis == "explicit_package_id" for m in result.matches)


def test_26_configured_length_threshold_classifies_from_real_dimensions():
    packages = [_package("LONG", length=2600), _package("SHORT", length=900)]
    cfg = _config(**{lp.RULE_OVERSIZED: {"package_ids": [], "tags": [],
                                         "length_threshold_mm": 2500}})
    result = lp.evaluate_packages(cfg, packages)
    assert [m.package_id for m in result.matches] == ["PHYS#LONG"]
    assert result.matches[0].evidence["max_dimension_mm"] == 2600.0


def test_27_without_threshold_no_automatic_oversized_guess():
    packages = [_package("BIG", length=9000, tags=[])]
    cfg = _config(**{lp.RULE_OVERSIZED: {"package_ids": [], "tags": []}})
    result = lp.evaluate_packages(cfg, packages)
    assert result.matches == []
    assert any(f.code == "AUTO_SIZE_CLASSIFICATION_DISABLED" for f in result.findings)


def test_28_configured_volume_threshold_classifies_bulky():
    packages = [_package("VOL", length=2000, width=1500, height=1200),
                _package("SMALL", length=500, width=400, height=300)]
    cfg = _config(**{lp.RULE_BULKY: {"package_ids": [], "tags": [],
                                     "volume_threshold_m3": 1.0}})
    result = lp.evaluate_packages(cfg, packages)
    assert [m.package_id for m in result.matches] == ["PHYS#VOL"]
    assert result.matches[0].preferred_zone == lp.INNER_ZONE
    assert result.matches[0].loading_order == lp.FIRST


def test_29_missing_dimensions_are_not_bulky():
    packages = [_package("NODIM", length=None, width=800, height=600)]
    cfg = _config(**{lp.RULE_BULKY: {"package_ids": [], "tags": [],
                                     "volume_threshold_m3": 0.1}})
    result = lp.evaluate_packages(cfg, packages)
    assert result.matches == []


def test_30_inspection_requires_a_concrete_cargo_package():
    packages = [_package("INSPECT")]
    cfg = _config(**{lp.RULE_INSPECTION: {"reserved_package_ids": ["Cargo#NOMATCH"]}})
    result = lp.evaluate_packages(cfg, packages)
    assert result.matches == []
    assert any(f.code == "INSPECTION_PACKAGE_ID_UNRESOLVED" for f in result.findings)


def test_31_required_count_alone_returns_selection_required():
    packages = [_package("A"), _package("B")]
    cfg = _config(**{lp.RULE_INSPECTION: {"required_count": 2}})
    result = lp.evaluate_packages(cfg, packages)
    assert result.matches == []
    assert any(f.code == "INSPECTION_SELECTION_REQUIRED" for f in result.findings)


def test_32_inspection_preference_is_door_zone_and_last():
    packages = [_package("INSPECT")]
    cfg = _config(**{lp.RULE_INSPECTION: {
        "reserved_package_ids": ["INSPECT"], "required_count": 1}})
    result = lp.evaluate_packages(cfg, packages)
    assert len(result.matches) == 1
    assert result.matches[0].preferred_zone == lp.DOOR_ZONE
    assert result.matches[0].loading_order == lp.LAST
    assert result.matches[0].evidence["avoid_top_load"] is True


def test_33_bulky_outputs_inner_zone_and_first():
    packages = [_package("BULKY", tags=["BULKY"])]
    cfg = _config(**{lp.RULE_BULKY: {"package_ids": ["BULKY"]}})
    match = lp.evaluate_packages(cfg, packages).matches[0]
    assert match.preferred_zone == lp.INNER_ZONE
    assert match.loading_order == lp.FIRST


def test_34_oversized_and_overlength_output_door_zone():
    packages = [_package("OVER", tags=["OVERSIZED"]),
                _package("LONG", tags=["OVERLENGTH"])]
    cfg = _config(**{lp.RULE_OVERSIZED: {"package_ids": ["OVER", "LONG"]}})
    matches = lp.evaluate_packages(cfg, packages).matches
    assert len(matches) == 2
    assert all(m.preferred_zone == lp.DOOR_ZONE for m in matches)


def test_35_opposite_preferences_produce_conflict():
    packages = [_package("BOTH", tags=["OVERSIZED", "BULKY"])]
    cfg = _config(**{lp.RULE_OVERSIZED: {"package_ids": ["BOTH"]},
                     lp.RULE_BULKY: {"package_ids": ["BOTH"]}})
    result = lp.evaluate_packages(cfg, packages)
    assert any(f.code == "PREFERENCE_CONFLICT" for f in result.findings)


def test_36_explicit_inspection_has_explained_priority():
    packages = [_package("BOTH", tags=["BULKY"])]
    cfg = _config(**{lp.RULE_BULKY: {"package_ids": ["BOTH"]},
                     lp.RULE_INSPECTION: {"reserved_package_ids": ["BOTH"]}})
    result = lp.evaluate_packages(cfg, packages)
    finding = next(f for f in result.findings
                   if f.code == "INSPECTION_PREFERENCE_PRIORITY")
    assert "人工" not in finding.resolution  # priority is explanatory, not a solver edit
    assert "强制安全约束" in finding.resolution
    assert "不改动摆放" in finding.resolution


def test_37_preferences_do_not_touch_plan_or_safety():
    packages = [_package("A", tags=["OVERSIZED"])]
    cfg = _config(**{lp.RULE_OVERSIZED: {"package_ids": ["A"]}})
    plan = {"status": "CONDITIONAL", "solve": {"placements": [{"cargo_id": "A"}]}}
    frozen = copy.deepcopy(plan)
    result = lp.evaluate_packages(cfg, packages)
    enriched = lp.canonical_plan_metadata(plan, result)
    assert plan == frozen
    assert enriched["solve"] == frozen["solve"]
    assert enriched["loading_preferences"]["solver_executed"] is False
    assert enriched["loading_preferences"]["hard_safety_rules_unchanged"] is True


def test_38_default_off_and_config_changes_leave_canonical_plan_unchanged():
    plan = {"status": "INFEASIBLE", "solve": {"placements": []}}
    for cfg in (lp.default_config(),
                _config(**{lp.RULE_OVERSIZED: {"package_ids": ["MISSING"]}})):
        enriched = lp.canonical_plan_metadata(plan, lp.evaluate_packages(cfg, []))
        assert enriched["status"] == "INFEASIBLE"
        assert enriched["solve"] == {"placements": []}


def test_priority_single_shipment_over_customer_over_default():
    customer = {"enabled": True, lp.RULE_OVERSIZED: {
        "enabled": True, "package_ids": ["CUSTOMER"]}}
    override = {lp.RULE_OVERSIZED: {"package_ids": ["SINGLE"]}}
    cfg = lp.resolve_preferences(customer, override)
    assert cfg[lp.RULE_OVERSIZED]["package_ids"] == ["SINGLE"]
    assert lp.resolve_preferences(customer)["enabled"] is True
    off = lp.resolve_preferences({"enabled": False, lp.RULE_OVERSIZED: {"enabled": True}})
    assert off[lp.RULE_OVERSIZED]["enabled"] is False


def test_config_validation_rejects_invented_thresholds_and_hard_priority():
    cfg = _config(**{lp.RULE_OVERSIZED: {"length_threshold_mm": 0},
                     lp.RULE_BULKY: {"volume_threshold_m3": -1,
                                     "priority": "HARD"}})
    codes = {issue["code"] for issue in lp.validate_preferences(cfg)}
    assert {"INVALID_LENGTH_THRESHOLD", "INVALID_VOLUME_THRESHOLD",
            "HARD_PRIORITY_NOT_ALLOWED"} <= codes
