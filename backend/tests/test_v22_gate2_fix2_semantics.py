"""FIX-2：重量口径语义（V2.2 Gate 2 P0-B）。

FIX-2 只改"这个数字该被叫作什么"，不改数值：装载重量、重心、评分必须与修复前
完全一致。这里既验证分类规则，也验证"改标签没有改数值"。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.services.loading import weight_semantics as wsem
from app.services.loading.container_specs import get_profile
from app.services.loading.excel_engine import CargoItem, inspect_workbook, to_packages
from app.services.loading.manifest import CargoPackage
from app.services.loading.plan_service import build_plan
from app.services.loading.solver import _mass_basis, _mass_of

ROOT = Path(__file__).resolve().parents[2]
WORKBOOK = ROOT / "samples" / "PL-示例贸易-2026029(2).xlsx"


def _package(**kwargs) -> CargoPackage:
    base = dict(
        cargo_id="T1", description="测试箱", package_type="Box", quantity=1,
        package_count=1, length_mm=800, width_mm=600, height_mm=600,
        gross_weight_kg=None, net_weight_kg=None,
    )
    base.update(kwargs)
    return CargoPackage(**base)


# --------------------------------------------------------------------------- 分类规则
def test_explicit_per_package_gross_is_gross():
    p = _package(gross_weight_kg=120.0, net_weight_kg=100.0,
                 gross_weight_basis="per_package")
    assert wsem.classify(p) == wsem.GROSS
    assert _mass_basis(p) == wsem.GROSS
    assert wsem.is_verified_gross(_mass_basis(p))


def test_parser_per_package_declared_gross_is_a_written_gross():
    """cargo_parser emits this exact basis for a written 每箱毛重 column."""
    p = _package(gross_weight_kg=260.0, net_weight_kg=240.0,
                 gross_weight_basis="per_package_declared")
    assert wsem.classify(p) == wsem.GROSS
    assert wsem.is_verified_gross(wsem.classify(p))
    assert _mass_basis(p) == wsem.GROSS


def test_line_total_gross_stays_a_gross_weight_but_keeps_its_own_class():
    p = _package(gross_weight_kg=60.0, package_count=2, gross_weight_basis="line_total")
    assert wsem.classify(p) == wsem.LINE_TOTAL_GROSS
    assert wsem.is_verified_gross(wsem.classify(p))


def test_package_total_is_no_longer_called_gross():
    """来源只写"总重"、没有净重/毛重字样时，不得再冒充毛重。"""
    p = _package(gross_weight_kg=890.0, gross_weight_basis="package_total")
    assert wsem.classify(p) == wsem.UNLABELLED
    assert not wsem.is_verified_gross(wsem.classify(p))
    # 数值不变，仍然可以用于排布。
    assert _mass_of(p) == 890.0


def test_net_only_returns_net():
    p = _package(gross_weight_kg=None, net_weight_kg=55.0, gross_weight_basis="net_only")
    assert wsem.classify(p) == wsem.NET
    assert _mass_basis(p) == wsem.NET
    assert not wsem.is_verified_gross(_mass_basis(p))


def test_line_total_net_keeps_line_total_semantics():
    p = _package(gross_weight_kg=890.0, gross_weight_basis="line_total_net")
    assert wsem.classify(p) == wsem.LINE_TOTAL_NET
    assert wsem.classify(p) != wsem.GROSS
    assert not wsem.is_verified_gross(wsem.classify(p))


def test_missing_is_not_gross():
    p = _package(gross_weight_kg=None, net_weight_kg=None, gross_weight_basis="missing")
    assert wsem.classify(p) == wsem.MISSING
    assert _mass_basis(p) == wsem.MISSING
    assert _mass_of(p) is None


def test_a_populated_field_with_an_unknown_basis_is_unlabelled():
    """默认 basis 是 per_package，但字段有值不等于来源声明了毛重。"""
    p = _package(gross_weight_kg=500.0, gross_weight_basis="")
    assert wsem.classify(p) == wsem.UNLABELLED


def test_legacy_basis_values_stay_readable():
    """历史记录里的旧口径值必须仍然能读，并且读成正确的类别。"""
    expected = {
        "per_package": wsem.GROSS,
        "unit": wsem.GROSS,
        "line_total": wsem.LINE_TOTAL_GROSS,
        "total_divided": wsem.LINE_TOTAL_GROSS,
        "package_total": wsem.UNLABELLED,
        "net_only": wsem.NET,
        "estimated": wsem.ESTIMATED,
        "estimated_gross": wsem.ESTIMATED,
        "missing": wsem.MISSING,
        "unknown": wsem.UNLABELLED,
    }
    for basis, weight_class in expected.items():
        assert wsem.normalise_basis(basis) == weight_class, basis


def test_aggregate_and_formal_verdict():
    assert wsem.aggregate([wsem.GROSS, wsem.LINE_TOTAL_GROSS]) == wsem.GROSS
    assert wsem.aggregate([wsem.NET, wsem.LINE_TOTAL_NET]) == wsem.NET
    assert wsem.aggregate([wsem.NET, wsem.GROSS]) == "mixed"
    assert wsem.aggregate([]) == "none"
    assert wsem.formal_payload_ok([wsem.GROSS, wsem.LINE_TOTAL_GROSS])
    assert not wsem.formal_payload_ok([wsem.GROSS, wsem.NET])
    assert not wsem.formal_payload_ok([wsem.GROSS, wsem.MISSING])


# --------------------------------------------------------------------------- 数值不变
def test_relabelling_does_not_change_the_mass_anywhere():
    """同一批货，口径从"错的毛重"改成"净重"，总质量必须一模一样。"""
    packages = [
        _package(cargo_id="A", gross_weight_kg=890.0, gross_weight_basis="package_total"),
        _package(cargo_id="B", gross_weight_kg=510.0, gross_weight_basis="package_total"),
    ]
    plan = build_plan([], packages, get_profile("20GP"))
    balance = plan["weight_distribution"]
    assert plan["summary"]["total_mass_kg"] == pytest.approx(1400.0, abs=0.01)
    assert balance["total_mass_kg"] == pytest.approx(1400.0, abs=0.01)
    assert balance["mass_basis"] == wsem.NET
    assert balance["formal_payload_verified"] is False
    assert balance["mass_basis_detail"] == {wsem.UNLABELLED: 2}
    assert "未标明" in balance["weight_basis_label"]


def test_unverified_basis_forces_conditional_and_is_named():
    packages = [_package(cargo_id="A", gross_weight_kg=200.0,
                         gross_weight_basis="package_total")]
    plan = build_plan([], packages, get_profile("20GP"))
    codes = {finding["code"] for finding in plan["validation"]["findings"]}
    assert "WEIGHT_BASIS_UNVERIFIED" in codes
    assert plan["validation"]["status"] != "FEASIBLE"


def test_declared_gross_still_reaches_feasible():
    """有来源声明毛重的数据不能被新规则拖成 CONDITIONAL。"""
    packages = [_package(cargo_id="A", gross_weight_kg=100.0,
                         gross_weight_basis="per_package")]
    plan = build_plan([], packages, get_profile("20GP"))
    balance = plan["weight_distribution"]
    assert balance["mass_basis"] == wsem.GROSS
    assert balance["formal_payload_verified"] is True
    codes = {finding["code"] for finding in plan["validation"]["findings"]}
    assert "NET_ONLY_WEIGHT" not in codes
    assert "WEIGHT_BASIS_UNVERIFIED" not in codes


# --------------------------------------------------------------------------- 真实样本
@pytest.mark.skipif(not WORKBOOK.exists(), reason="真实样本 DEMO2026001 不在仓库中")
def test_real_sample_is_classified_as_net_and_says_so():
    preview = inspect_workbook(WORKBOOK.read_bytes(), WORKBOOK.name, None, None, None)
    packages = to_packages([CargoItem(**item) for item in preview["items"]],
                           expand_quantity=True)
    bases = {p.gross_weight_basis for p in packages}
    assert bases == {"line_total_net"}, f"实际口径：{bases}"

    # 数值与 FIX-3 之前完全一致：口径修正不改重量，只改它落在哪个字段。
    # FIX-1 之后这个数字在净重与规划质量里，毛重字段为空。
    assert all(p.gross_weight_kg is None for p in packages)
    assert sum(p.net_weight_kg or 0 for p in packages) == pytest.approx(47636.9, abs=0.05)
    assert sum(p.planning_mass_kg or 0 for p in packages) == pytest.approx(47636.9, abs=0.05)

    plan = build_plan([], packages[:20], get_profile("40GP"),
                      weight_audit=preview["weight_audit"])
    balance = plan["weight_distribution"]
    assert balance["mass_basis"] == wsem.NET
    assert balance["formal_payload_verified"] is False
    assert balance["mass_basis_detail"] == {wsem.LINE_TOTAL_NET: 20}
    assert any("净重" in note for note in balance["notes"])
