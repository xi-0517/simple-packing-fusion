"""FIX-3：表尾重量声明识别与对账（V2.2 Gate 2 P0-A）。

这一组测试分两类：

* 用真实样本 DEMO2026001 锁定四个真实数字和两个真实差额；
* 用**内存里现造的工作簿**证明识别是按标签与布局做的，不是按固定行列或
  固定数字做的——同一套代码在完全不同的行列位置上必须得出同样的结论。
"""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

import pytest
from openpyxl import Workbook

from app.services.loading.container_specs import get_profile
from app.services.loading.excel_engine import CargoItem, inspect_workbook, to_packages
from app.services.loading.plan_service import build_plan
from app.services.loading.weight_audit import NET, GROSS, scan_footer

ROOT = Path(__file__).resolve().parents[2]
WORKBOOK = ROOT / "samples" / "PL-示例贸易-2026029(2).xlsx"
requires_sample = pytest.mark.skipif(
    not WORKBOOK.exists(), reason="真实样本 DEMO2026001 不在仓库中"
)

HEADER = ["CASE No.", "COMMODITY", "N.W", "", "QTY.PER CASE", "", "", "TOTAL.W", "",
          "MEASUREMENT"]


def _workbook(rows: list[list]) -> bytes:
    book = Workbook()
    sheet = book.active
    sheet.title = "Packing"
    for row in rows:
        sheet.append(row)
    buffer = BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def _line(case: str, piece_net: float, pieces: int) -> list:
    """One data row laid out like the real list: value, then its unit cell.

    ``_augment_unit_columns`` reads the unit token from the cell *right of* the
    value column ("KG/PC" beside N.W., "PCS" beside QTY.PER CASE, …), so the
    synthetic sheet reproduces that shape instead of a simplified one.
    """
    return [case, "测试货物", piece_net, "KG/PC", pieces, "PCS", 1, "PKG",
            piece_net * pieces, "KG", "1000*800*600"]


def _parse(rows: list[list]) -> dict:
    return inspect_workbook(_workbook(rows), "synthetic.xlsx", None, None, None)


# --------------------------------------------------------------------------- 真实样本
@requires_sample
def _real_preview() -> dict:
    return inspect_workbook(WORKBOOK.read_bytes(), WORKBOOK.name, None, None, None)


@requires_sample
def test_real_footer_declarations_are_read_from_their_own_cells():
    """四个声明都要被读到，并且各自记住来源单元格——不是从固定位置读的。"""
    audit = _real_preview()["weight_audit"]
    totals = {(t["weight_type"], t["scope"]): t for t in audit["source_weight_totals"]}

    detail = totals[(NET, "detail")] if (NET, "detail") in totals else None
    assert detail is None, "NET 只应来自标签行，不应与明细行混淆"
    assert (NET, "shipment") in totals and (GROSS, "shipment") in totals

    net = totals[(NET, "shipment")]
    gross = totals[(GROSS, "shipment")]
    assert net["source_label"].startswith("N.W")
    assert gross["source_label"].startswith("G.W")
    assert net["source_cell"] and gross["source_cell"]
    assert net["source_cell"] != gross["source_cell"]

    unspecified = [t for t in audit["source_weight_totals"] if t["weight_type"] == "unspecified"]
    assert len(unspecified) == 1
    assert unspecified[0]["scope"] == "detail"
    assert unspecified[0]["identification_method"] == "detail_total_row"


@requires_sample
def test_real_numbers_and_the_two_differences():
    """明细净重 / 声明 N.W. / 声明 G.W. / 分柜 G.W. 小计 与两个差额。"""
    audit = _real_preview()["weight_audit"]
    detail = audit["detail"]
    declared = audit["declared"]

    assert detail["net_kg"] == pytest.approx(47636.9, abs=0.05)
    assert declared["net_kg"] == pytest.approx(47636.9, abs=0.05)
    assert declared["gross_kg"] == pytest.approx(49756.9, abs=0.05)
    assert declared["container_gross_total_kg"] == pytest.approx(50876.9, abs=0.05)

    differences = audit["differences"]
    assert differences["detail_vs_declared_net_kg"] == pytest.approx(0.0, abs=0.05)
    assert differences["detail_vs_declared_gross_kg"] == pytest.approx(-2120.0, abs=0.05)
    assert differences["container_gross_vs_declared_gross_kg"] == pytest.approx(1120.0, abs=0.05)


@requires_sample
def test_real_container_block_is_read_row_by_row():
    """分柜块的每一行都要单独成条，而不是只读到第一行。"""
    audit = _real_preview()["weight_audit"]
    subtotals = audit["container_subtotals"]
    assert len(subtotals) == 3
    assert [s["case_quantity"] for s in subtotals] == [24, 28, 28]
    assert sum(s["case_quantity"] for s in subtotals) == 80
    assert sum(s["net_weight_kg"] for s in subtotals) == pytest.approx(47636.9, abs=0.05)
    for subtotal in subtotals:
        assert subtotal["gross_weight_kg"] > subtotal["net_weight_kg"]


@requires_sample
def test_payload_stays_conditional_because_gross_cannot_be_attributed():
    """有整票 G.W.，但没有箱号与柜号的对应关系 → 逐柜载荷只能 CONDITIONAL。"""
    audit = _real_preview()["weight_audit"]
    assert audit["payload_basis"] == "DECLARED_GROSS_ONLY"
    assert audit["formal_payload_allowed"] is False
    assert audit["container_attribution"] == "UNAVAILABLE"
    subtypes = {w["subtype"] for w in audit["warnings"]}
    assert "CONTAINER_ATTRIBUTION_UNAVAILABLE" in subtypes


@requires_sample
def test_fix3_does_not_change_the_imported_package_weights():
    """FIX-3 只读不写：包装重量和总重与修复前一致，报告的是口径而不是改数。"""
    preview = _real_preview()
    packages = to_packages([CargoItem(**item) for item in preview["items"]],
                           expand_quantity=True)
    assert len(packages) == 80
    # FIX-1 moves the number out of the gross field (the source never declared a
    # gross weight) but must not change it: net and planning mass stay 47636.9.
    assert all(p.gross_weight_kg is None for p in packages)
    assert sum(p.net_weight_kg or 0 for p in packages) == pytest.approx(47636.9, abs=0.05)
    assert sum(p.planning_mass_kg or 0 for p in packages) == pytest.approx(47636.9, abs=0.05)
    # 而且它确实等于净重，不是毛重——这正是要暴露的问题。
    assert preview["weight_audit"]["detail"]["line_total_equals_net"] is True


# --------------------------------------------------------------------------- 造出来的工作簿
def _synthetic_rows(declared_net: float | None, declared_gross: float | None,
                    container_net: list[float], container_gross: list[float]) -> list[list]:
    rows = [["PACKING LIST"], HEADER]
    for index in range(1, 5):
        rows.append(_line(f"A-{index}", 2.0, 10))
    rows.append([])
    rows.append(["TOTAL:", "", "", "", "", "", "", "", 80.0])
    rows.append([])
    rows.append(["Container", "Case Quantity", "", "N.W.", "", "G.W."])
    for net, gross in zip(container_net, container_gross):
        rows.append(["20GP", 2, "", net, "", gross])
    rows.append([])
    if declared_net is not None:
        rows.append(["", "", "", "", "", "", "", "N.W.(KGS):", declared_net])
    if declared_gross is not None:
        rows.append(["", "", "", "", "", "", "", "G.W.(KGS):", declared_gross])
    return rows


def test_synthetic_footer_is_found_wherever_it_sits():
    """同样的结构放在不同的行/列上，结论必须一样。

    表尾自己是对得上的（分柜毛重 44+44 = 声明 88），所以状态是 RECONCILED；
    净重 80 与毛重 88 之间的 8kg 是包装重量，按示例口径只作说明，
    不再是一个"差额告警"，也不分摊到件。
    """
    preview = _parse(_synthetic_rows(80.0, 88.0, [40.0, 40.0], [44.0, 44.0]))
    audit = preview["weight_audit"]

    assert audit["status"] == "RECONCILED"
    assert audit["detail"]["net_kg"] == pytest.approx(80.0, abs=0.01)
    assert audit["declared"]["net_kg"] == pytest.approx(80.0, abs=0.01)
    assert audit["declared"]["gross_kg"] == pytest.approx(88.0, abs=0.01)
    assert audit["declared"]["container_gross_total_kg"] == pytest.approx(88.0, abs=0.01)
    assert audit["differences"]["detail_vs_declared_gross_kg"] == pytest.approx(-8.0, abs=0.01)
    assert audit["differences"]["container_gross_vs_declared_gross_kg"] == pytest.approx(0.0, abs=0.01)

    basis = {w["subtype"]: w for w in audit["warnings"]}.get("GROSS_NOT_IN_DETAIL_LINES")
    assert basis is not None, "净重与毛重两个口径必须留下说明"
    assert basis["severity"] == "info"
    assert basis["detail_sum_kg"] is None
    assert "不做任何分摊" in basis["message"]


def test_no_warning_when_the_source_agrees_with_itself():
    """数据自洽时不能因为"总是要报一条"而报差异。"""
    preview = _parse(_synthetic_rows(80.0, 80.0, [40.0, 40.0], [40.0, 40.0]))
    audit = preview["weight_audit"]
    subtypes = {w["subtype"] for w in audit["warnings"]}
    assert "GROSS_NOT_IN_DETAIL_LINES" not in subtypes
    assert "CONTAINER_GROSS_VS_DECLARED_GROSS" not in subtypes
    assert audit["status"] == "RECONCILED"
    assert audit["differences"]["detail_vs_declared_gross_kg"] == pytest.approx(0.0, abs=0.01)


def test_sheet_without_a_footer_is_reported_not_guessed():
    """没有表尾时明确报告"没有声明"，而不是编一个数字出来。"""
    rows = [["PACKING LIST"], HEADER]
    for index in range(1, 5):
        rows.append(_line(f"B-{index}", 2.0, 10))
    audit = _parse(rows)["weight_audit"]
    assert audit["status"] == "NO_DECLARATION"
    assert audit["declared"]["net_kg"] is None
    assert audit["declared"]["gross_kg"] is None
    assert audit["detail"]["net_kg"] == pytest.approx(80.0, abs=0.01)
    assert audit["payload_basis"] == "NET_ONLY"


def test_a_cell_naming_both_weights_is_not_split_into_two_totals():
    """一格同时写 N.W./G.W. 时无法归属，必须留空而不是各记一次。"""
    rows = _synthetic_rows(None, None, [40.0, 40.0], [44.0, 44.0])
    rows.append(["", "", "", "", "", "", "", "N.W./G.W.(KGS):", 88.0])
    audit = _parse(rows)["weight_audit"]
    assert audit["declared"]["net_kg"] is None
    assert audit["declared"]["gross_kg"] is None


def test_scan_footer_never_reads_above_its_start_row():
    """起始行之前的内容（明细表头、合计行）不得被当成表尾块。"""
    rows = _synthetic_rows(80.0, 88.0, [40.0, 40.0], [44.0, 44.0])
    preview = _parse(rows)
    audit = preview["weight_audit"]
    assert audit["scan_start_row"] > preview["header_row"]
    assert all(t["source_row"] > preview["header_row"] for t in audit["source_weight_totals"])


def test_quality_report_carries_the_declared_totals():
    """分柜视图的质量报告必须带上整票声明，而不是只给一个合计。"""
    preview = _parse(_synthetic_rows(80.0, 88.0, [40.0, 40.0], [44.0, 44.0]))
    packages = to_packages([CargoItem(**item) for item in preview["items"]],
                           expand_quantity=True)
    plan = build_plan([], packages, get_profile("20GP"),
                      weight_audit=preview["weight_audit"])
    quality = plan["quality"]
    assert quality["source_weight_type"] == "net"
    assert quality["source_declared_net_weight_kg"] == pytest.approx(80.0, abs=0.01)
    assert quality["source_declared_gross_weight_kg"] == pytest.approx(88.0, abs=0.01)
    assert quality["source_container_gross_total_kg"] == pytest.approx(88.0, abs=0.01)
    recon = [i for i in quality["issues"] if i["code"] == "DATA_RECONCILIATION_WARNING"]
    assert recon and all(i["subtype"] for i in recon)
