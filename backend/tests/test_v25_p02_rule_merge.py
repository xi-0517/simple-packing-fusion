"""Phase 1 P0-2：规则按字段合并，不按执行顺序覆盖。

旧实现把 ``actions`` 依次赋值，后执行的（也就是优先级更低的）规则赢，
于是 ``DEMO-XY-2-3``(70) 把 ``DEMO-REMARKS-SALES``(100) 设的 2 层上限改回了 3。
这里锁定的是合并语义本身：

* 下限取最严（最大），上限取最严（最小）——低优先级不能放宽高优先级；
* 精确层数必须互相一致，且落在最终区间内，否则报冲突；
* 允许搭配取交集，禁止搭配取并集；
* 同时要求禁止堆叠与强制双层 → RULE_CONFLICT；
* 每个字段都留下「最终值 / 合并策略 / 每条来源规则」的痕迹。
"""

from __future__ import annotations

import json
from pathlib import Path

from app.services.loading.customer_rules import resolve_rules
from app.services.loading.manifest import CargoPackage
from app.services.loading.multi_container import _apply_constraints

PROFILE_PATH = Path(__file__).resolve().parents[1] / "app" / "resources" / "sample_customer_profile.json"


def _entity(**kw) -> dict:
    base = {"cargo_id": "X-1", "case_id": "X-1", "remarks": None,
            "length_mm": 1000, "width_mm": 800, "height_mm": 500}
    base.update(kw)
    return base


def _rule(rule_id: str, priority: float, actions: list[dict], **conditions) -> dict:
    return {"rule_id": rule_id, "rule_name": rule_id, "priority": priority,
            "conditions": conditions or None, "actions": actions, "enabled": True}


def test_a_lower_priority_rule_cannot_widen_an_upper_bound():
    rules = [
        _rule("HIGH", 100, [{"action": "set_max_layers", "value": 2}]),
        _rule("LOW", 70, [{"action": "set_max_layers", "value": 3}]),
    ]
    result = resolve_rules(_entity(), rules, {})
    assert result.constraints["max_layers"] == 2
    assert [s["rule_id"] for s in result.provenance["max_layers"]["sources"]] == ["HIGH", "LOW"]
    assert result.provenance["max_layers"]["merge"] == "strictest_upper_bound"


def test_b_lower_bounds_take_the_strictest_value():
    rules = [
        _rule("A", 10, [{"action": "set_min_layers", "value": 1}]),
        _rule("B", 20, [{"action": "set_min_layers", "value": 3}]),
        _rule("C", 30, [{"action": "set_min_layers", "value": 2}]),
    ]
    result = resolve_rules(_entity(), rules, {})
    assert result.constraints["min_layers"] == 3


def test_c_force_stack_implies_at_least_two_but_never_lowers_a_floor():
    rules = [_rule("S", 10, [{"action": "force_stack"}])]
    result = resolve_rules(_entity(), rules, {})
    assert result.constraints["min_layers"] == 2
    assert result.constraints["forced_stack"] is True

    rules = [_rule("S", 10, [{"action": "force_stack"},
                             {"action": "set_min_layers", "value": 3}])]
    result = resolve_rules(_entity(), rules, {})
    assert result.constraints["min_layers"] == 3


def test_d_exact_layers_must_agree_and_must_fit_the_range():
    agree = [_rule("A", 10, [{"action": "set_exact_layers", "value": 2}]),
             _rule("B", 20, [{"action": "set_exact_layers", "value": 2}])]
    result = resolve_rules(_entity(), agree, {})
    assert result.constraints["exact_layers"] == 2
    assert not result.conflicts

    disagree = [_rule("A", 10, [{"action": "set_exact_layers", "value": 2}]),
                _rule("B", 20, [{"action": "set_exact_layers", "value": 3}])]
    result = resolve_rules(_entity(), disagree, {})
    assert any(c["code"] == "EXACT_LAYERS_CONFLICT" for c in result.conflicts)

    out_of_range = [_rule("A", 10, [{"action": "set_exact_layers", "value": 3}]),
                    _rule("B", 20, [{"action": "set_max_layers", "value": 2}])]
    result = resolve_rules(_entity(), out_of_range, {})
    assert any(c["code"] == "EXACT_LAYERS_CONFLICT" for c in result.conflicts)


def test_e_allowed_with_intersects_and_prohibited_with_unions():
    rules = [
        _rule("A", 10, [{"action": "set_allowed_with", "value": ["ZY", "ZZ", "XY"]}]),
        _rule("B", 20, [{"action": "set_allowed_with", "value": ["ZY", "ZZ"]}]),
        _rule("C", 30, [{"action": "set_prohibited_with", "value": ["LS"]}]),
        _rule("D", 40, [{"action": "set_prohibited_with", "value": ["JS"]}]),
    ]
    result = resolve_rules(_entity(), rules, {})
    assert result.constraints["allowed_with"] == ("ZY", "ZZ")
    assert result.constraints["prohibited_with"] == ("JS", "LS")


def test_f_prohibit_and_force_together_are_a_conflict():
    rules = [_rule("NO", 10, [{"action": "prohibit_stack"}]),
             _rule("YES", 20, [{"action": "force_stack"}])]
    result = resolve_rules(_entity(), rules, {})
    assert any(c["code"] == "RULE_CONFLICT" and c["field"] == "stacking"
               for c in result.conflicts)
    assert result.constraints["allow_stack"] is False


def test_g_preferences_still_follow_priority():
    rules = [_rule("HIGH", 100, [{"action": "set_color_group", "value": "PEACH"}]),
             _rule("LOW", 10, [{"action": "set_color_group", "value": "WHITE"}])]
    result = resolve_rules(_entity(), rules, {})
    assert result.constraints["color_group"] == "PEACH"


def test_h_provenance_is_serialisable_and_names_every_source():
    rules = [_rule("A", 10, [{"action": "set_max_layers", "value": 3}]),
             _rule("B", 20, [{"action": "set_max_layers", "value": 2}])]
    result = resolve_rules(_entity(), rules, {})
    encoded = json.dumps(result.to_dict(), ensure_ascii=False)
    assert "strictest_upper_bound" in encoded
    assert {s["rule_id"] for s in result.provenance["max_layers"]["sources"]} == {"A", "B"}


def test_i_sample_p_xy_caps_at_two_layers_end_to_end():
    """P（双层）必须压得过品类上限，且这一点要落到包装件上，不是只写在报告里。"""
    profile = json.loads(PROFILE_PATH.read_text(encoding="utf-8"))
    package = CargoPackage(
        cargo_id="XY-9", description="P XY", package_type="CASE", quantity=1, package_count=1,
        length_mm=1000, width_mm=800, height_mm=500,
        gross_weight_kg=300, net_weight_kg=300, planning_mass_kg=300,
        planning_mass_basis="line_total_net", case_id="XY-9", remarks="P（双层）",
    )
    constrained, explanations, conflicts = _apply_constraints([package], profile)
    assert not conflicts
    assert constrained[0].max_stack_layers == 2
    assert constrained[0].rule_constraints["min_layers"] == 2
    merged = explanations[0]["provenance"]["max_layers"]
    assert merged["value"] == 2
    assert merged["sources"][0]["rule_id"] == "DEMO-REMARKS-SALES"
