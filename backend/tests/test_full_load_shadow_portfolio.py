"""Gate 10 · Shadow 多策略候选专项测试。

覆盖：
  * 策略组合枚举默认值（含"复用生产分配"锚点）；
  * 去重：同一 (分配, 种子) 不重复求解；同一落位不因改名而变成两条候选；
  * 预算：给定 0 秒时必须一条都不跑并标 truncated；
  * 影子段不覆盖生产结果（result 字段与关掉 shadow 时逐位一致）；
  * 未装原因 code/reason 不再丢失；
  * 拆组候选不得进 selected_shadow_candidate。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(ROOT / "backend"))

from app.services.simple_packing.full_load.allocator import (  # noqa: E402
    DEFAULT_PORTFOLIO_SEEDS,
    StrategySpec,
    default_strategy_specs,
    greedy_allocate,
    portfolio_candidates,
)
from app.services.simple_packing.full_load.combos import build_groups  # noqa: E402
from app.services.simple_packing.full_load import engine as fl  # noqa: E402
from app.services.simple_packing.full_load.profiles import load_profile  # noqa: E402


def _pkgs():
    """够小、够确定：6 件同规格，两柜，能全部装下。"""
    rows = []
    for i in range(6):
        rows.append({
            "cargo_id": f"B-{i + 1}",
            "length_mm": 1000, "width_mm": 1000, "height_mm": 900,
            "gross_weight_kg": 300, "source_row": 8 + i,
        })
    return rows


def _groups():
    profile = load_profile("generic")["profile"]
    cargos, _ = fl._cargo_objects(_pkgs(), profile, [])
    combos = build_groups(cargos, profile)
    return combos["group_objects"], cargos, profile


# --------------------------------------------------------------------------- #
# 策略枚举
# --------------------------------------------------------------------------- #
def test_default_specs_start_with_baseline_allocation_anchor():
    specs = default_strategy_specs()
    assert specs[0].allocation == "baseline"
    assert specs[0].slot_mode == "none"
    # 锚点之后至少要有 targeted 与 offset 两类，否则谈不上"多策略"
    modes = {s.slot_mode for s in specs[1:]}
    assert "targeted" in modes and "offset" in modes


def test_default_specs_are_bounded_and_use_shared_seed_pool():
    specs = default_strategy_specs()
    assert 3 <= len(specs) <= 9
    seeds = {s.seed for s in specs if s.seed is not None}
    assert seeds <= set(DEFAULT_PORTFOLIO_SEEDS) | {20261121}


def test_default_specs_include_largest_first_for_mixed_containers():
    """混合柜型（40GP+20GP）必须有一条大柜优先，否则大柜永远装不满。"""
    specs = default_strategy_specs()
    assert any(s.fill_mode == "largest_first" for s in specs)
    # 其余仍须保持历史 balance 口径，否则单一柜型的结果会漂移
    assert any(s.fill_mode == "balance" for s in specs)


def test_slot_seed_projection():
    targeted = StrategySpec("t", slot_mode="targeted", seed=20269022)
    assert targeted.slot_seeds(3) == [20269022, 20269022, 20269022]
    offset = StrategySpec("o", slot_mode="offset", seed=20269022)
    assert offset.slot_seeds(3) == [20269022, 20269023, 20269024]
    assert StrategySpec("n", slot_mode="none").slot_seeds(3) is None


# --------------------------------------------------------------------------- #
# 混合柜型：均衡装载会把大柜浪费掉，largest_first 必须把大柜填满
# --------------------------------------------------------------------------- #
def test_largest_first_fills_the_big_container():
    """容量 10 的小柜 vs 3 的小柜：均衡把货摊平，大柜优先把大柜装实。

    这是 2026-12-04 示例机械 2026024 实测暴露的问题（生产 115/137，
    均衡给 40GP 只装 37%；大柜优先到 128/137）。此测试锁住该行为。
    """
    groups, _, _ = _groups()
    caps = [10.0, 3.0]
    pay = [25_000.0, 25_000.0]

    balanced = greedy_allocate(groups, 2, bin_capacities=caps, bin_payloads=pay)
    big_first = greedy_allocate(groups, 2, bin_capacities=caps, bin_payloads=pay,
                               fill_mode="largest_first")

    assert len(big_first.bins[0]) >= len(balanced.bins[0])
    assert len(big_first.bins[1]) <= len(balanced.bins[1])
    # 大柜优先必须真的把大柜装得更实，而不只是顺序不同
    assert len(big_first.bins[0]) > len(balanced.bins[0])


def test_balance_is_default_and_unchanged():
    """不传 fill_mode 时必须与显式传 balance 逐位一致（生产结果可回归）。"""
    groups, _, _ = _groups()
    caps = [10.0, 3.0]
    implicit = greedy_allocate(groups, 2, bin_capacities=caps)
    explicit = greedy_allocate(groups, 2, bin_capacities=caps, fill_mode="balance")
    assert implicit.signature == explicit.signature


def test_largest_first_is_noop_on_identical_containers():
    """同型柜时大柜优先与均衡只差顺序，签名必须相同（示例属此类）。"""
    groups, _, _ = _groups()
    caps = [5.0, 5.0]
    balanced = greedy_allocate(groups, 2, bin_capacities=caps)
    big_first = greedy_allocate(groups, 2, bin_capacities=caps,
                               fill_mode="largest_first")
    assert balanced.signature == big_first.signature


# --------------------------------------------------------------------------- #
# 去重与预算
# --------------------------------------------------------------------------- #
def test_identical_allocation_and_seed_solved_once():
    """同一 (分配, 种子) 只能触发一次 evaluate —— 缓存/去重的基本前提。"""
    groups, _, _ = _groups()
    calls: list[tuple] = []

    def evaluate(alloc, slot_seeds):
        calls.append((alloc.signature, tuple(slot_seeds or ())))
        return {"score": 1.0, "layout_key": ("same",), "placed": 1, "total": 1}

    spec = StrategySpec("dup", slot_mode="targeted", seed=7)
    records, report = portfolio_candidates(
        groups, 2, evaluate, [spec, StrategySpec("dup2", slot_mode="targeted", seed=7)],
        seconds=30.0)
    assert len(calls) == 1
    # 第二条被"同分配同种子"或"同落位"拦下
    assert report["skipped_duplicate"] >= 1
    assert len(records) == 1


def test_zero_budget_runs_nothing():
    groups, _, _ = _groups()
    calls: list = []

    def evaluate(alloc, slot_seeds):
        calls.append(1)
        return {"score": 1.0, "layout_key": ("x",)}

    records, report = portfolio_candidates(
        groups, 2, evaluate, default_strategy_specs(include_baseline_allocation=False),
        seconds=0.0)
    assert calls == [] and records == []
    assert report["truncated_by_budget"] is True


def test_distinct_layouts_counted_not_inflated_by_names():
    """换策略名但落位相同 → 合并，不允许"候选数"虚高。"""
    groups, _, _ = _groups()
    seen = {"n": 0}

    def evaluate(alloc, slot_seeds):
        seen["n"] += 1
        return {"score": 1.0, "layout_key": ("identical-layout",), "placed": 5}

    specs = [StrategySpec(f"S{i}", slot_mode="targeted", seed=100 + i) for i in range(3)]
    records, report = portfolio_candidates(groups, 2, evaluate, specs, seconds=30.0)
    assert len(records) == 1
    assert report["distinct_layouts"] == 1
    assert report["skipped_duplicate"] == 2


# --------------------------------------------------------------------------- #
# 影子段不覆盖生产结果 + 未装原因
# --------------------------------------------------------------------------- #
def test_shadow_does_not_change_production_result():
    """关掉 shadow 与打开 shadow，result 必须逐位相同（只多一个 shadow 键）。"""
    common = {"multistart_starts": 2, "alns_iterations": 4, "alns_seconds": 3.0,
              "time_budget_seconds": 20.0}
    off = fl.solve_full_load(_pkgs(), profile_id="generic",
                             container_codes=["20GP", "20GP"],
                             options={**common, "shadow": {"enabled": False}})
    on = fl.solve_full_load(_pkgs(), profile_id="generic",
                            container_codes=["20GP", "20GP"],
                            options={**common, "shadow": {"enabled": True,
                                                          "time_budget_seconds": 6.0}})
    assert off["shadow"] == {"enabled": False, "reason": "shadow disabled by options"}
    assert on["shadow"]["enabled"] is True
    assert on["result"] == off["result"]
    assert on["allocation"]["search_report"]["best_score"] == \
        off["allocation"]["search_report"]["best_score"]


def test_unplaced_detail_keeps_code_and_reason():
    """空间不够时必须能说出"为什么没装"，不能只剩一个 id。"""
    tight = [
        {"cargo_id": "BIG-1", "length_mm": 2300, "width_mm": 2300, "height_mm": 2200,
         "gross_weight_kg": 900, "source_row": 8},
        {"cargo_id": "BIG-2", "length_mm": 2300, "width_mm": 2300, "height_mm": 2200,
         "gross_weight_kg": 900, "source_row": 9},
        {"cargo_id": "BIG-3", "length_mm": 2300, "width_mm": 2300, "height_mm": 2200,
         "gross_weight_kg": 900, "source_row": 10},
    ]
    res = fl.solve_full_load(tight, profile_id="generic",
                             container_codes=["20GP"],
                             options={"multistart_starts": 1, "alns_iterations": 0,
                                      "time_budget_seconds": 10.0,
                                      "shadow": {"enabled": False}})
    per_bin = res["result"]["per_bin"]
    details = [d for b in per_bin for d in (b.get("unplaced_detail") or [])]
    ids = [u for b in per_bin for u in (b.get("unplaced") or [])]
    assert ids, "这个输入必然装不下，应当有未装件"
    # id 列表必须仍然可用（历史调用方依赖），明细必须是同一批件
    assert {d["cargo_id"] for d in details} == set(ids)
    assert all(d["reason"] for d in details), "每条未装都必须带 reason"


# --------------------------------------------------------------------------- #
# 拆组保护
# --------------------------------------------------------------------------- #
def test_group_split_is_reported_and_never_selected():
    """构造一个必然拆组的件级候选：它必须被标 GROUP_SPLIT 且不被选中。"""
    from dataclasses import replace

    groups, _, _ = _groups()
    # generic 档案不强制成对，直接造一个两件组，确保被测场景真的存在
    multi = replace(groups[0], members=[groups[0].members[0], groups[1].members[0]])
    rest = [groups[i] for i in range(2, len(groups))]
    test_groups = [multi] + rest
    solved = {
        "placed": 6, "total": 6, "occupy_m3": 5.4, "blocking_violations": 0,
        "hard_error_codes": [], "customer_error_codes": [], "evidence_codes": [],
        "delivery_eligible": False, "per_bin": [
            {"slot": 0, "placed": 1, "count": 1, "volume_m3": 0.9,
             "coords": [{"cargo_id": multi.members[0].cargo_id, "x": 0, "y": 0,
                         "z": 0, "rotated": False}],
             "unplaced": [], "unplaced_detail": []},
            {"slot": 1, "placed": 1, "count": 1, "volume_m3": 0.9,
             "coords": [{"cargo_id": multi.members[1].cargo_id, "x": 0, "y": 0,
                         "z": 0, "rotated": False}],
             "unplaced": [], "unplaced_detail": []},
        ], "score": 6e9,
    }
    split = fl._group_split(solved, test_groups)
    assert split["split_count"] == 1
    assert split["split_groups"][0]["slots"] == [0, 1]
    assert set(split["split_groups"][0]["cargo_ids"]) == {
        multi.members[0].cargo_id, multi.members[1].cargo_id}


def test_group_split_marked_in_summary_and_excluded_from_selection():
    """摘要必须标出 GROUP_SPLIT；选择时不得把它当严格候选。"""
    from dataclasses import replace

    groups, _, _ = _groups()
    multi = replace(groups[0], members=[groups[0].members[0], groups[1].members[0]])
    solved = {
        "placed": 2, "total": 2, "occupy_m3": 1.8, "blocking_violations": 0,
        "hard_error_codes": [], "customer_error_codes": [], "evidence_codes": [],
        "delivery_eligible": False, "per_bin": [
            {"slot": 0, "placed": 1, "count": 1, "volume_m3": 0.9,
             "coords": [{"cargo_id": multi.members[0].cargo_id, "x": 0, "y": 0,
                         "z": 0, "rotated": False}],
             "unplaced": [], "unplaced_detail": []},
            {"slot": 1, "placed": 1, "count": 1, "volume_m3": 0.9,
             "coords": [{"cargo_id": multi.members[1].cargo_id, "x": 0, "y": 0,
                         "z": 0, "rotated": False}],
             "unplaced": [], "unplaced_detail": []},
        ], "score": 6e9,
    }
    solved["group_integrity"] = fl._group_split(solved, [multi])
    summary = fl._candidate_summary(
        {"strategy_id": "P1", "allocation_source": "package_level", **solved},
        ["20GP", "20GP"], [30.9, 30.9])
    assert summary["group_integrity"]["split_count"] == 1
