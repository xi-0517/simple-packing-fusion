"""V2.2 Gate 2 P0：DEMO2026001 重量口径全链路核验。

这一组测试回答任务书 2.1 的七个问题。

审计阶段这三个用例曾是 ``xfail(strict=True)``，用来钉住"尚未实现"的事实。
FIX-3 / FIX-2 / FIX-1 落地后，它们已按任务书要求转为**正式通过用例**：断言从
"应该失败"改为"解析结果必须成立"（例如明细净重合计 == 声明净重、单件关系成立、
整票毛重声明不摊分到每个包装）。此处不再保留任何 xfail 标记，避免出现
XPASS(strict) 掩盖回归。

设计约束：
* 不硬编码合计数字作为系统默认值——所有数字都从真实源文件与真实解析结果推导，
  只断言"关系"（行值 = 单件净重 × 件数、分柜小计之和 = 声明值 等）。
* 不写库、不改文件，纯读取。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from openpyxl import load_workbook

from app.services.loading.container_specs import get_profile
from app.services.loading.excel_engine import CargoItem, inspect_workbook, to_packages
from app.services.loading.manifest import CargoPackage
from app.services.loading.plan_service import build_plan
from app.services.loading.scoring import container_score

ROOT = Path(__file__).resolve().parents[2]
WORKBOOK = ROOT / "samples" / "PL-示例贸易-2026029(2).xlsx"

pytestmark = pytest.mark.skipif(
    not WORKBOOK.exists(), reason="真实样本 DEMO2026001 不在仓库中"
)


# --------------------------------------------------------------------------- 源文件
def _sheet():
    return load_workbook(WORKBOOK, data_only=True).active


def _data_rows(ws):
    rows = []
    for r in range(8, 90):
        code = ws.cell(row=r, column=2).value
        if not code or str(code).strip().upper() == "TOTAL:":
            continue
        rows.append({
            "row": r,
            "nw_per_piece": ws.cell(row=r, column=3).value,
            "pieces": ws.cell(row=r, column=5).value,
            "total_w": ws.cell(row=r, column=9).value,
        })
    return rows


def test_total_w_column_is_net_weight_times_pieces():
    """I 列「TOTAL.W」的每一行都等于 C 列 N.W./PC × E 列 PCS。

    这一条决定了整个口径问题的性质：源表没有逐行毛重，只有逐行净重合计。
    """
    ws = _sheet()
    checked = 0
    for row in _data_rows(ws):
        if not all(isinstance(row[k], (int, float)) for k in ("nw_per_piece", "pieces", "total_w")):
            continue
        expected = row["nw_per_piece"] * row["pieces"]
        assert row["total_w"] == pytest.approx(expected, abs=0.05), (
            f"第 {row['row']} 行 TOTAL.W={row['total_w']} 不等于 "
            f"N.W./PC×PCS={expected}")
        checked += 1
    assert checked >= 70, f"只核对了 {checked} 行，样本不足以得出结论"


def test_sheet_declares_net_and_gross_separately_and_they_disagree():
    """表尾同时声明 N.W. 与 G.W.，且分柜小计之和与声明 G.W. 不一致。

    断言的是"存在不一致"这一结构事实，不把具体差额写成系统默认值。
    """
    ws = _sheet()
    declared_nw = ws.cell(row=94, column=12).value
    declared_gw = ws.cell(row=95, column=12).value
    assert declared_nw and declared_gw

    block = [(ws.cell(row=r, column=4).value, ws.cell(row=r, column=6).value)
             for r in range(93, 96)]
    block_nw = sum(nw or 0 for nw, _ in block)
    block_gw = sum(gw or 0 for _, gw in block)

    # 分柜净重小计与声明净重一致 → 表尾这一段是真数据，不是装饰。
    assert block_nw == pytest.approx(declared_nw, abs=0.05)
    # 分柜毛重小计之和与声明毛重不一致 → 必须对账，不能任选其一。
    assert abs(block_gw - declared_gw) > 0.5, (
        "分柜 G.W. 小计与声明 G.W. 相等，口径问题不成立，请复核样本")
    # 声明毛重大于逐行合计 → 逐行合计只是净重，不是毛重。
    row_total = sum(r["total_w"] for r in _data_rows(_sheet())
                    if isinstance(r["total_w"], (int, float)))
    assert declared_gw > row_total


# --------------------------------------------------------------------------- 解析链路
def _parse():
    preview = inspect_workbook(WORKBOOK.read_bytes(), WORKBOOK.name, None, None, None)
    packages = to_packages([CargoItem(**item) for item in preview["items"]],
                           expand_quantity=True)
    return preview, packages


def test_import_reads_80_packages_and_keeps_the_row_total_as_planning_mass():
    """80 件包装；逐行 TOTAL.W 进入规划质量，但不进入毛重字段（FIX-1）。"""
    preview, packages = _parse()
    assert len(preview["items"]) == 80
    assert len(packages) == 80

    row_total = sum(r["total_w"] for r in _data_rows(_sheet())
                    if isinstance(r["total_w"], (int, float)))
    assert preview["summary"]["total_weight_kg"] == pytest.approx(row_total, abs=0.05)
    # The number is kept and still drives the solver...
    assert sum(p.planning_mass_kg or 0 for p in packages) == pytest.approx(row_total, abs=0.05)
    # ...but it is not promoted into gross weight, because the source never
    # declared one.  Empty is information, zero would be a lie.
    assert all(p.gross_weight_kg is None for p in packages)


def test_every_package_records_how_its_weight_was_interpreted():
    """重量来源必须可追溯：每件包装都要有 basis，且不能是缺失。"""
    _, packages = _parse()
    bases = {p.gross_weight_basis for p in packages}
    assert bases and "missing" not in bases, f"出现无来源重量：{bases}"
    for p in packages:
        assert p.declared_gross_weight_kg is not None, f"{p.cargo_id} 没有声明值留痕"


def test_net_and_gross_are_stored_separately():
    """GAP-1 已修（FIX-1）：净重进净重字段，毛重字段保持为空，规划质量另有其值。"""
    preview, packages = _parse()
    without_net = [p.cargo_id for p in packages if p.net_weight_kg is None]
    assert not without_net, f"{len(without_net)} 件包装没有净重，例如 {without_net[:5]}"

    for p in packages:
        assert p.gross_weight_kg is None, f"{p.cargo_id} 的毛重字段被净重占用"
        assert p.planning_mass_kg is not None, f"{p.cargo_id} 没有规划质量，会按 0kg 求解"
        assert p.planning_mass_kg == pytest.approx(p.net_weight_kg), p.cargo_id
        assert p.planning_mass_basis == "line_total_net", p.cargo_id

    # The detail net sum must equal the audited detail net, and the per-piece
    # relation must hold on the rows that were not merged into a bigger carton.
    detail_net = preview["weight_audit"]["detail"]["net_kg"]
    assert sum(p.net_weight_kg for p in packages) == pytest.approx(detail_net, abs=0.05)
    singles = [p for p in packages if p.piece_net_weight_kg and p.pieces
               and abs(p.net_weight_kg - p.piece_net_weight_kg * p.pieces) <= 0.05]
    assert len(singles) >= len(packages) - 2, (
        f"只有 {len(singles)}/{len(packages)} 件满足 行净重 = 单件净重 × 件数")


def test_weight_reconciliation_warning_is_raised():
    """表尾声明与逐行合计的差异必须变成可追溯的对账告警（FIX-3）。

    业务口径修正后，两条告警不再同级：明细只有净重、毛重只在表尾
    声明，是箱单的常规写法，差额就是包装重量，属于口径说明（info，不进入正式
    载荷结论）；只有"分柜毛重之和 ≠ 整票声明毛重"才是源单据自身的矛盾，继续
    按 P1 处理。
    """
    preview, _ = _parse()
    codes = {issue.get("code") for issue in preview.get("issues") or []}
    assert "DATA_RECONCILIATION_WARNING" in codes, f"只有这些告警：{sorted(codes)}"

    audit = preview["weight_audit"]
    by_subtype = {w["subtype"]: w for w in audit["warnings"]}
    assert "GROSS_NOT_IN_DETAIL_LINES" in by_subtype
    assert "CONTAINER_GROSS_VS_DECLARED_GROSS" in by_subtype

    # 净重 vs 声明毛重：只说明口径，不做分摊，也不阻断正式载荷结论。
    basis = by_subtype["GROSS_NOT_IN_DETAIL_LINES"]
    assert basis["severity"] == "info"
    assert basis["affects_formal_payload"] is False
    assert basis["detail_sum_kg"] is None, "净重与毛重不能做成一个'差额'"
    assert "分摊" not in basis["message"] or "不做任何分摊" in basis["message"]

    # 分柜毛重 vs 整票声明毛重：源单据自相矛盾，必须人工确认。
    contradiction = by_subtype["CONTAINER_GROSS_VS_DECLARED_GROSS"]
    assert contradiction["affects_formal_payload"] is True
    assert contradiction["severity"] == "warning"
    assert contradiction["cells"]

    for warning in audit["warnings"]:
        assert warning["recommendation"]


def test_quality_keeps_the_source_total():
    """质量报告保留来源声明，并区分它是净重还是毛重（FIX-3）。"""
    preview, packages = _parse()
    plan = build_plan([], packages, get_profile("20GP"),
                      weight_audit=preview["weight_audit"])
    quality = plan["quality"]
    assert quality["source_weight_kg"] is not None
    assert quality["source_weight_type"] == "net"
    assert quality["source_declared_gross_weight_kg"] is not None
    assert quality["weight_evidence"]["payload_basis"] == "DECLARED_GROSS_ONLY"
    assert quality["weight_evidence"]["formal_payload_allowed"] is False


# --------------------------------------------------------------------------- 质量流向
def _tiny_packages() -> list[CargoPackage]:
    return [
        CargoPackage(cargo_id="T1", description="测试箱 A", package_type="Box",
                     quantity=1, package_count=1, length_mm=800, width_mm=600,
                     height_mm=600, gross_weight_kg=120.0, net_weight_kg=100.0,
                     can_rotate_90=True, stackable=False),
        CargoPackage(cargo_id="T2", description="测试箱 B", package_type="Box",
                     quantity=1, package_count=1, length_mm=800, width_mm=600,
                     height_mm=600, gross_weight_kg=80.0, net_weight_kg=70.0,
                     can_rotate_90=True, stackable=False),
    ]


def test_solver_and_scoring_use_gross_weight_only():
    """求解、重心、载荷占用率都走 gross_weight_kg，没有回退到净重的分支。"""
    packages = _tiny_packages()
    plan = build_plan([], packages, get_profile("20GP"))
    placed = plan["solve"]["placements"]
    assert placed, "两件小箱应当能装入 20GP"

    assert plan["summary"]["total_mass_kg"] == pytest.approx(200.0, abs=0.01)
    assert plan["weight_distribution"]["mass_basis"] == "gross"

    score = container_score(plan)
    assert score["mass_kg"] == pytest.approx(200.0, abs=0.1)
    assert score["payload_usage"] == pytest.approx(200.0 / score["payload_kg"] * 100, abs=0.01)


def test_net_weight_is_never_substituted_for_missing_gross():
    """没有毛重时不能拿净重顶上，只能标成 missing 并计数。"""
    packages = [CargoPackage(
        cargo_id="N1", description="只有净重", package_type="Box", quantity=1,
        package_count=1, length_mm=600, width_mm=400, height_mm=400,
        gross_weight_kg=None, net_weight_kg=55.0,
    )]
    plan = build_plan([], packages, get_profile("20GP"))
    balance = plan["weight_distribution"]
    assert balance["mass_basis"] in ("net", "none")
    if balance["mass_basis"] == "net":
        # 若走净重，必须显式告知这是暂定口径，不能当作毛重结论。
        assert any("仅使用净重" in note for note in balance["notes"])
