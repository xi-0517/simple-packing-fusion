"""Runtime Excel cargo recognition tests (A–S coverage)."""

from __future__ import annotations

import json
from io import BytesIO
from pathlib import Path

import pytest

from openpyxl import Workbook

from app.services.loading.excel_engine import CargoItem, inspect_workbook, to_packages

FIXTURE = Path(__file__).parent / "fixtures" / "sample_box_sizes_20261105.xlsx"
DEMO = Path(__file__).parents[2] / "samples" / "PL-示例贸易-2026029(2).xlsx"


def _book(sheets: dict[str, list[list]] | None = None,
          rows: list[list] | None = None, header_rows: int = 1) -> bytes:
    wb = Workbook()
    if sheets is None:
        sheets = {"Cargo": rows or []}
    first = True
    for title, data in sheets.items():
        ws = wb.active if first else wb.create_sheet()
        ws.title = title
        first = False
        for row in data:
            ws.append(row)
    output = BytesIO()
    wb.save(output)
    return output.getvalue()


def _book_merged(rows: list[list], merges: list[str]) -> bytes:
    """A one-sheet book with drawn merges (e.g. a count cell spanning two rows)."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Cargo"
    for row in rows:
        ws.append(row)
    for cell_range in merges:
        ws.merge_cells(cell_range)
    output = BytesIO()
    wb.save(output)
    return output.getvalue()


def inspect_bytes(content: bytes) -> dict:
    return inspect_workbook(content, "cargo.xlsx")


def test_a_standard_three_columns():
    content = _book(rows=[
        ["编号", "品名", "长", "宽", "高", "数量", "单重"],
        ["A1", "Box", 1200, 800, 600, 10, 80],
    ])
    result = inspect_bytes(content)
    assert result["ok"] is True
    assert result["summary"]["item_count"] == 1
    item = result["items"][0]
    assert (item["length_mm"], item["width_mm"], item["height_mm"]) == (1200, 800, 600)
    assert item["quantity"] == 10
    assert item["unit_weight_kg"] == 80
    assert item["total_weight_kg"] == 800


def test_b_combined_dimensions():
    content = _book(rows=[
        ["编号", "品名", "尺寸", "数量", "单重"],
        ["A1", "Box", "1200*800*600", 2, 80],
    ])
    result = inspect_bytes(content)
    item = result["items"][0]
    assert (item["length_mm"], item["width_mm"], item["height_mm"]) == (1200, 800, 600)


def test_c_english_headers():
    content = _book(rows=[
        ["Item", "Description", "Length", "Width", "Height", "QTY", "Unit Weight"],
        ["A1", "Box", 1200, 800, 600, 3, 80],
    ])
    result = inspect_bytes(content)
    assert result["items"][0]["quantity"] == 3
    assert result["items"][0]["unit_weight_kg"] == 80


def test_d_chinese_headers_and_multiple_rows():
    content = _book(rows=[
        ["货号", "货物名称", "长(mm)", "宽(mm)", "高(mm)", "箱数", "单箱重量"],
        ["A1", "甲", 1000, 500, 400, 2, 10],
        ["A2", "乙", 900, 500, 300, 4, 20],
    ])
    result = inspect_bytes(content)
    assert result["summary"]["item_count"] == 2
    assert [x["quantity"] for x in result["items"]] == [2, 4]


def test_e_multirow_header():
    content = _book(rows=[
        ["货物信息", None, None, None, None, None],
        ["编号", "品名", "长", "宽", "高", "数量", "单重"],
        ["A1", "Box", 1200, 800, 600, 1, 80],
    ])
    result = inspect_bytes(content)
    assert result["header_row"] == 2
    assert result["items"][0]["length_mm"] == 1200


def test_f_header_not_first_row():
    content = _book(rows=[
        ["客户货物清单"],
        ["日期", "2026-11-03"],
        ["编号", "品名", "长", "宽", "高", "数量", "单重"],
        ["A1", "Box", 1200, 800, 600, 1, 80],
    ])
    result = inspect_bytes(content)
    assert result["header_row"] == 3
    assert result["items"][0]["cargo_code"] == "A1"


def test_g_multiple_sheets_best_sheet_selected():
    content = _book(sheets={
        "说明": [["客户说明"], ["这不是货物"]],
        "货物": [["编号", "品名", "长", "宽", "高", "数量", "单重"],
                 ["A1", "Box", 1200, 800, 600, 1, 80]],
    })
    result = inspect_bytes(content)
    assert result["selected_sheet"] == "货物"
    assert result["summary"]["item_count"] == 1


def test_g2_cargo_rows_from_two_sheets_are_combined():
    content = _book(sheets={
        "货物A": [["编号", "品名", "长", "宽", "高", "数量", "单重"],
                  ["A1", "Box", 1200, 800, 600, 1, 80]],
        "货物B": [["编号", "品名", "长", "宽", "高", "数量", "单重"],
                  ["B1", "Box", 1000, 500, 400, 2, 20]],
    })
    result = inspect_bytes(content)
    assert result["summary"]["item_count"] == 2
    assert result["summary"]["package_count"] == 3
    assert result["combined_sheets"] == ["货物A", "货物B"]


def test_h_merged_header():
    content = _book(rows=[
        ["编号", "品名", "尺寸", None, "数量"],
        ["A1", "Box", "1200*800*600", None, 1],
    ])
    wb = Workbook()
    ws = wb.active
    for row in [["编号", "品名", "尺寸", None, "数量"],
                ["A1", "Box", "1200*800*600", None, 1]]:
        ws.append(row)
    ws.merge_cells("C1:D1")
    output = BytesIO(); wb.save(output)
    result = inspect_bytes(output.getvalue())
    assert result["ok"] is True
    assert result["items"][0]["length_mm"] == 1200


def test_i_units_cm_mm_m():
    content = _book(rows=[
        ["编号", "品名", "尺寸", "数量", "单重"],
        ["A1", "Box", "120cm*80cm*60cm", 1, 80],
        ["A2", "Box", "1200*800*600 mm", 1, 80],
        ["A3", "Box", "1.2m*0.8m*0.6m", 1, 80],
    ])
    result = inspect_bytes(content)
    dims = [(x["length_mm"], x["width_mm"], x["height_mm"]) for x in result["items"]]
    assert dims[0] == (1200, 800, 600)
    assert dims[1] == (1200, 800, 600)
    assert dims[2] == (1200, 800, 600)


def test_i2_separate_columns_with_units():
    content = _book(rows=[
        ["编号", "品名", "长(cm)", "宽(cm)", "高(cm)", "数量", "单重"],
        ["A1", "Box", 120, 80, 60, 1, 80],
    ])
    result = inspect_bytes(content)
    item = result["items"][0]
    assert (item["length_mm"], item["width_mm"], item["height_mm"]) == (1200, 800, 600)


def test_i_xls_is_supported():
    import xlwt
    wb = xlwt.Workbook()
    ws = wb.add_sheet("Cargo")
    for col, value in enumerate(["编号", "品名", "长", "宽", "高", "数量", "单重"]):
        ws.write(0, col, value)
    for col, value in enumerate(["A1", "Box", 1200, 800, 600, 2, 80]):
        ws.write(1, col, value)
    output = BytesIO()
    wb.save(output)
    result = inspect_workbook(output.getvalue(), "cargo.xls")
    assert result["ok"] is True
    assert result["summary"]["item_count"] == 1
    assert result["items"][0]["quantity"] == 2


def test_j_total_weight_only():
    content = _book(rows=[
        ["编号", "品名", "长", "宽", "高", "数量", "总重"],
        ["A1", "Box", 1200, 800, 600, 10, 800],
    ])
    result = inspect_bytes(content)
    item = result["items"][0]
    assert item["unit_weight_kg"] == 80
    assert item["total_weight_kg"] == 800
    assert any(i["code"] == "WEIGHT_BASIS_AMBIGUOUS" for i in result["issues"])


def test_k_unit_and_total_weight_mismatch():
    content = _book(rows=[
        ["编号", "品名", "长", "宽", "高", "数量", "单重", "总重"],
        ["A1", "Box", 1200, 800, 600, 10, 80, 900],
    ])
    result = inspect_bytes(content)
    assert any(i["code"] == "WEIGHT_MISMATCH" for i in result["issues"])


def test_l_formula_without_cached_value_is_reported():
    wb = Workbook()
    ws = wb.active
    ws.append(["编号", "品名", "长", "宽", "高", "体积", "数量", "单重"])
    ws.append(["A1", "Box", 1200, 800, 600, "=C2*D2*E2/1000000000", 1, 80])
    output = BytesIO(); wb.save(output)
    result = inspect_bytes(output.getvalue())
    assert any(i["code"] == "FORMULA_CACHE_MISSING" for i in result["issues"])


def test_m_varied_quantities_expand():
    content = _book(rows=[
        ["编号", "品名", "长", "宽", "高", "数量", "单重"],
        ["A1", "Box", 1200, 800, 600, 2, 80],
        ["A2", "Box", 1000, 500, 400, 3, 20],
    ])
    result = inspect_bytes(content)
    packages = [p for p in result["packages"]]
    assert len(packages) == 5
    assert packages[0]["cargo_id"] == "A1-1"
    assert packages[0]["gross_weight_kg"] == 80
    assert sum(p["gross_weight_kg"] for p in packages) == 220


def test_n_case_number_merges_multiple_goods_lines():
    """One carton, two goods lines -- *when the sheet says so*.

    The proof is a merged package-count cell: both rows report the same merge
    anchor, so the sheet itself declares them one outer package.  Equality of
    the CASE text alone is not proof (see the next test).
    """
    content = _book_merged(
        rows=[
            ["CASE No.", "品名", "长", "宽", "高", "数量", "毛重"],
            ["ZZ-3", "Part A", 1200, 800, 600, 1, 500],
            ["ZZ-3", "Part B", 1200, 800, 600, 1, 505],
        ],
        merges=["F2:F3"],
    )
    result = inspect_bytes(content)
    assert result["summary"]["item_count"] == 1
    assert result["items"][0]["case_id"] == "ZZ-3"
    assert result["items"][0]["total_weight_kg"] == 1005
    assert result["items"][0]["cargo_name"] == "Part A + Part B"


def test_n_same_case_without_a_merged_count_is_two_packages():
    """Two rows repeating one CASE label are two physical packages.

    The footer counts packages per row, so folding these rows would delete a
    carton from the shipment.  This is a demo ``ZY-64`` shape (rows 92
    and 93): identical rows, no merged count cell, 2 packages declared.
    """
    content = _book(rows=[
        ["CASE No.", "品名", "长", "宽", "高", "数量", "毛重"],
        ["ZY-64", "3Y205-9325", 1000, 830, 870, 1, 399],
        ["ZY-64", "3Y205-9325", 1000, 830, 870, 1, 399],
    ])
    result = inspect_bytes(content)
    assert result["summary"]["item_count"] == 2
    assert [i["case_id"] for i in result["items"]] == ["ZY-64", "ZY-64"]
    assert any(i["code"] == "SAME_CASE_SEPARATE_PACKAGES" for i in result["issues"])
    packages = result["packages"]
    assert len(packages) == 2
    assert len({p["physical_package_id"] for p in packages}) == 2
    assert len({p["cargo_id"] for p in packages}) == 2


def test_n_duplicate_codes_are_reported():
    content = _book(rows=[
        ["编号", "品名", "长", "宽", "高", "数量", "单重"],
        ["A1", "One", 1000, 500, 400, 1, 80],
        ["A1", "Two", 1000, 500, 400, 1, 90],
    ])
    result = inspect_bytes(content)
    assert any(i["code"] == "DUPLICATE_CARGO_CODE" for i in result["issues"])


def test_o_missing_dimension_is_blocking():
    content = _book(rows=[
        ["编号", "品名", "长", "宽", "高", "数量", "单重"],
        ["A1", "Box", 1200, None, 600, 1, 80],
    ])
    result = inspect_bytes(content)
    assert result["summary"]["blocking_count"] == 1
    assert any(i["code"] == "MISSING_DIMENSION" for i in result["issues"])


def test_p_template_can_be_saved_and_reused(app_env):
    content = _book(rows=[
        ["编号", "品名", "长", "宽", "高", "数量", "单重"],
        ["A1", "Box", 1200, 800, 600, 10, 80],
    ])
    inspected = app_env.post("/api/v1/loading/excel/inspect",
                             files={"file": ("cargo.xlsx", content,
                                             "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")})
    assert inspected.status_code == 200, inspected.text
    preview = inspected.json()["data"]
    mapping = {k: v["column"] for k, v in preview["mapping"].items()}
    saved = app_env.post("/api/v1/loading/excel/templates", json={
        "name": "测试标准模板", "structure_hash": preview["structure_hash"],
        "sheet_name": preview["selected_sheet"], "header_row": preview["header_row"],
        "mapping": mapping,
    })
    assert saved.status_code == 201, saved.text
    template_id = saved.json()["data"]["template_id"]
    reused = app_env.post("/api/v1/loading/excel/inspect",
                          files={"file": ("cargo.xlsx", content,
                                          "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
                          data={"template_id": template_id})
    assert reused.status_code == 200, reused.text
    assert reused.json()["data"]["mapping"]["length_mm"]["column"] == "C"

    automatic = app_env.post("/api/v1/loading/excel/inspect",
                             files={"file": ("cargo.xlsx", content,
                                             "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")})
    assert automatic.status_code == 200, automatic.text
    assert automatic.json()["data"]["applied_template"]["template_id"] == template_id


def test_q_auto_detect_new_template():
    content = _book(rows=[
        ["Unknown header"], ["Any customer title"],
        ["Ref", "Goods", "Carton L", "Carton W", "Carton H", "Packing Qty", "Weight per carton"],
        ["X-1", "New item", 1200, 800, 600, 2, 70],
    ])
    result = inspect_bytes(content)
    assert result["ok"] is True
    assert result["summary"]["package_count"] == 2
    assert result["items"][0]["width_mm"] == 800


def test_r_quantity_expansion_and_total_weight():
    content = _book(rows=[
        ["编号", "品名", "长", "宽", "高", "数量", "单重"],
        ["A1", "Box", 1200, 800, 600, 10, 80],
    ])
    result = inspect_bytes(content)
    item = CargoItem(**result["items"][0])
    packages = to_packages([item], expand_quantity=True)
    assert len(packages) == 10
    assert all(p.gross_weight_kg == 80 for p in packages)
    assert sum(p.gross_weight_kg for p in packages) == 800


def test_sample_real_workbook_80_cases_colors_and_merged_cases():
    if not DEMO.is_file():
        pytest.xfail("NOT_COVERED(REQ_SAMPLE): 示例真实版式样本不在本机（客户原文件不入库）")
    result = inspect_workbook(DEMO.read_bytes(), DEMO.name)
    assert result["summary"]["item_count"] == 80
    assert result["summary"]["package_count"] == 80
    assert result["summary"]["total_weight_kg"] == 47636.9
    assert result["summary"]["blocking_count"] == 0
    by_case = {i["case_id"]: i for i in result["items"]}
    assert by_case["ZZ-3"]["total_weight_kg"] == 1005
    assert by_case["ZZ-3"]["length_mm"] == 1000
    assert by_case["ZZ-3"]["width_mm"] == 830
    assert by_case["ZZ-3"]["height_mm"] == 870
    assert by_case["ZZ-7"]["total_weight_kg"] == 990
    assert by_case["DLLS-1+DLLS-2"]["total_weight_kg"] == 128
    from collections import Counter
    counts = Counter(i["color_group"] for i in result["items"])
    assert counts["rgb:FFFFFF00"] == 24
    assert counts["theme:5:0.8"] == 28
    assert counts[None] == 28


def test_sample_real_api_import(app_env):
    if not DEMO.is_file():
        pytest.xfail("NOT_COVERED(REQ_SAMPLE): 示例真实版式样本不在本机（客户原文件不入库）")
    response = app_env.post(
        "/api/v1/loading/excel/inspect",
        files={"file": (DEMO.name, DEMO.read_bytes(),
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["summary"]["item_count"] == 80
    assert data["summary"]["total_weight_kg"] == 47636.9
    assert data["mapping"]["case_id"]["column"] == "K"
    assert data["mapping"]["quantity"]["column"] == "G"
    assert any(item["case_id"] == "ZZ-3" for item in data["items"])
    assert any(item["case_id"] == "DLLS-1+DLLS-2" for item in data["items"])


def test_s_import_into_existing_packing_engine(app_env):
    content = FIXTURE.read_bytes()
    response = app_env.post(
        "/api/v1/loading/excel/import",
        files={"file": ("sample.xlsx", content,
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        data={"container_code": "40HC",
              "strategy_json": json.dumps({"strategy_code": "TWO_LAYER_WEIGHT_AWARE"})},
    )
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["preview"]["summary"]["package_count"] == 22
    # The confirmed 40HC (11800x2350x2650) is smaller than the box the earlier
    # 22-of-22 figure was recorded against, so two boxes come back unplaced.  The
    # import step is unharmed: it still reads all 22, and the plan says plainly
    # which two do not fit instead of pretending they do.
    assert data["plan"]["summary"]["placed_count"] == 20
    assert data["plan"]["summary"]["unplaced_count"] == 2
