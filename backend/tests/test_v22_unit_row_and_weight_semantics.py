"""Units written outside the header, and the weight meanings they decide.

The universal core used to read only header text.  On the Demo packing list
that produced 81 empty groups with no weight at all, because the sheet states
its units in a column beside every number ("44.5 | KG/PC | 20 | PCS") rather
than in the header.  These tests pin the three ways a sheet can state a unit,
the meaning each unit gives a column, and the two real files that must keep
working afterwards.

Every synthetic sheet below is built at test time; nothing here is derived from
the real files' names, sheet names or coordinates.
"""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

import pytest
from openpyxl import Workbook

from app.services.loading.cargo_parser import (
    _unit_from_header, _unit_token, parse_workbook, to_cargo_packages,
)

SAMPLES = Path(__file__).resolve().parents[2] / "samples"
DEMO = SAMPLES / "PL-示例贸易-2026029(2).xlsx"
SAMPLE_SHIPPER = SAMPLES / "示例货主 货物信息（11.8船期）.xlsx"


def build(rows: list[list], merges: list[str] | None = None) -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "1"
    for row in rows:
        sheet.append(row)
    for span in merges or []:
        sheet.merge_cells(span)
    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def parse(rows: list[list], merges: list[str] | None = None):
    return parse_workbook(build(rows, merges), "synthetic.xlsx")


# --------------------------------------------------------------------------
# Reading one cell as a unit
# --------------------------------------------------------------------------

@pytest.mark.parametrize("text,normalized,kind", [
    ("KG/PC", "kg/pc", "weight"),
    ("KG/PKG", "kg/pkg", "weight"),
    ("kg", "kg", "weight"),
    ("PCS", "pcs", "count"),
    ("PKG", "pkg", "packing"),
    ("CTNS", "pkg", "packing"),
    ("CBM", "cbm", "volume"),
    ("MM", "mm", "length"),
])
def test_a_unit_cell_is_read_as_a_unit(text, normalized, kind):
    token = _unit_token(text)
    assert token is not None, text
    assert token[0] == normalized and token[1] == kind


@pytest.mark.parametrize("text", [
    "KG-1234",          # a product code
    "1360*780*530",     # a size
    "44.5",             # a number
    "CULTIVATER PARTS", # prose
    "",
])
def test_a_number_or_a_code_is_not_a_unit(text):
    assert _unit_token(text) is None


def test_a_unit_written_inside_the_header_is_found():
    assert _unit_from_header("净重 kg/台")[:2] == ("kg/pc", "weight")
    assert _unit_from_header("毛重 kg")[:2] == ("kg", "weight")
    assert _unit_from_header("体积/箱 M3")[:2] == ("cbm", "volume")
    assert _unit_from_header("QTY.PER CASE") is None


# --------------------------------------------------------------------------
# 1. One header row plus a unit row
# --------------------------------------------------------------------------

UNIT_ROW_SHEET = [
    ["品名", "N.W", "QTY", "PKG", "尺寸"],
    [None, "KG/PC", "PCS", "PKG", None],          # the unit row
    ["A-1", 12.5, 8, 1, "1000*800*600"],
    ["A-2", 3.2, 100, 1, "800*600*500"],
    ["TOTAL:", None, 108, 2, None],
]


def test_a_unit_row_decides_the_weight_and_the_count_columns():
    shipment = parse(UNIT_ROW_SHEET)
    assert shipment.mapping["piece_net_weight"]["column"] == "B"
    assert shipment.mapping["piece_net_weight"]["normalized_unit"] == "kg/pc"
    assert shipment.mapping["item_quantity"]["column"] == "C"
    assert shipment.mapping["package_count"]["column"] == "D"

    first = shipment.groups[0]
    assert first.lines[0].piece_net_weight_kg == 12.5
    assert first.lines[0].item_quantity == 8.0
    assert first.package_count == 1
    # Per piece × pieces is the line total; the total is not multiplied again.
    assert first.net_weight_total_kg == 100.0


def test_a_unit_row_is_never_counted_as_cargo():
    shipment = parse(UNIT_ROW_SHEET)
    totals = shipment.totals()
    assert totals["cargo_item_line_count"] == 2, "两条明细，单位行不算货物"
    assert totals["package_group_count"] == 2
    assert totals["item_quantity"] == 108


# --------------------------------------------------------------------------
# 2. Merged multi-column header plus a unit row
# --------------------------------------------------------------------------

MERGED_HEADER_SHEET = [
    ["品名", "N.W", None, "QTY", "件数"],
    [None, "KG/PC", "KG", "PCS", "PKG"],
    ["A-1", 9.5, 190, 20, 2],
    ["A-2", 4.0, 200, 50, 2],
    ["TOTAL:", None, 390, 70, 4],
]


def test_a_header_merged_across_two_columns_is_split_by_its_unit_row():
    """One "N.W" spans KG/PC and KG: the unit row is the only thing telling them apart."""
    shipment = parse(MERGED_HEADER_SHEET, merges=["B1:C1"])
    assert shipment.mapping["piece_net_weight"]["column"] == "B"
    assert shipment.mapping["line_net_weight"]["column"] == "C"
    assert shipment.mapping["item_quantity"]["column"] == "D"
    assert shipment.mapping["package_count"]["column"] == "E"

    totals = shipment.totals()
    assert totals["net_weight_kg"] == 390.0, "行净重合计直接取用，不再乘数量"
    assert totals["item_quantity"] == 70
    assert totals["package_count"] == 4


# --------------------------------------------------------------------------
# 3. Units inside a merged data cell are inherited by the block
# --------------------------------------------------------------------------

MERGED_UNIT_SHEET = [
    ["NO", "品名", "N.W", None, "QTY", None, "尺寸"],
    ["1", "A-1", 10.0, "KG/PC", 20, "PCS", "1000*800*600"],
    ["1", "A-2", 5.0, None, 10, None, None],
    ["2", "B-1", 2.0, None, 40, None, "900*700*500"],
    ["TOTAL:", None, None, None, 70, None, None],
]


def test_a_merged_unit_cell_states_the_unit_for_its_whole_block():
    shipment = parse(MERGED_UNIT_SHEET,
                     merges=["D2:D4", "F2:F4", "A2:A3", "G2:G3"])
    assert shipment.mapping["piece_net_weight"]["column"] == "C"
    assert shipment.mapping["piece_net_weight"]["normalized_unit"] == "kg/pc"
    assert shipment.mapping["item_quantity"]["column"] == "E"

    first = shipment.groups[0]
    assert len(first.lines) == 2
    assert first.lines[1].piece_net_weight_kg == 5.0, "第二条明细仍有自己的单件净重"
    assert first.net_weight_total_kg == 250.0, "10×20 + 5×10"
    assert first.package_count == 1


# --------------------------------------------------------------------------
# 4/5. KG/PC versus KG/PKG, and per-piece versus line total
# --------------------------------------------------------------------------

WEIGHT_KINDS_SHEET = [
    ["品名", "N.W", "G.W", "TOTAL.W"],
    [None, "KG/PC", "KG/PKG", "KG"],
    ["A-1", 10.0, 110.0, 100.0],
    ["A-2", 4.0, 48.0, 160.0],
]


def test_per_piece_and_per_package_weights_are_different_fields():
    shipment = parse(WEIGHT_KINDS_SHEET)
    assert shipment.mapping["piece_net_weight"]["column"] == "B"
    assert shipment.mapping["package_gross_weight"]["column"] == "C"
    assert shipment.mapping["line_net_weight"]["column"] == "D"

    first = shipment.groups[0]
    assert first.lines[0].piece_net_weight_kg == 10.0
    assert first.net_weight_total_kg == 100.0
    assert first.gross_weight_total_kg == 110.0
    assert first.gross_weight_basis == "per_package_declared"
    # The per-piece column never becomes the shipment weight on its own.
    assert shipment.totals()["net_weight_kg"] == 260.0


def test_the_per_piece_column_is_proved_by_the_line_total():
    """44.5 × 20 = 890 is the witness; a column without it stays unproven."""
    shipment = parse(WEIGHT_KINDS_SHEET)
    group = shipment.groups[0]
    methods = {item.method for item in group.evidence}
    assert "piece_times_quantity_witness" in methods


def test_a_line_total_that_does_not_match_the_pieces_is_reported():
    broken = [
        ["品名", "N.W", "QTY", "TOTAL.W"],
        [None, "KG/PC", "PCS", "KG"],
        ["A-1", 10.0, 5, 999.0],      # 10 × 5 ≠ 999
    ]
    shipment = parse(broken)
    codes = {issue["code"] for issue in shipment.issues}
    assert "WEIGHT_RELATION_MISMATCH" in codes
    # The declared total is kept as written; nothing is recomputed to fit.
    assert shipment.groups[0].net_weight_total_kg == 999.0


# --------------------------------------------------------------------------
# 6. A group gross weight is counted once
# --------------------------------------------------------------------------

GROUP_GROSS_SHEET = [
    ["NO", "品名", "数量", "净重", "毛重", "件数"],
    [None, None, "PCS", "KG", "KG", "PKG"],
    ["1", "A-1", 2, 100, 350, 1],
    ["1", "A-2", 1, 125, None, None],
    ["2", "B-1", 3, 300, 420, 1],
    ["TOTAL:", None, 6, 525, 770, 2],
]


def test_a_group_gross_weight_written_once_is_not_summed_per_line():
    shipment = parse(GROUP_GROSS_SHEET, merges=["E3:E4", "A3:A4"])
    first = shipment.groups[0]
    assert len(first.lines) == 2
    assert first.net_weight_total_kg == 225.0
    assert first.gross_weight_total_kg == 350.0, "组毛重 350，不是 350+350"
    assert shipment.totals()["gross_weight_kg"] == 770.0


def test_a_totals_row_never_becomes_a_package():
    shipment = parse(GROUP_GROSS_SHEET, merges=["E3:E4", "A3:A4"])
    assert shipment.totals()["cargo_item_line_count"] == 3
    assert all(group.group_key != "TOTAL:" for group in shipment.groups)


# --------------------------------------------------------------------------
# 7. The three counts stay three numbers
# --------------------------------------------------------------------------

SHARED_COUNT_SHEET = [
    ["CASE No.", "品名", "QTY", None, "PKG", None, "尺寸"],
    ["C-1", "A-1", 100, "PCS", 1, "PKG", "650*650*600"],
    ["C-2", "B-1", 100, "PCS", None, "PKG", None],
]


def test_two_case_numbers_sharing_one_count_cell_are_one_carton():
    shipment = parse(SHARED_COUNT_SHEET, merges=["E2:E3", "G2:G3"])
    totals = shipment.totals()
    assert totals["cargo_item_line_count"] == 2
    assert totals["package_group_count"] == 2, "两个 CASE 号就是两个组"
    assert totals["physical_package_count"] == 1, "件数单元格合并，是一件"
    assert len(to_cargo_packages(shipment)) == 1
    codes = {issue["code"] for issue in shipment.issues}
    assert "PACKAGE_COUNT_SHARED" in codes, "合并要说明，不能静默"


# --------------------------------------------------------------------------
# 8/10. The real Demo packing list
# --------------------------------------------------------------------------

@pytest.fixture(scope="module")
def sample():
    if not DEMO.exists():
        pytest.skip(f"客户原始样本不在仓库内：{DEMO}")
    return parse_workbook(DEMO.read_bytes(), DEMO.name)


def test_sample_units_are_read_from_the_column_beside_each_number(sample):
    mapping = sample.mapping
    assert mapping["piece_net_weight"]["column"] == "C"
    assert mapping["piece_net_weight"]["unit_raw"] == "KG/PC"
    assert mapping["piece_net_weight"]["mapping_method"] == "unit_says_per_piece"
    assert mapping["item_quantity"]["column"] == "E"
    assert mapping["item_quantity"]["unit_raw"] == "PCS"
    assert mapping["package_count"]["column"] == "G"
    assert mapping["package_count"]["unit_raw"] == "PKG"
    assert mapping["line_net_weight"]["column"] == "I"
    assert mapping["line_net_weight"]["unit_raw"] == "KG"


def test_sample_82_lines_81_groups_80_cartons(sample):
    totals = sample.totals()
    assert totals["cargo_item_line_count"] == 82
    assert totals["package_group_count"] == 81
    assert totals["physical_package_count"] == 80
    assert totals["item_quantity"] == 6942


def test_sample_restores_the_verified_net_weight(sample):
    totals = sample.totals()
    assert totals["net_weight_kg"] == 47636.9
    assert totals["net_weight_kg"] == sample.declared["line_net_weight"], "与表尾 I90 一致"
    assert sample.declared["net_declared"] == 47636.9, "表尾 J94"
    assert sample.declared["gross_declared"] == 49756.9, "表尾 J95"


def test_sample_never_invents_a_gross_weight(sample):
    totals = sample.totals()
    assert totals["gross_weight_kg"] is None, "没有毛重来源，就是没有"
    packages = to_cargo_packages(sample)
    assert len(packages) == 80
    assert all(package.gross_weight_kg is None for package in packages)


def test_sample_plans_on_net_weight(sample):
    packages = to_cargo_packages(sample)
    assert all(package.planning_mass_basis == "net_only" for package in packages)
    assert sum(package.planning_mass_kg for package in packages) == pytest.approx(47636.9)
    assert sum(weight for weight in
               (package.gross_weight_kg for package in packages)
               if weight is not None) == 0


def test_sample_packaging_summary_lines_are_not_cargo(sample):
    assert all(group.group_key not in ("TOTAL:", "TOTAL") for group in sample.groups)
    assert sample.status == "READY", "解析无未决问题"


def test_sample_volume_counts_cartons_not_lines(sample):
    """One carton holding two drawings has one carton's volume, not two."""
    totals = sample.totals()
    assert totals["volume_m3"] == pytest.approx(54.501234, abs=1e-6)
    # The row-by-row sum would be 55.476834: two cartons counted twice.
    assert totals["volume_m3"] < 55.476834


# --------------------------------------------------------------------------
# 9. The SampleShipper booking note must not move
# --------------------------------------------------------------------------

@pytest.fixture(scope="module")
def sample_shipper():
    if not SAMPLE_SHIPPER.exists():
        pytest.skip(f"客户原始样本不在仓库内：{SAMPLE_SHIPPER}")
    return parse_workbook(SAMPLE_SHIPPER.read_bytes(), SAMPLE_SHIPPER.name)


def test_sample_shipper_still_reads_14_9_20_9_4792_5450_2887(sample_shipper):
    totals = sample_shipper.totals()
    assert totals["cargo_item_line_count"] == 14
    assert totals["package_group_count"] == 9
    assert totals["physical_package_count"] == 9
    assert totals["item_quantity"] == 20
    assert totals["net_weight_kg"] == 4792
    assert totals["gross_weight_kg"] == 5450
    assert totals["volume_m3"] == pytest.approx(28.87, abs=0.005)


def test_sample_shipper_units_written_in_the_header_are_kept(sample_shipper):
    """SampleShipper states its units in the header text, not in a unit row."""
    piece = sample_shipper.mapping["piece_net_weight"]
    assert piece["normalized_unit"] == "kg/pc"
    assert "kg" in piece["unit_raw"] and "/台" in piece["unit_raw"]
    assert piece["column"] == "H", "仍是原列，没有被单位逻辑挪走"
    assert sample_shipper.mapping["line_net_weight"]["normalized_unit"] == "kg"
    assert sample_shipper.mapping["group_gross_weight"]["normalized_unit"] == "kg"


def test_sample_shipper_container_text_is_still_unconfirmed(sample_shipper):
    assert sample_shipper.container["token"] == "40f"
    assert sample_shipper.container["container_type_status"] == "NEEDS_CONFIRMATION"


def test_sample_shipper_group_gross_is_counted_once(sample_shipper):
    for group in sample_shipper.groups:
        assert group.gross_weight_total_kg is not None
        assert group.gross_weight_basis == "group_total_declared"
        assert group.gross_weight_total_kg >= group.net_weight_total_kg
