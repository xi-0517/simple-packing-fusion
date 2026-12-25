"""Recognition of a customer-style box-size list (one row = one physical box).

The customer sheet labels the dimensions column ``体积`` and puts the numeric
CBM in the adjacent ``体积（m³）`` column.  It has a package number, dimensions
in mm, gross/net weight and accessory counts, but no description or quantity.
"""

from __future__ import annotations

from io import BytesIO

from openpyxl import Workbook

from app.services.loading.manifest import build_packages, read_cargo_rows
from app.services.loading.plan_service import plan_from_workbook


def _sample_workbook() -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "尺寸"
    ws.merge_cells("B3:H3")
    ws["B3"] = "26.11.5 客户甲商贸船运尺寸（起运港-目的港）"
    ws.merge_cells("I3:M3")
    ws["I3"] = "箱子数量"
    headers = {
        "B4": "Packege NO", "C4": "体积", "D4": "体积（m³）", "E4": "毛重",
        "F4": "净重", "G4": "公司", "H4": "客户", "I4": "箱子清单数量",
        "J4": "固定板", "K4": "轴", "L4": "挡块", "M4": "支架", "N4": "箱重",
    }
    for cell, value in headers.items():
        ws[cell] = value
    rows = [
        ("Y1", "920*670*450", 0.27738, 400, None, "客户甲", "客户丁"),
        ("Y2", "1680*1270*420", 0.896112, 500, None, "客户甲", "客户丁"),
        ("Y3", "2200*850*950", 1.7765, 350, 300, "客户甲", "客户丁"),
    ]
    for offset, (ref, dims, volume, gross, net, company, customer) in enumerate(rows, start=5):
        ws[f"B{offset}"] = ref
        ws[f"C{offset}"] = dims
        ws[f"D{offset}"] = volume
        ws[f"E{offset}"] = gross
        if net is not None:
            ws[f"F{offset}"] = net
        ws[f"G{offset}"] = company
        ws[f"H{offset}"] = customer
        ws[f"I{offset}"] = "=SUM(J5:M5)"
        ws[f"J{offset}"] = 10
        ws[f"K{offset}"] = 2
    ws["B27"] = "合计"
    ws["E27"] = "=SUBTOTAL(9,E5:E26)"
    ws["I27"] = "=SUM(I5:I26)"
    output = BytesIO()
    wb.save(output)
    return output.getvalue()


def test_sample_dimension_column_is_not_mistaken_for_volume():
    rows = read_cargo_rows(_sample_workbook())
    data = [r for r in rows if not r.is_summary]
    assert len(data) == 3
    assert data[0].cells["dimensions"].raw == "920*670*450"
    assert data[0].cells["dimensions"].header == "体积"
    assert data[0].cells["volume"].raw == "0.27738"


def test_sample_rows_become_one_box_each_with_mm_dimensions():
    packages = build_packages(read_cargo_rows(_sample_workbook()))
    assert len(packages) == 3
    first = packages[0]
    assert (first.cargo_id, first.description, first.package_type) == ("Y1", "Y1", "Box")
    assert (first.length_mm, first.width_mm, first.height_mm) == (920, 670, 450)
    assert first.gross_weight_kg == 400
    assert first.quantity == 1
    assert first.package_count == 1
    assert packages[2].net_weight_kg == 300


def test_sample_layout_builds_a_real_plan_and_skips_total_row():
    plan = plan_from_workbook(_sample_workbook(), "40GP")
    assert plan["quality"]["package_count"] == 3
    assert plan["summary"]["package_count"] == 3
    assert plan["quality"]["total_gross_weight_kg"] == 1250
    assert len(plan["manifest"]) == 3
    assert all(not item["description"].startswith("合计") for item in plan["manifest"])
