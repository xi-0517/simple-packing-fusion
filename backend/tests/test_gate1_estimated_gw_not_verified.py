"""Gate 1 锁定：一次性分析路径产出的估算单件毛重不得被当成实测 G.W.

问题背景（Gate 0）：早期一次性分析脚本曾把柜级差额均摊得到的
单件值标成 `gross_weight_basis='per_package'` + `weight_estimated=False`，
于是 `weight_semantics.classify()` 返回 gross，`solver._verified_gross()` 把
估算值当"来源声明的实测单件毛重"返回，Validator 的 ESTIMATED_WEIGHT 不触发。

方案 A 修复后：估算值放 planning_mass，basis 标 estimated，gross 字段留空。

本测试只覆盖一次性分析脚本的语义标记 correctne ss 与产品语义层的既有契约，
不修改、不重构任何产品重量模块，也不改客户配置或柜型。
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
sys.path.insert(0, str(BACKEND))

from app.services.loading import weight_semantics as ws  # noqa: E402
from app.services.loading.solver import (  # noqa: E402
    _mass_basis, _mass_of, _verified_gross,
)

_SOLVE = ROOT / "_analysis" / "sample_order" / "solve_sample.py"


def _load_solve_pl():
    spec = importlib.util.spec_from_file_location("solve_pl_gate1", _SOLVE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def solve_pl():
    return _load_solve_pl()


@pytest.fixture(scope="module")
def yellow_packages(solve_pl):
    data = json.loads(solve_pl.HERE.read_text(encoding="utf-8"))
    rows = [p for p in data["packages"] if p.get("color_group") == "YELLOW"]
    packages, _audit = solve_pl.build_packages(rows, 800.0)  # 示例：柜级差额 800kg
    return packages


def test_build_packages_marks_estimated_gross_not_verified(yellow_packages):
    """估算单件毛重的 basis 必须是 estimated，gross 字段必须留空。"""
    for p in yellow_packages:
        assert p.gross_weight_kg is None, f"{p.cargo_id} 的 gross 字段不应承载估算值"
        assert p.gross_weight_basis == "estimated"
        assert p.planning_mass_basis == "estimated"
        assert p.weight_estimated is True


def test_verified_gross_returns_none_for_estimated(yellow_packages):
    """核心回归：_verified_gross() 不得把估算值当实测毛重返回。"""
    for p in yellow_packages:
        assert _verified_gross(p) is None, f"{p.cargo_id} 估算值被误当实测毛重"


def test_classify_reports_estimated_basis(yellow_packages):
    for p in yellow_packages:
        assert ws.normalise_basis(_mass_basis(p)) == ws.ESTIMATED
        assert not ws.is_verified_gross(_mass_basis(p))


def test_planning_mass_still_carries_the_estimate(yellow_packages):
    """估算值仍须进入 planning_mass，供排序/平衡；不能因改标记而丢质量。"""
    by_id = {p.cargo_id: p for p in yellow_packages}
    assert by_id["LS-7"].net_weight_kg == 890.0
    assert _mass_of(by_id["LS-7"]) == pytest.approx(920.769, abs=1e-3)
    assert by_id["ZZ-8"].net_weight_kg == 580.0
    assert _mass_of(by_id["ZZ-8"]) == pytest.approx(610.769, abs=1e-3)


def test_four_focus_cargo_values_trace_to_source_net(solve_pl, yellow_packages):
    """四件重点货物：净重来自源单元格，估算值 = 净重 + 30.7692，标记一致。"""
    data = json.loads(solve_pl.HERE.read_text(encoding="utf-8"))
    raw = {p["case_no"]: p for p in data["packages"]
           if p.get("color_group") == "YELLOW"}
    by_id = {p.cargo_id: p for p in yellow_packages}
    tare_each = 800.0 / len(yellow_packages)
    for cid, expected_net in (("LS-7", 890.0), ("ZZ-8", 580.0),
                              ("ZZ-9", 588.0), ("ZZ-7", 600.0)):
        assert by_id[cid].net_weight_kg == expected_net
        assert raw[cid]["net_weight_kg"] == expected_net
        assert _mass_of(by_id[cid]) == pytest.approx(expected_net + tare_each, abs=1e-3)


def test_product_semantics_constants_unchanged():
    """产品语义层四态常量不变——方案 A 不重构产品模块。"""
    assert ws.is_verified_gross(ws.GROSS)
    assert ws.is_verified_gross(ws.LINE_TOTAL_GROSS)
    assert not ws.is_verified_gross(ws.ESTIMATED)
    assert not ws.is_verified_gross(ws.NET)
    assert not ws.is_verified_gross(ws.UNLABELLED)


def test_run_weight_summary_labels_estimated():
    """汇总字段必须显式标注 estimated 口径，不得只给一个裸 gross。"""
    mod = _load_solve_pl()
    result = mod.run(mod.PROFILE["rules"], mod.PROFILE["defaults"])
    yellow = result["colors"]["YELLOW"]["weight_kg"]
    assert yellow["gross_basis"] == "estimated"
    assert yellow["estimated_gross"] == pytest.approx(17599.394, abs=0.01)
    assert "ESTIMATED_GW" in (result["colors"]["YELLOW"].get("weight_note") or "") \
        or yellow["gross_basis"] == "estimated"
