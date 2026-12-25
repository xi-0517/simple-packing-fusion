"""Phase 4: a container's quality report must not claim a shipment-wide check.

The multi-container path used to call ``build_plan([], assigned, ...)``.  Empty
rows meant three things at once: no file-level checks, no declared-total
reconciliation, and no way for the reader to tell either had been skipped.  Now
the row scan reaches every container, but a container is told it holds only a
subset, so the workbook footer (which describes the whole shipment) is not
compared with one container's own total.

These tests pin both halves: the checks really do run when the scope is a whole
shipment, and they really do stand down -- visibly -- for one container of two.
"""

from __future__ import annotations

from app.services.loading.container_specs import get_profile
from app.services.loading.manifest import CargoPackage, CargoRow, CellValue
from app.services.loading.multi_container import coerce_rows, plan_multi_container
from app.services.loading.quality import run_quality_checks


def _package(i: int) -> CargoPackage:
    return CargoPackage(
        cargo_id=f"P{i}", description=f"Carton {i}", package_type="纸箱",
        quantity=1, package_count=1,
        length_mm=1000, width_mm=800, height_mm=700,
        gross_weight_kg=200.0, net_weight_kg=None, can_rotate_90=True,
        stackable=False,
    )


def _rows() -> list[CargoRow]:
    """Two real rows and one shipment footer whose numbers dwarf a single box."""
    detail = CargoRow(sheet="Sheet1", row_index=2, cells={
        "gross_weight": CellValue(raw="200", column_letter="G", header="毛重",
                                  formula=None, cached_missing=True),
    })
    footer = CargoRow(sheet="Sheet1", row_index=30, is_summary=True, cells={
        "gross_weight": CellValue(raw="20000", column_letter="G", header="毛重合计",
                                  formula="=SUM(G3:G30)"),
        "volume": CellValue(raw="100", column_letter="H", header="体积合计"),
        "package_count": CellValue(raw="100", column_letter="I", header="总件数"),
    })
    return [detail, footer]


def _codes(report) -> set[str]:
    return {issue.code for issue in report.issues}


def test_the_shipment_scope_does_compare_against_the_footer():
    """Without this test, standing the check down could just mean deleting it."""
    report = run_quality_checks(_rows(), [_package(1)], get_profile("20GP"))
    codes = _codes(report)
    assert "VOLUME_TOTAL_MISMATCH" in codes
    assert "PACKAGE_COUNT_MISMATCH" in codes
    assert "FORMULA_CACHE_MISSING" in codes
    assert report.source_volume_m3 == 100.0


def test_a_container_subset_stands_down_and_says_so():
    report = run_quality_checks(_rows(), [_package(1)], get_profile("20GP"),
                                packages_are_subset=True)
    codes = _codes(report)
    assert "VOLUME_TOTAL_MISMATCH" not in codes
    assert "PACKAGE_COUNT_MISMATCH" not in codes
    assert "WEIGHT_TOTAL_MISMATCH" not in codes
    # The file-level fact is still checked; only the shipment-level comparison
    # is out of scope.
    assert "FORMULA_CACHE_MISSING" in codes
    assert "SHIPMENT_TOTALS_NOT_COMPARED" in codes
    assert report.source_volume_m3 is None
    assert report.volume_difference_m3 is None


def test_a_footer_audit_warning_is_not_repeated_as_each_container_s_own():
    audit = {"declared": {"net_kg": 20000.0}, "detail": {"net_kg": 400.0},
             "warnings": [{"severity": "warning", "message": "整票合计与明细不一致"}]}
    whole = run_quality_checks([], [_package(1)], get_profile("20GP"), weight_audit=audit)
    subset = run_quality_checks([], [_package(1)], get_profile("20GP"),
                                weight_audit=audit, packages_are_subset=True)
    assert "DATA_RECONCILIATION_WARNING" in _codes(whole)
    assert "DATA_RECONCILIATION_WARNING" not in _codes(subset)


def test_the_multi_plan_carries_rows_into_every_container():
    packages = [_package(i) for i in range(1, 5)]
    result = plan_multi_container(packages, ["20GP", "20GP"], None, None,
                                  rows=[row.to_dict() for row in _rows()])
    scope = result["quality_scope"]
    assert scope["rows_checked"] == 2
    assert scope["scope"] == "PER_CONTAINER_SUBSET"
    assert scope["source_totals_compared"] is False
    assert scope["row_level_checks_run"] is True
    for container in result["containers"]:
        codes = {i["code"] for i in container["quality"]["issues"]}
        assert "FORMULA_CACHE_MISSING" in codes
        assert "SHIPMENT_TOTALS_NOT_COMPARED" in codes
        assert "VOLUME_TOTAL_MISMATCH" not in codes


def test_no_rows_is_reported_as_not_checked_not_as_checked():
    result = plan_multi_container([_package(1)], ["20GP", "20GP"], None, None)
    scope = result["quality_scope"]
    assert scope["rows_checked"] == 0
    assert scope["row_level_checks_run"] is False
    assert scope["source_totals_compared"] is False


def test_a_single_container_plan_is_still_reconciled():
    result = plan_multi_container([_package(1)], ["20GP"], None, None,
                                  rows=[row.to_dict() for row in _rows()])
    scope = result["quality_scope"]
    assert scope["scope"] == "SINGLE_CONTAINER"
    assert scope["source_totals_compared"] is True
    codes = {i["code"] for i in result["containers"][0]["quality"]["issues"]}
    assert "VOLUME_TOTAL_MISMATCH" in codes


def test_coerce_rows_accepts_objects_and_json_without_reparsing():
    original = _rows()
    assert coerce_rows(original) == original
    as_json = [row.to_dict() for row in original]
    assert coerce_rows(as_json) == original
