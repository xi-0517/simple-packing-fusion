"""Loading-planner regression for a 发货单 with package groups.

Synthetic data only: the layout mirrors the supplied workbook (one package row
can cover several item rows), but names, numbers and addresses are fake.
"""
from __future__ import annotations

from io import BytesIO
from pathlib import Path

from openpyxl import Workbook, load_workbook

from app.services.loading.manifest import build_packages, find_source_totals, read_cargo_rows
from app.services.loading.plan_service import plan_from_workbook
from app.services.loading.reporting import build_export_xlsx, build_report_html


def _shipping_note(path: Path) -> Path:
    wb = Workbook()
    ws = wb.active
    ws.title = "2026-12-15"
    ws["A1"] = "发货单"
    ws["A2"] = "发货人：DEMO EXPORT CO.,LTD"
    ws["A3"] = "地址：1 DEMO ROAD"
    ws["A7"] = "收件人:DEMO BUYER CO.,LTD."
    headers = ["名称", "", "", "材质", "数量 （件）", "单重(kg)", "重量小计",
               "价格                 （円/件）", "合计价格（円）", "包装尺寸(MM)",
               "数量件", "包装形式"]
    for index, value in enumerate(headers, start=1):
        ws.cell(row=11, column=index, value=value)
    ws["G12"] = "(kg)"

    # Group 1: one package row.
    ws.append([])  # row 12 intentionally blank except G12
    row13 = [1, "DEMO BODY", "CODE-1", "FCD450", 22, 312, 6864, 211200, 4646400,
             "1360*960*800", 11, "木箱"]
    for col, value in enumerate(row13, start=1):
        ws.cell(row=13, column=col, value=value)

    # Group 2: package anchor plus two item rows without package columns.
    row14 = [2, "DEMO GROUP", "CODE-2", "SS400", 22, 10, 365.2, 1000, 22000,
             "1065*740*510", 1, ""]
    for col, value in enumerate(row14, start=1):
        ws.cell(row=14, column=col, value=value)
    for row_no, name, weight in ((15, "DEMO CHILD A", 110), (16, "DEMO CHILD B", 2.64)):
        ws.cell(row=row_no, column=1, value=row_no - 12)
        ws.cell(row=row_no, column=2, value=name)
        ws.cell(row=row_no, column=5, value=22)
        ws.cell(row=row_no, column=7, value=weight)

    # Group 3: one package row.
    row17 = [5, "DEMO GROUP THREE", "CODE-3", "S45C", 22, 11, 257.4, 1000, 22000,
             "1300*1200*1150", 1, "木箱"]
    for col, value in enumerate(row17, start=1):
        ws.cell(row=17, column=col, value=value)

    # Total row: sums of G and K, no "合计" text.
    ws["G18"] = 6864 + 365.2 + 110 + 2.64 + 257.4
    ws["K18"] = 13
    ws["M18"] = 19.6
    ws["A19"] = "贸易方式：一般贸易"
    ws["A20"] = "1.关于包装免熏蒸为包装箱。"
    wb.save(path)
    return path


def test_shipping_note_groups_are_one_package_each(tmp_path):
    path = _shipping_note(tmp_path / "shipping_note_loading.xlsx")
    rows = read_cargo_rows(path.read_bytes())
    packages = build_packages(rows)
    totals = find_source_totals(rows)

    assert len(packages) == 3
    assert sum(p.package_count for p in packages) == 13
    assert {p.cargo_id for p in packages} == {"1", "2-4", "5"}
    assert packages[0].description == "DEMO BODY"
    assert packages[1].description.startswith("DEMO GROUP")
    assert "2" in packages[1].description or "等" in packages[1].description
    assert packages[1].package_count == 1
    assert packages[1].gross_weight_kg is not None
    assert packages[1].gross_weight_kg * packages[1].package_count == 365.2 + 110 + 2.64
    assert packages[2].gross_weight_kg == 257.4
    assert totals["package_count"] == 13
    assert totals["gross_weight_kg"] == 6864 + 365.2 + 110 + 2.64 + 257.4

    # Every item inside a merged package is retained with its own weights.
    assert len(packages[0].contained_items) == 1
    assert len(packages[1].contained_items) == 3
    assert len(packages[2].contained_items) == 1
    assert packages[0].contained_items[0]["unit_weight_kg"] == 312
    assert packages[0].contained_items[0]["line_weight_kg"] == 6864
    group_items = packages[1].contained_items
    assert {item["name"] for item in group_items} == {
        "DEMO GROUP", "DEMO CHILD A", "DEMO CHILD B",
    }
    assert sum(item["line_weight_kg"] for item in group_items) == 365.2 + 110 + 2.64
    assert packages[1].gross_weight_kg * packages[1].package_count == sum(
        item["line_weight_kg"] for item in group_items
    )

    plan = plan_from_workbook(path.read_bytes(), "40GP")
    assert plan["quality"]["line_count"] == 3
    assert plan["quality"]["package_count"] == 13
    assert plan["summary"]["contained_item_count"] == 5
    assert plan["quality"]["total_gross_weight_kg"] == 7599.24
    assert plan["quality"]["source_weight_kg"] == 7599.24
    assert abs(plan["quality"]["weight_difference_kg"]) < 0.01
    # The mixed-size 13 packages fit in a 40GP single layer; MaxRects must not
    # leave a false INFEASIBLE result behind.
    assert plan["summary"]["placed_count"] == 13
    assert plan["solve"]["unplaced"] == []
    assert plan["status"] == "FEASIBLE"

    html = build_report_html(plan, name="合成包装测试")
    assert "包装内明细（合成重量依据）" in html
    assert "DEMO CHILD A" in html
    payload = build_export_xlsx(plan, name="合成包装测试")
    wb = load_workbook(BytesIO(payload))
    assert "包装内明细" in wb.sheetnames
    assert wb["包装内明细"].max_row == 6  # header + 5 contained items
