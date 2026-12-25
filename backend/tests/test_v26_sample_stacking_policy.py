"""示例档案里的物理口径开关（由示例人工分组反推）。

四个开关都是「客户声明」，不是引擎常数。本组测试锁三件事：

1. 默认值必须等于历史行为——任何没有声明这些键的客户，结果不许变。
2. 每个开关只放开它说的那一件事，放开后仍受其余检查约束。
3. 底面覆压是**有标记**的放行，不是静默通过。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.services.loading import n_layer as NL
from app.services.loading.container_specs import get_profile
from app.services.loading.manifest import CargoPackage
from app.services.loading.multi_container import _stacking_policy_options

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


def pkg(cargo_id, length, width, height, mass, **extra) -> CargoPackage:
    return CargoPackage(
        cargo_id=cargo_id, description=cargo_id, package_type="铁筐", quantity=1,
        package_count=1, length_mm=length, width_mm=width, height_mm=height,
        gross_weight_kg=mass, net_weight_kg=None, can_rotate_90=True,
        stackable=True, stackable_known=True, case_id=cargo_id, **extra)


def can_stack(bottom: CargoPackage, top: CargoPackage, cfg: NL.LayerConfig):
    stack = NL._single(bottom, HEIGHT, True)
    return NL._can_stack_on(stack, top, cfg, list(cfg.prefixes()), cfg.policies(),
                            HEIGHT)


# ------------------------------------------------------------ 默认值=历史行为
def test_defaults_reproduce_historical_strictness():
    cfg = NL.LayerConfig(stack_compatibility=COMPAT, group_prefixes=PREFIXES,
                         hard_height_limit_mm=HEIGHT)
    assert cfg.mass_inversion_tolerance_pct == 0.0
    assert cfg.enforce_volume_monotonic is True
    assert cfg.oversize_base_area_ratio is None
    assert cfg.stack_fill_strategy == "even"


def test_two_percent_inversion_is_refused_by_default():
    """历史行为：倒挂 2% 也拒。这是本次改动要打破的那条，先锁住它。"""
    ok, reason = can_stack(pkg("ZZ-9", 950, 850, 550, 588.0),
                           pkg("ZZ-7", 650, 650, 580, 600.0),
                           config())
    assert ok is False
    assert reason == "HEAVIER_ABOVE"


def test_larger_volume_above_is_refused_by_default():
    ok, reason = can_stack(pkg("ZY-12", 1050, 900, 650, 739.0),
                           pkg("ZY-11", 900, 900, 860, 410.8),
                           config())
    assert ok is False
    assert reason == "LARGER_ABOVE"


# ---------------------------------------------------------------- 重量倒挂容差
def test_tolerance_allows_small_inversion():
    ok, reason = can_stack(pkg("ZZ-9", 950, 850, 550, 588.0),
                           pkg("ZZ-7", 650, 650, 580, 600.0),
                           config(mass_inversion_tolerance_pct=5))
    assert ok is True, reason
    # 容差内是普通叠放，不该被标成需要人工复核的覆压放行
    assert reason == "OK"


def test_tolerance_still_refuses_a_large_inversion():
    ok, reason = can_stack(pkg("BIG", 1200, 1000, 400, 400.0),
                           pkg("HEAVY", 900, 800, 500, 700.0),
                           config(mass_inversion_tolerance_pct=5))
    assert ok is False
    assert reason == "HEAVIER_ABOVE"


# ---------------------------------------------------------------- 体积单调
def test_volume_monotonic_can_be_switched_off():
    cfg = config(enforce_volume_monotonic=False)
    ok, reason = can_stack(pkg("ZY-12", 1050, 900, 650, 739.0),
                           pkg("ZY-11", 900, 900, 860, 410.8), cfg)
    assert ok is True, reason
    # 支撑仍由 100% 底面覆盖保证：上层底面 900x900 落在 1050x900 内
    assert reason == "OK"


def test_switching_volume_off_does_not_allow_an_unsupported_overhang():
    """关掉体积单调不等于放松支撑：上层底面超出下层时叠不起来。"""
    bottom = pkg("SMALL", 800, 800, 600, 500.0)
    top = pkg("WIDE", 1000, 900, 400, 100.0)
    stacks, _blocked = NL.build_stacks(
        [bottom, top], config(enforce_volume_monotonic=False))
    assert all(s.layers == 1 for s in stacks), [s.cargo_ids() for s in stacks]


# ---------------------------------------------------------------- 底面覆压
def test_oversize_base_allows_heavy_piece_and_flags_it():
    cfg = config(oversize_base_area_ratio=1.15, enforce_volume_monotonic=False)
    ok, reason = can_stack(pkg("ZZ-8", 1260, 1120, 820, 580.0),
                           pkg("LS-7", 1120, 1060, 660, 890.0), cfg)
    assert ok is True
    assert reason == "OVERSIZE_BASE_OVERRIDE"


def test_oversize_base_needs_the_declared_area_ratio():
    """底面不够大就不要放行：1.15 不能被解释成「随便多大都行」。"""
    cfg = config(oversize_base_area_ratio=1.15)
    # 面积比只有 1.0，重量倒挂 20%
    ok, reason = can_stack(pkg("A", 900, 900, 500, 500.0),
                           pkg("B", 900, 900, 500, 600.0), cfg)
    assert ok is False
    assert reason == "HEAVIER_ABOVE"


def test_oversize_override_is_written_into_placement_warnings():
    """放行必须留下痕迹，报告里要能看到这一层承压未确认。"""
    packages = [pkg("ZZ-8", 1260, 1120, 820, 580.0), pkg("LS-7", 1120, 1060, 660, 890.0)]
    cfg = config(oversize_base_area_ratio=1.15, enforce_volume_monotonic=False)
    stacks, _blocked = NL.build_stacks(packages, cfg)
    assert len(stacks) == 1
    assert [m.review_flag for m in stacks[0].members] == ["", "OVERSIZE_BASE_OVERRIDE"]


# ---------------------------------------------------------------- 分垛策略
def seven_ls_and_one_base():
    """7 个同规格 LS 筐 + 一个底面更大的 ZZ 筐。真实单子里的典型形状。"""
    packages = [pkg(f"LS-{i}", 1120, 1060, 660, 890) for i in range(1, 8)]
    packages.append(pkg("ZZ-8", 1260, 1120, 820, 580.0))
    return packages


def test_even_spreading_creates_four_floor_positions():
    """平均分配 3+2+2，落单件无从产生，底面最大的那个筐只能自己占一块。"""
    stacks, _ = NL.build_stacks(seven_ls_and_one_base(), config(stack_fill_strategy="even"))
    ls_layers = sorted((s.layers for s in stacks
                        if any(c.startswith("LS") for c in s.cargo_ids())), reverse=True)
    assert ls_layers == [3, 2, 2]
    assert any(s.layers == 1 and s.cargo_ids() == ["ZZ-8"] for s in stacks)


def test_fill_first_puts_the_remainder_on_the_largest_base():
    """先填满 3+3，余下的 LS-7 贴到最大底面的 ZZ-8 上，总共少占一块地板。"""
    cfg = config(stack_fill_strategy="fill_first", oversize_base_area_ratio=1.15,
                 enforce_volume_monotonic=False)
    stacks, blocked = NL.build_stacks(seven_ls_and_one_base(), cfg)
    assert blocked == {}
    layers = sorted((s.layers for s in stacks), reverse=True)
    assert layers == [3, 3, 2]
    joined = [s.cargo_ids() for s in stacks if s.layers == 2]
    assert joined == [["ZZ-8", "LS-7"]]


def test_lone_piece_is_refused_when_no_base_can_take_it():
    """没有跨组去处时，先填满就必须退回平均分配，而不是把落单件丢掉。"""
    packages = [pkg(f"LS-{i}", 1120, 1060, 660, 890) for i in range(1, 8)]
    _stacks, blocked = NL.build_stacks(packages, config(stack_fill_strategy="fill_first"))
    assert "LS-7" in blocked
    assert blocked["LS-7"].startswith("MIN_LAYERS_UNMET")


# ---------------------------------------------------------------- 配置入口
def test_policy_block_travels_from_the_customer_file():
    policy = DEFAULTS["stacking_policy"]
    assert _stacking_policy_options(DEFAULTS) == {
        "mass_inversion_tolerance_pct": policy["mass_inversion_tolerance_pct"],
        "enforce_volume_monotonic": policy["enforce_volume_monotonic"],
        "oversize_base_area_ratio": policy["oversize_base_area_ratio"],
        "stack_fill_strategy": policy["stack_fill_strategy"],
    }


def test_a_profile_without_the_block_reads_as_strict():
    assert _stacking_policy_options({}) == {}


@pytest.mark.parametrize("overrides", [
    {"mass_inversion_tolerance_pct": -1},
    {"mass_inversion_tolerance_pct": 101},
    {"oversize_base_area_ratio": 0.9},
    {"stack_fill_strategy": "greedy"},
])
def test_invalid_policy_values_are_rejected(overrides):
    cfg = NL.LayerConfig(stack_compatibility=COMPAT, group_prefixes=PREFIXES, **overrides)
    with pytest.raises(ValueError):
        cfg.validate()
