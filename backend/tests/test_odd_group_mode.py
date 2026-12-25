"""三件垛 / 落单消化选项（odd_group_mode）的专项回归。

红线：默认 pair_only 必须保持历史行为；triple_first 只允许在既有客户规则下
构造合法三层垛，不放宽 exact=2 / P 系列 / 层数上限 / 堆高硬顶。
"""
from __future__ import annotations

from app.services.simple_packing.full_load.combos import (
    ODD_GROUP_MODES, build_groups,
)
from app.services.simple_packing.full_load.rules import ParsedCargo


def _cargo(cid: str, l: float, w: float, h: float, mass: float,
           *, name: str | None = None, exact: int | None = None) -> ParsedCargo:
    return ParsedCargo(
        cargo_id=cid, source_ref={"sheet": "S", "row": 1},
        category=cid.split("-")[0], length_mm=l, width_mm=w, height_mm=h,
        weight_kg=mass, name=name or cid,
        exact_stack_layers=exact,
    )


def _profile() -> dict:
    return {
        "defaults": {
            "stack_compatibility": {
                "A": {"min_layers": 2, "max_layers": 4, "allowed_with": ["A"]},
            },
            "stacking_policy": {"mass_inversion_tolerance_pct": 5,
                                "oversize_base_area_ratio": 1.15},
            "hard_height_limit_mm": 2150,
        },
        "rules": [],
    }


def test_default_mode_is_pair_only():
    assert ODD_GROUP_MODES[0] == "pair_only"
    cargos = [_cargo("A-1", 1000, 1000, 500, 100),
              _cargo("A-2", 1000, 1000, 500, 100),
              _cargo("A-3", 1000, 1000, 500, 100)]
    g = build_groups(cargos, _profile())
    assert g["odd_group_mode"] == "pair_only"
    assert all(len(x["members"]) <= 2 for x in g["groups"])
    assert g["absorbed_singles"] == []


def test_triple_first_builds_a_real_three_layer_stack():
    # 底面递减 1200/1000/900，重量递减 400/300/200，总高 500*3=1500 <= 2150。
    cargos = [_cargo("A-1", 1200, 1200, 500, 400),
              _cargo("A-2", 1000, 1000, 500, 300),
              _cargo("A-3", 900, 900, 500, 200)]
    g = build_groups(cargos, _profile(), odd_group_mode="triple_first")
    triples = [x for x in g["group_objects"] if len(x.members) == 3]
    assert len(triples) == 1
    assert triples[0].verification == "TRIPLE_STRUCTURE_PASS"
    assert [m.layer for m in triples[0].members] == [0, 1, 2]
    assert round(triples[0].height_mm) == 1500


def test_triple_first_never_breaks_exact_two_layers():
    # exact=2 来自客户规则（真实链路如此，不是 cargo 字段），不得被塞进三层垛。
    cargos = [_cargo("A-1", 1200, 1200, 500, 400),
              _cargo("A-2", 1000, 1000, 500, 300),
              _cargo("A-3", 900, 900, 500, 200)]
    prof = _profile()
    prof["rules"] = [{
        "rule_id": "EXACT_TWO", "priority": 300,
        "conditions": {"field": "case_id", "op": "starts_with", "value": "A"},
        "actions": [{"action": "set_exact_layers", "value": 2}],
    }]
    g = build_groups(cargos, prof, odd_group_mode="triple_first")
    assert all(len(x["members"]) <= 2 for x in g["groups"])


def test_triple_first_respects_height_cap():
    # 800*3=2400 > 2150，不得成三层垛。
    cargos = [_cargo("A-1", 1200, 1200, 800, 400),
              _cargo("A-2", 1000, 1000, 800, 300),
              _cargo("A-3", 900, 900, 800, 200)]
    g = build_groups(cargos, _profile(), odd_group_mode="triple_first")
    assert all(len(x["members"]) <= 2 for x in g["groups"])


def test_triple_first_absorbs_lonely_without_duplicate():
    # 5 件：前 4 件两两成对，第 5 件为奇数落单，可贴到已有垛顶。
    cargos = [_cargo("A-1", 1200, 1200, 500, 100),
              _cargo("A-2", 1000, 1000, 500, 90),
              _cargo("A-3", 1200, 1200, 500, 100),
              _cargo("A-4", 1000, 1000, 500, 90),
              _cargo("A-5", 800, 800, 500, 80)]
    g = build_groups(cargos, _profile(), odd_group_mode="triple_first")
    ids = [m.cargo_id for grp in g["group_objects"] for m in grp.members]
    assert len(ids) == len(set(ids)), "消化后不得有重复件（XY-23-2 类假件）"
    assert set(ids) == {c.cargo_id for c in cargos}, "不得丢件"
