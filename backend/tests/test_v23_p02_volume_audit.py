"""Phase V2.3-P02: the three volume totals, and where 13.30 m³ comes from.

SampleShipper's sheet declares 28.87 m³ in M19, the parser computes 28.87 m³ of
physical boxes, and the row sum says 42.17 m³.  This suite holds the parser to
naming the five cells that make up the difference, instead of leaving the
operator with an unexplained 13.30.

Demo is the control: no footer total at all, one box holding two goods
lines, and the same mechanism producing 0.9756 m³.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.services.loading import cargo_adapter

SAMPLES = Path(__file__).resolve().parents[2] / "samples"
SAMPLE_SHIPPER = SAMPLES / "示例货主 货物信息（11.8船期）.xlsx"
DEMO = SAMPLES / "PL-示例贸易-2026029(2).xlsx"

needs_samples = pytest.mark.skipif(
    not (SAMPLE_SHIPPER.is_file() and DEMO.is_file()),
    reason="需要 samples/ 下的两个真实样本",
)


def _shipment(path: Path):
    return cargo_adapter.parse_document(path.read_bytes(), path.name)


@needs_samples
def test_sample_shipper_keeps_declared_physical_and_row_totals_apart():
    recon = _shipment(SAMPLE_SHIPPER).volume_reconciliation()

    assert recon["shipment_declared_volume_total_m3"] == pytest.approx(28.87, abs=1e-6)
    assert recon["shipment_declared_volume_cell"] == "M19"
    assert recon["physical_package_volume_total_m3"] == pytest.approx(28.87, abs=1e-6)
    assert recon["source_row_volume_total_m3"] == pytest.approx(42.17, abs=1e-6)

    assert recon["declared_vs_physical_status"] == "DECLARED_AGREES_WITH_PHYSICAL"
    assert recon["volume_reconciliation_status"] == "ROW_SUM_OVERCOUNTS_MULTI_LINE_PACKAGES"
    assert recon["volume_reconciliation_difference_m3"] == pytest.approx(13.3, abs=1e-6)


@needs_samples
def test_the_13_30_is_five_merged_cells_not_a_rounding_error():
    """Each extra unit is one box counted once per goods line under it."""
    recon = _shipment(SAMPLE_SHIPPER).volume_reconciliation()
    groups = recon["counted_twice_groups"]

    assert [(item["cell"], tuple(item["line_rows"]), item["extra_m3"]) for item in groups] == [
        ("M5", (5, 6), 0.57),
        ("M7", (7, 8), 1.02),
        ("M10", (10, 11), 1.04),
        ("M12", (12, 13), 8.22),
        ("M16", (16, 17), 2.45),
    ]
    assert sum(item["extra_m3"] for item in groups) == pytest.approx(13.3, abs=1e-6)
    assert recon["row_overcount_m3"] == pytest.approx(13.3, abs=1e-6)
    assert recon["duplicate_row_count"] == 5, "14 条明细 − 9 个物理包装 = 5 条重复计入"
    # The merged cell covers two detail rows; each text names both.
    assert all(item["line_count"] == 2 for item in groups)


@needs_samples
def test_sample_has_no_declared_total_and_one_box_with_two_lines():
    recon = _shipment(DEMO).volume_reconciliation()

    assert recon["shipment_declared_volume_total_m3"] is None
    assert recon["declared_vs_physical_status"] == "NOT_DECLARED"
    assert recon["physical_package_volume_total_m3"] == pytest.approx(54.501234, abs=1e-6)
    assert recon["source_row_volume_total_m3"] == pytest.approx(55.476834, abs=1e-6)
    assert recon["volume_reconciliation_difference_m3"] == pytest.approx(0.9756, abs=1e-6)
    # Two shapes, two numbers: ZZ-3 holds two goods lines in one box, and the
    # DLLS pair shares one carton between two groups.  Only the first is visible
    # group-by-group, which is why the attribution groups by count anchor.
    assert [(item["group_key"], item["extra_m3"], item["reason"])
            for item in recon["counted_twice_groups"]] == [
        ("ZZ-3", 0.7221, "multi_line_package"),
        ("DLLS-1", 0.2535, "shared_package_family"),
    ]
    assert sum(item["extra_m3"] for item in recon["counted_twice_groups"]) \
        == pytest.approx(0.9756, abs=1e-6)
    assert recon["duplicate_row_count"] == 2, "82 条明细 − 80 件物理包装 = 2"


@needs_samples
def test_a_declared_total_that_disagrees_is_reported_not_reconciled():
    """The footer is evidence.  It is never overwritten to match our arithmetic."""
    shipment = _shipment(SAMPLE_SHIPPER)
    shipment.declared["volume_total"] = 30.0

    recon = shipment.volume_reconciliation()

    assert recon["shipment_declared_volume_total_m3"] == 30.0
    assert recon["declared_vs_physical_status"] == "DECLARED_DIFFERS_FROM_PHYSICAL"
    # Nothing was levelled: the computed totals are exactly what the boxes give.
    assert recon["physical_package_volume_total_m3"] == pytest.approx(28.87, abs=1e-6)
    assert recon["source_row_volume_total_m3"] == pytest.approx(42.17, abs=1e-6)


@needs_samples
def test_the_summary_carries_all_three_totals_to_the_page(app_env):
    """What the panel shows is the server's numbers, not a client subtraction."""
    response = app_env.post(
        "/api/v1/loading/excel/inspect",
        files={"file": (SAMPLE_SHIPPER.name, SAMPLE_SHIPPER.read_bytes(),
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert response.status_code == 200, response.text
    summary = response.json()["data"]["summary"]

    assert summary["physical_package_volume_total_m3"] == pytest.approx(28.87, abs=1e-6)
    assert summary["source_row_volume_total_m3"] == pytest.approx(42.17, abs=1e-6)
    assert summary["shipment_declared_volume_total_m3"] == pytest.approx(28.87, abs=1e-6)
    assert summary["volume_row_overcount_m3"] == pytest.approx(13.3, abs=1e-6)
    assert summary["volume_duplicate_group_count"] == 5
    assert summary["declared_vs_physical_status"] == "DECLARED_AGREES_WITH_PHYSICAL"
