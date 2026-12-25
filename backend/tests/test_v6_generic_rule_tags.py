"""V6 · 通用规则标签库（可组合 / 可识别 / 可编译进入运行求解）.

覆盖三件事：

1. 标签库规模、标签文字与能力口径一致（每个 pref 标签都有 action→effect→cost 路径）；
2. 新偏好效果在**真实几何**上能区分两种布局，而不是永远返回同一个常数；
   缺少必要证据（质量/易碎/堆叠/优先级）时保持中性并说明 reason；
3. 经规则中心编译后，preference_rules 真进入 Hybrid 候选评分并保留合法性。
"""
from __future__ import annotations

import pytest

from app.services.rule_center.preferences import (
    PREF_EFFECTS, PREF_TAG_LABELS, RULE_BLOCKS, block_catalog, preference_cost,
    preference_rules_from_compile, rules_from_blocks,
)
from app.services.rule_center.capabilities import action_capability
from app.services.rule_center.service import compile_content, validate_ruleset_content
from experiments.solver3d.models import CandidateSolution, Placement3D

PROFILE = type("P", (), {"length_mm": 6000.0, "width_mm": 2350.0, "height_mm": 2350.0})()
KM = {"m": 6000.0, "w": 2350.0, "h": 2350.0}


def _compile(ids: list[str]) -> dict:
    content = validate_ruleset_content({"name": "V6 tags", "rules": rules_from_blocks(ids)})
    return compile_content(content)


def _cand(placements: list[Placement3D], **metrics) -> CandidateSolution:
    return CandidateSolution(
        strategy="test", seed=1, order_variant="t", placements=placements,
        unplaced=[], elapsed_s=0.1, nodes=1, anchors_generated=1, metrics=dict(metrics),
    )


def _pref(effect: str, priority: float = 50.0) -> list[dict]:
    return [{"rule_id": "T", "action": "prefer_" + effect[5:],
             "effect": effect, "priority": priority}]


def _cost(effect: str, placements: list[Placement3D], rows: dict | None = None,
          **metrics) -> tuple[float, list[dict]]:
    return preference_cost(_cand(placements, **metrics), _pref(effect), rows or {}, PROFILE)


# --------------------------------------------------------------------- catalog
def test_generic_tag_catalog_is_large_and_well_formed():
    cat = block_catalog()
    blocks = cat["blocks"]
    assert len(blocks) >= 40, f"expected >=40 generic tag blocks, got {len(blocks)}"
    ids = [b["block_id"] for b in blocks]
    assert len(ids) == len(set(ids)), "block_id must be unique"
    pref_blocks = [b for b in blocks if b["severity"] == "PREFERENCE"]
    assert len(pref_blocks) >= 35
    # 每个标签都要有小标签文字、分组、关键词，并且是短标签（<=12 字）
    for b in blocks:
        assert b["label"] and len(b["label"]) <= 14, b["block_id"]
        assert b["category"] and b["tags"], b["block_id"]
        assert b["enforcement"] in {"PREFERENCE_SOLVER", "SOLVER_CONSTRAINT", "REVIEW_PARTIAL"}
        assert b["description"]
    # 每个 pref 块都映射到 PREF_EFFECTS 与前端可配置动作
    for b in pref_blocks:
        cap = action_capability(b["action"])
        assert cap["effect"] in PREF_EFFECTS
        assert cap["frontend_configurable"] is True
        assert cap["effect"] in PREF_TAG_LABELS or cap["effect"] in {
            "pref_dense_packing", "pref_heavy_at_bottom", "pref_fragile_on_top",
            "pref_group_together", "pref_wall_hugging", "pref_weight_balance",
            "pref_low_handling"}
    # 重点示例标签存在
    labels = {b["label"] for b in blocks}
    assert {"贴紧一侧排布", "大体积重货在下", "重货不置顶", "满铺地坪优先"}.issubset(labels)
    for effect in PREF_EFFECTS:
        assert effect in PREF_TAG_LABELS, effect


def test_compile_all_generic_pref_tags_emits_active_preferences():
    ids = [b.block_id for b in RULE_BLOCKS if b.action.startswith("prefer_")]
    comp = _compile(ids)
    prefs = preference_rules_from_compile(comp)
    assert len(prefs) == len(ids)
    assert len(comp["active_rule_ids"]) == len(ids)
    assert not comp["unsupported_rule_ids"]
    effects = {p["effect"] for p in prefs}
    assert {"pref_one_side", "pref_big_heavy_low", "pref_heavy_not_top"}.issubset(effects)
    # priority ordering: 大体积重货在下 (70) before 贴紧一侧排布 (62)
    by_effect = {p["effect"]: p["priority"] for p in prefs}
    assert by_effect["pref_big_heavy_low"] > by_effect["pref_one_side"]


def test_selected_tags_compile_into_combo_preference_rules():
    comp = _compile(["one_side", "big_heavy_low", "door_clear", "hard_height_2250"])
    prefs = preference_rules_from_compile(comp)
    assert {p["effect"] for p in prefs} == {"pref_one_side", "pref_big_heavy_low", "pref_door_clear"}
    assert comp["validator_constraints"]["hard_height_limit_mm"] == 2250.0


# ------------------------------------------------------- geometric semantics
def test_one_side_prefers_narrow_band_over_spread():
    tight = [Placement3D("A", 0, 0, 0, 1000, 800, 600, False),
             Placement3D("B", 1000, 0, 0, 1000, 800, 600, False)]
    spread = [Placement3D("A", 0, 0, 0, 1000, 800, 600, False),
              Placement3D("B", 1000, 1500, 0, 1000, 800, 600, False)]
    c_tight, d_tight = _cost("pref_one_side", tight)
    c_spread, _ = _cost("pref_one_side", spread)
    assert c_tight < c_spread
    assert d_tight[0]["neutral"] is False
    assert d_tight[0]["evidence"]["band_span_mm"] == pytest.approx(800.0)


def test_big_heavy_low_prefers_heavy_large_at_bottom():
    rows = {"BIG": {"gross_weight_kg": 900.0}, "SMALL": {"gross_weight_kg": 50.0}}
    good = [Placement3D("BIG", 0, 0, 0, 1200, 1000, 900, False),
            Placement3D("SMALL", 1200, 0, 0, 500, 500, 400, False)]
    bad = [Placement3D("SMALL", 0, 0, 0, 500, 500, 400, False),
           Placement3D("BIG", 0, 0, 400, 1200, 1000, 900, False)]
    c_good, _ = _cost("pref_big_heavy_low", good, rows)
    c_bad, _ = _cost("pref_big_heavy_low", bad, rows)
    assert c_good < c_bad
    c_none, d_none = _cost("pref_big_heavy_low", good, {})
    assert c_none == 0.5 and d_none[0]["neutral"] is True
    assert d_none[0]["evidence"]["reason"] == "NO_MASS_EVIDENCE"


def test_heavy_not_top_and_floor_first():
    rows = {"H1": {"gross_weight_kg": 800.0}, "H2": {"gross_weight_kg": 700.0},
            "L1": {"gross_weight_kg": 50.0}}
    low = [Placement3D("H1", 0, 0, 0, 1000, 800, 600, False, tier=0),
           Placement3D("H2", 1000, 0, 0, 1000, 800, 600, False, tier=0),
           Placement3D("L1", 0, 0, 600, 1000, 800, 500, False, tier=1)]
    high = [Placement3D("L1", 0, 0, 0, 1000, 800, 500, False, tier=0),
            Placement3D("H1", 1000, 0, 0, 1000, 800, 600, False, tier=0),
            Placement3D("H2", 1000, 0, 600, 1000, 800, 600, False, tier=1)]
    c_low, _ = _cost("pref_heavy_not_top", low, rows)
    c_high, _ = _cost("pref_heavy_not_top", high, rows)
    assert c_low < c_high
    # 地坪优先：满铺地坪候选优于仅占一角的候选
    m_full = {"floor_utilization": 0.9, "volume_utilization": 0.4}
    m_sparse = {"floor_utilization": 0.3, "volume_utilization": 0.1}
    assert _cost("pref_floor_first", low, rows, **m_full)[0] < \
        _cost("pref_floor_first", low, rows, **m_sparse)[0]


def test_door_clear_penalises_cargo_in_door_zone():
    away = [Placement3D("A", 0, 0, 0, 1000, 800, 600, False)]
    near = [Placement3D("A", 5000, 0, 0, 1000, 800, 600, False)]
    c_away, _ = _cost("pref_door_clear", away)
    c_near, _ = _cost("pref_door_clear", near)
    assert c_away == pytest.approx(0.0)
    assert c_near > 0.3


def test_light_on_top_detects_heavy_over_light_stack():
    rows = {"HEAVY": {"gross_weight_kg": 500.0}, "LIGHT": {"gross_weight_kg": 50.0}}
    good = [Placement3D("HEAVY", 0, 0, 0, 1000, 1000, 500, False, tier=0),
            Placement3D("LIGHT", 0, 0, 500, 1000, 1000, 400, False, tier=0)]
    bad = [Placement3D("LIGHT", 0, 0, 0, 1000, 1000, 400, False, tier=0),
           Placement3D("HEAVY", 0, 0, 400, 1000, 1000, 500, False, tier=0)]
    c_good, _ = _cost("pref_light_on_top", good, rows)
    c_bad, _ = _cost("pref_light_on_top", bad, rows)
    assert c_good == pytest.approx(0.0)
    assert c_bad == pytest.approx(1.0)


def test_no_press_fragile_and_same_size_tower_and_supported_full():
    rows = {"F": {"fragile": True}, "S": {"fragile": False}}
    # F 上方压了 S -> 被压比例 1
    pressed = [Placement3D("F", 0, 0, 0, 1000, 1000, 500, False, tier=0),
               Placement3D("S", 0, 0, 500, 1000, 1000, 500, False, tier=0)]
    clear = [Placement3D("F", 0, 0, 0, 1000, 1000, 500, False, tier=0),
             Placement3D("S", 1000, 0, 0, 1000, 1000, 500, False, tier=0)]
    assert _cost("pref_no_press_fragile", pressed, rows)[0] == pytest.approx(1.0)
    assert _cost("pref_no_press_fragile", clear, rows)[0] == pytest.approx(0.0)
    assert _cost("pref_no_press_fragile", clear, {})[1][0]["neutral"] is True

    # 同尺寸叠放：上下同长宽 0；上层更长宽 1
    same = [Placement3D("F", 0, 0, 0, 1000, 800, 400, False, tier=0),
            Placement3D("S", 0, 0, 400, 1000, 800, 400, False, tier=0)]
    diff = [Placement3D("F", 0, 0, 0, 1000, 800, 400, False, tier=0),
            Placement3D("S", 0, 0, 400, 1400, 1200, 400, False, tier=0)]
    assert _cost("pref_same_size_tower", same)[0] == pytest.approx(0.0)
    assert _cost("pref_same_size_tower", diff)[0] == pytest.approx(1.0)

    # 满支撑：上层完全落在下层顶面 0；只搭边 1
    full = [Placement3D("F", 0, 0, 0, 1000, 1000, 500, False, tier=0),
            Placement3D("S", 100, 100, 500, 500, 500, 400, False, tier=0)]
    edge = [Placement3D("F", 0, 0, 0, 1000, 1000, 500, False, tier=0),
            Placement3D("S", 900, 0, 500, 800, 800, 400, False, tier=0)]
    assert _cost("pref_supported_full", full)[0] == pytest.approx(0.0)
    assert _cost("pref_supported_full", edge)[0] > 0.5


def test_balance_and_channel_and_priority_preferences():
    rows_w = {"A": {"gross_weight_kg": 400.0}, "B": {"gross_weight_kg": 400.0}}
    left = [Placement3D("A", 2000, 0, 0, 1000, 800, 600, False),
            Placement3D("B", 3000, 0, 0, 1000, 800, 600, False)]
    centered = [Placement3D("A", 2000, 775, 0, 1000, 800, 600, False),
                Placement3D("B", 3000, 775, 0, 1000, 800, 600, False)]
    assert _cost("pref_lateral_balance", centered, rows_w)[0] < \
        _cost("pref_lateral_balance", left, rows_w)[0]
    assert _cost("pref_lateral_balance", centered, {})[0] == 0.5

    # 中央通道：把货放在中部比放在两侧更贵
    on_side = [Placement3D("A", 0, 0, 0, 1000, 600, 600, False)]
    on_mid = [Placement3D("A", 0, 900, 0, 1000, 600, 600, False)]
    assert _cost("pref_center_channel", on_side)[0] < _cost("pref_center_channel", on_mid)[0]

    # 优先货靠门：priority 高的放门口更优；无 priority 字段保持中性
    rows_p = {"P1": {"priority": 1}, "P2": {"priority": 5}}
    good = [Placement3D("P1", 0, 0, 0, 1000, 800, 600, False),
            Placement3D("P2", 5000, 0, 0, 1000, 800, 600, False)]
    bad = [Placement3D("P1", 5000, 0, 0, 1000, 800, 600, False),
           Placement3D("P2", 0, 0, 0, 1000, 800, 600, False)]
    assert _cost("pref_priority_door", good, rows_p)[0] < _cost("pref_priority_door", bad, rows_p)[0]
    assert _cost("pref_priority_door", good, {})[0] == 0.5


def test_every_new_effect_returns_bounded_deterministic_cost():
    rows = {"A": {"gross_weight_kg": 300.0, "fragile": True, "category": "X", "priority": 2},
            "B": {"gross_weight_kg": 120.0, "fragile": False, "category": "X", "priority": 1}}
    placements = [
        Placement3D("A", 0, 0, 0, 1200, 900, 700, False, tier=0),
        Placement3D("B", 1200, 0, 0, 800, 600, 500, False, tier=0),
        Placement3D("B", 1200, 700, 0, 800, 600, 500, False, tier=0),
    ]
    for effect in sorted(PREF_EFFECTS):
        c1, d1 = preference_cost(_cand(placements), _pref(effect), rows, PROFILE)
        c2, d2 = preference_cost(_cand(placements), _pref(effect), rows, PROFILE)
        assert 0.0 <= c1 <= 1.0, effect
        assert c1 == c2, effect
        assert d1[0]["effect"] == effect
        if d1[0]["neutral"]:
            assert d1[0]["cost"] is None
        else:
            assert d1[0]["cost"] is not None


# --------------------------------------------------------------- into solver
def test_hybrid_solver_ranks_with_new_generic_tags():
    from experiments.hybrid.datasets import builtin_datasets
    from experiments.hybrid.orchestrator import solve_hybrid

    ds = builtin_datasets(("mixed_stackable",))["mixed_stackable"]
    comp = _compile(["one_side", "big_heavy_low", "heavy_not_top", "light_on_top"])
    rules = {"ruleset_id": "v6-tags", "solver_options": dict(comp["solver_options"]),
             "validator_constraints": dict(comp["validator_constraints"]),
             "active_rule_ids": list(comp["active_rule_ids"])}
    out = solve_hybrid(ds["packages"], container_code=ds["container_code"],
                       strategy="hybrid_destroy_repair", rules=rules,
                       budget_s=1.0, seed=1)
    pe = out["preference_evidence"]
    active_effects = {r.get("effect") for r in pe.get("active_rules", [])}
    assert {"pref_one_side", "pref_big_heavy_low",
            "pref_heavy_not_top", "pref_light_on_top"}.issubset(active_effects)
    assert out["summary"]["validator_passed"] is True
    assert pe["scope"] == "SELECTION_PREFERENCE_ONLY"
