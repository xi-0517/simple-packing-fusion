"""配对阶段（示例人工分组）。

配对与上下层是两件事，本组测试把它们分开锁：

1. 默认 ``mass_first`` 时，历史结果一字不改。
2. ``id_adjacent`` 只决定"哪几件同垛"，编号按自然序（ZY-2 在 ZY-10 前）。
3. 编号相邻但底面相差过大时不硬配，交给底面阶段。
4. 上下方向一律由物理判据决定，包括"大底轻件在下"这种必须放行并标记的情况。
5. 物理不成立时整组退回，不产生非法垛。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.services.loading import n_layer as NL
from app.services.loading.manifest import CargoPackage

BACKEND = Path(__file__).resolve().parents[1]
DEFAULTS = json.loads(
    (BACKEND / "app/resources/sample_customer_profile.json").read_text(encoding="utf-8")
)["defaults"]
PREFIXES = tuple(DEFAULTS["group_prefixes"])
COMPAT = DEFAULTS["stack_compatibility"]
HEIGHT = 2150.0


def config(**overrides) -> NL.LayerConfig:
    base = {"hard_height_limit_mm": HEIGHT, "stack_compatibility": COMPAT,
            "group_prefixes": PREFIXES}
    base.update(overrides)
    return NL.LayerConfig(**base)


def pkg(cargo_id, length, width, height, mass) -> CargoPackage:
    return CargoPackage(
        cargo_id=cargo_id, description=cargo_id, package_type="铁筐", quantity=1,
        package_count=1, length_mm=length, width_mm=width, height_mm=height,
        gross_weight_kg=mass, net_weight_kg=None, can_rotate_90=True,
        stackable=True, stackable_known=True, case_id=cargo_id)


def groups(stacks) -> list[str]:
    return [" + ".join(m.package.cargo_id for m in s.members) for s in stacks]


# ------------------------------------------------------------ 默认值 = 历史
def test_defaults_keep_the_historical_pairing():
    cfg = NL.LayerConfig(stack_compatibility=COMPAT, group_prefixes=PREFIXES,
                         hard_height_limit_mm=HEIGHT)
    assert cfg.pairing_mode == "mass_first"
    assert cfg.pairing_footprint_ratio == 1.5


def test_switching_the_mode_off_is_the_default_not_an_opt_in():
    """同一批货：默认口径不按编号，id_adjacent 才按编号。"""
    packages = [pkg(f"ZY-{i}", 900, 900, 800, 500) for i in range(1, 5)]
    historical, _ = NL.build_stacks(packages, config())
    paired, _ = NL.build_stacks(packages, config(pairing_mode="id_adjacent"))
    # Same totals either way: pairing decides membership, not how many fit.
    assert sum(s.layers for s in historical) == sum(s.layers for s in paired) == 4


# ------------------------------------------------------------ 自然编号
def test_ids_are_read_as_numbers_not_strings():
    assert NL._natural_key("ZY-2") < NL._natural_key("ZY-10")
    assert NL._natural_key("LS-9") < NL._natural_key("LS-10")
    # Different prefixes keep their own buckets: LS never sorts with ZY.
    assert NL._natural_key("LS-1") < NL._natural_key("ZY-1")


def test_adjacent_ids_become_one_stack():
    packages = [pkg(f"ZY-{i}", 900, 900, 800, 500) for i in range(1, 5)]
    stacks, blocked = NL.build_stacks(packages, config(pairing_mode="id_adjacent"))
    assert not blocked
    assert sorted(groups(stacks)) == ["ZY-1 + ZY-2", "ZY-3 + ZY-4"]


def test_string_order_would_have_split_the_fourth_pair():
    """10 件同规格时，字符串序会把 ZY-10 排到第二位，配对随之错位。"""
    packages = [pkg(f"ZY-{i}", 900, 900, 800, 500) for i in range(1, 11)]
    stacks, _ = NL.build_stacks(packages, config(pairing_mode="id_adjacent"))
    produced = set(groups(stacks))
    assert "ZY-1 + ZY-2" in produced
    assert "ZY-9 + ZY-10" in produced
    assert "ZY-1 + ZY-10" not in produced


# ------------------------------------------------------------ 底面差距
def test_a_wide_base_gap_stops_the_id_rule_from_applying():
    """编号相邻但底面积相差 4 倍：编号规则不适用，交回底面阶段。"""
    cfg = config(pairing_mode="id_adjacent", pairing_footprint_ratio=1.5)
    packages = [pkg("ZY-1", 600, 600, 800, 500), pkg("ZY-2", 1200, 1200, 800, 500)]
    _stacks, _leftover, notes = NL._pair_by_id(
        packages, cfg, cfg.prefixes(), cfg.policies(), HEIGHT)
    assert notes.get("ZY-2") == "PAIR_FOOTPRINT_GAP"


def test_a_close_base_gap_lets_the_id_rule_apply():
    cfg = config(pairing_mode="id_adjacent", pairing_footprint_ratio=1.5)
    packages = [pkg("ZY-1", 900, 900, 800, 500), pkg("ZY-2", 900, 1050, 700, 500)]
    stacks, leftover, notes = NL._pair_by_id(
        packages, cfg, cfg.prefixes(), cfg.policies(), HEIGHT)
    assert not leftover
    # ZY-1 cannot sit on ZY-2's 900x900 base, so ZY-2 must be the one underneath.
    assert groups(stacks) == ["ZY-2 + ZY-1"]
    assert not notes


# ------------------------------------------------------------ 上下由物理定
def test_the_heavier_piece_goes_underneath_even_when_it_is_listed_second():
    packages = [pkg("ZY-1", 900, 900, 650, 400), pkg("ZY-2", 900, 900, 800, 800)]
    stacks, _ = NL.build_stacks(packages, config(pairing_mode="id_adjacent"))
    assert len(stacks) == 1
    assert [m.package.cargo_id for m in stacks[0].members] == ["ZY-2", "ZY-1"]


def test_a_large_light_base_may_go_underneath_a_smaller_heavy_piece_and_is_flagged():
    """1120x1060 放不进 1260x1120：只能大底在下，且必须标记放行。"""
    cfg = config(pairing_mode="id_adjacent", mass_inversion_tolerance_pct=5,
                 oversize_base_area_ratio=1.15)
    packages = [pkg("ZY-1", 1260, 1120, 820, 611), pkg("ZY-2", 1120, 1060, 660, 921)]
    stacks, _ = NL.build_stacks(packages, cfg)
    assert len(stacks) == 1
    bottom, top = stacks[0].members[0], stacks[0].members[-1]
    assert bottom.package.cargo_id == "ZY-1"
    assert top.package.cargo_id == "ZY-2"
    assert top.review_flag == "OVERSIZE_BASE_OVERRIDE"


def test_without_the_allowance_the_pair_is_refused_not_squeezed_in():
    """关掉底面覆压后同一对不成立：两件都进 blocked，而不是被硬塞成一垛。"""
    cfg = config(pairing_mode="id_adjacent", mass_inversion_tolerance_pct=0,
                 oversize_base_area_ratio=None)
    packages = [pkg("ZY-1", 1260, 1120, 820, 611), pkg("ZY-2", 1120, 1060, 660, 921)]
    stacks, blocked = NL.build_stacks(packages, cfg)
    assert stacks == []
    assert set(blocked) == {"ZY-1", "ZY-2"}
    assert all(code.startswith("EXACT_LAYERS_UNMET") for code in blocked.values())


def test_a_pair_that_cannot_be_placed_at_all_is_handed_back():
    """两件叠起来 2400 mm 超过 2150 硬限，配对不成立。"""
    cfg = config(pairing_mode="id_adjacent", mass_inversion_tolerance_pct=5,
                 oversize_base_area_ratio=1.15)
    packages = [pkg("ZY-1", 900, 900, 1200, 500), pkg("ZY-2", 900, 900, 1200, 500)]
    _stacks, leftover, notes = NL._pair_by_id(
        packages, cfg, cfg.prefixes(), cfg.policies(), HEIGHT)
    assert len(leftover) == 2
    # The note is filed against the piece whose addition was refused.
    assert notes.get("ZY-2") == "PAIR_PHYSICS_REFUSED"


# ------------------------------------------------------------ 单层品类不参与
def test_single_layer_groups_are_left_to_their_own_rule():
    """target_layers=1 时任何品类都组不成多层的垛，配对阶段必须不插手。"""
    packages = [pkg("ZY-1", 900, 900, 800, 500), pkg("ZY-2", 900, 900, 800, 500)]
    cfg = config(pairing_mode="id_adjacent", target_layers=1)
    stacks, leftover, _notes = NL._pair_by_id(
        packages, cfg, cfg.prefixes(), cfg.policies(), HEIGHT)
    assert not stacks
    assert len(leftover) == 2


# ------------------------------------------------------------ 参数校验
@pytest.mark.parametrize("overrides", [
    {"pairing_mode": "greedy"},
    {"pairing_footprint_ratio": 0.5},
    {"pairing_footprint_ratio": 20.0},
])
def test_invalid_pairing_parameters_are_rejected(overrides):
    with pytest.raises(ValueError):
        NL.LayerConfig(stack_compatibility=COMPAT, group_prefixes=PREFIXES,
                       **overrides).validate()
