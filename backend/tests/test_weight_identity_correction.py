"""Phase A/B-Correction: identities, VERIFIED objects, units and real templates."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from app.services.loading import cargo_adapter, line_weight as lw  # noqa: E402
from app.services.loading import weight_semantics as ws  # noqa: E402
from app.services.loading.manifest import CargoPackage  # noqa: E402

PL036 = "samples/PL-示例贸易-2026036.xlsx"
PL029 = "samples/PL-示例贸易-2026029(2).xlsx"
YQD = "pl ci model/元启达国际贸易-箱单发票报关单.xlsx"
YK = "pl ci model/勇坤实业-箱单发票报关单.xlsx"
JY = "pl ci model/俊衣 发票箱单 2026.09.13 目的港单据 名古屋海运.xls"
SH = "pl ci model/营口圣合 箱单发票-YKSI202610.22 起运港.xlsx"


def _load(rel):
    path = ROOT / rel
    return cargo_adapter.parse_document(path.read_bytes(), path.name)


def _bridged(rel):
    shipment = _load(rel)
    packages, book = cargo_adapter.adapt_packages_with_weights(shipment)
    return shipment, packages, book


# ---------------------------------------------------------------- H1 identity
def test_one_physical_package_holds_multiple_line_facts():
    shipment, packages, book = _bridged(PL036)
    zz1 = next(p for p in packages if p.case_id == "ZZ-1")
    refs = zz1.line_weight_fact_refs
    assert len(refs) == 2
    assert all(f"#{15}#" in ref or f"#{16}#" in ref for ref in refs)
    assert {next(f for f in book.line_facts if f.line_id == ref).physical_package_id
            for ref in refs} == {zz1.physical_package_id}


def test_two_case_rows_share_one_physical_carton_and_sum_content():
    shipment, packages, book = _bridged(PL029)
    dlls = [p for p in packages if p.case_id == "DLLS-1+DLLS-2"]
    assert len(dlls) == 1
    entry = next(e for e in book.package_identity_index
                 if e["physical_package_id"] == dlls[0].physical_package_id)
    assert set(entry["content_group_ids"]) == {"DLLS-1", "DLLS-2"}
    assert dlls[0].case_content_weight_kg == 128.0  # 64 + 64 from I88/I89
    assert "I88" in (dlls[0].case_content_calc or "")


def test_product_row_number_is_not_a_physical_package_id():
    shipment, packages, book = _bridged(YQD)
    k10 = next(f for f in book.line_facts
               if f.source_sheet == "箱单" and f.source_row == 10)
    assert k10.case_no_resolved == "1"
    assert k10.physical_package_id == k10.physical_package_id
    assert k10.physical_package_id.endswith("#1")
    assert k10.physical_package_id != "1"
    assert k10.physical_package_id not in ("1+2", "6")


def test_content_group_and_physical_package_identities_differ():
    shipment, packages, book = _bridged(YQD)
    k10 = next(f for f in book.line_facts
               if f.source_sheet == "箱单" and f.source_row == 10)
    assert k10.content_group_id == "1"
    assert k10.physical_package_id and k10.content_group_id != k10.physical_package_id
    assert any(e["physical_package_id"] == k10.physical_package_id
               and e["case_id"] == "1+2"
               and set(e["content_group_ids"]) == {"1", "2"}
               for e in book.package_identity_index)


def test_unverifiable_package_sequence_stays_unmatched():
    shipment = _load(PL036)
    packages = cargo_adapter.adapt_packages(shipment)[:2]
    book = lw.extract_case_weights(shipment)
    lw.attach_to_packages(packages, book, shipment)
    assert book.identity_issues[0]["code"] == "PACKAGE_SEQUENCE_COUNT_MISMATCH"
    assert book.package_identity_index == []
    assert all(p.case_content_weight_kg is None for p in packages)


def test_line_gross_never_becomes_package_gross():
    shipment, packages, book = _bridged(YQD)
    k10 = next(f for f in book.line_facts
               if f.source_sheet == "箱单" and f.source_row == 10)
    assert k10.gross_object == lw.GROSS_OBJECT_LINE
    assert k10.gw_raw_kg == 11.5
    assert not [g for g in book.case_gross if g.semantics == lw.VERIFIED_GW]
    assert all(p.case_gross_semantics is None for p in packages)


# ------------------------------------------------------------- H2 VERIFIED_GW
def test_package_count_none_cannot_verify():
    sem, method, obj = lw._semantics_for_line(
        None, None, None, 12.0, "group_total_declared", {}, None,
        package_count=None, package_count_source=lw.PACKAGE_COUNT_UNSTATED)
    assert sem == lw.ESTIMATED_GW
    assert method
    assert obj == lw.GROSS_OBJECT_GROUP


def test_line_gross_and_group_gross_are_not_package_gross():
    shipment, packages, book = _bridged(YQD)
    assert all(g.gross_object != lw.GROSS_OBJECT_PACKAGE
               for g in book.case_gross)
    yk = lw.extract_case_weights(_load(YK))
    assert all(g.gross_object == lw.GROSS_OBJECT_GROUP for g in yk.case_gross)


def test_unknown_measure_object_cannot_verify_and_source_cell_survives():
    shipment = _load(YQD)
    book = lw.extract_case_weights(shipment)
    k10 = next(f for f in book.line_facts
               if f.source_sheet == "箱单" and f.source_row == 10)
    assert k10.source_cells["gw"] == "箱单!K10"
    assert k10.source_cells["total_w"] == "箱单!I10"
    assert k10.weight_basis_raw == "gross_group_total_single_package"
    assert k10.weight_semantics == lw.ESTIMATED_GW


def test_verified_requires_package_gross_and_kg_unit():
    book = lw.extract_case_weights(_load(SH))
    verified = [g for g in book.case_gross if g.semantics == lw.VERIFIED_GW]
    assert len(verified) == 3
    assert all(g.gross_object == lw.GROSS_OBJECT_PACKAGE for g in verified)
    assert {g.gross_weight_kg for g in verified} == {910.16, 12403.44, 9511.65}


# ------------------------------------------------------------------- H3 units
@pytest.mark.parametrize("value,unit,expected", [
    (1.0, "kg", 1.0), (1000.0, "g", 1.0),
    (1.0, "t", 1000.0), (2.0, "lb", 0.90718474),
])
def test_mass_conversion_kg_g_t_lb(value, unit, expected):
    converted, canonical, method = ws.normalise_mass(value, unit)
    assert canonical == {"kg": "kg", "g": "g", "t": "t", "lb": "lb"}[unit]
    assert converted == pytest.approx(expected)
    assert method == "cell_unit"


def test_missing_and_unknown_units_never_become_kg():
    assert ws.normalise_mass(12.0)[0] is None
    converted, unit, method = ws.normalise_mass(12.0, "furlong")
    assert converted is None and unit == ws.WEIGHT_UNIT_UNKNOWN
    assert method == "unrecognised_unit"
    book = lw.extract_case_weights(_load(JY))
    facts = [f for f in book.line_facts if f.weight_value_raw is not None]
    assert facts and all(f.gw_raw_kg is None
                         and f.normalized_weight_unit == ws.WEIGHT_UNIT_UNKNOWN
                         for f in facts)
    assert {f.weight_value_raw for f in facts} == {13.0, 70.0, 30.0}


def test_weight_unit_is_not_taken_from_quantity_unit():
    book = lw.extract_case_weights(_load(PL029))
    fact = next(f for f in book.line_facts if f.source_row == 8)
    assert fact.normalized_weight_unit == "kg"
    assert fact.normalized_quantity_unit == "PCS"
    assert fact.quantity_unit_raw == "pcs"
    assert fact.nw_per_piece_kg == 44.5
    assert fact.qty == 20.0


# ---------------------------------------------------------- H4 real templates
def test_yuanqida_k10_k11_facts_are_preserved_without_wrong_attachment():
    shipment, packages, book = _bridged(YQD)
    for row, value in ((10, 11.5), (11, 10.0)):
        fact = next(f for f in book.line_facts
                    if f.source_sheet == "箱单" and f.source_row == row)
        assert fact.weight_value_raw == value
        assert fact.source_cells["gw"] == f"箱单!K{row}"
    assert not any(p.case_gross_semantics is not None for p in packages)


def test_yuanqida_case6_estimate_not_spread_to_30_packages():
    shipment, packages, book = _bridged(YQD)
    case6 = [p for p in packages if p.case_id == "6"]
    assert len(case6) == 30
    assert all(p.case_gross_semantics is None
               and p.case_gross_estimation_method is None for p in case6)
    gross6 = book.gross_by_case()["6"]
    assert gross6.semantics == lw.ESTIMATED_GW
    assert gross6.gross_weight_kg is None
    assert gross6.physical_package_id is None


def test_demo2026001_true_three_layer_counts():
    shipment, packages, book = _bridged(PL029)
    assert sum(len(g.lines) for g in shipment.groups) == 82
    assert len(shipment.groups) == 81
    assert len(packages) == 80
    assert len(book.line_facts) == 82
    assert len(book.case_content) == 81
    dlls = next(p for p in packages if p.case_id == "DLLS-1+DLLS-2")
    assert dlls.physical_package_id


def test_old_adapt_packages_behaviour_unchanged():
    shipment = _load(PL036)
    plain = cargo_adapter.adapt_packages(shipment)
    before = [(p.cargo_id, p.case_id, p.gross_weight_kg, p.net_weight_kg,
               p.planning_mass_kg, p.planning_mass_basis) for p in plain]
    enriched, _book = cargo_adapter.adapt_packages_with_weights(shipment)
    after = [(p.cargo_id, p.case_id, p.gross_weight_kg, p.net_weight_kg,
              p.planning_mass_kg, p.planning_mass_basis) for p in enriched]
    assert before == after
    # 示例档案把该列读作毛重：数值照旧 890，落在毛重字段，净重留空。
    assert all(p.gross_weight_kg == 890.0 and p.net_weight_kg is None
               for p in plain[:7])


def test_original_numeric_fields_not_modified_by_new_module():
    shipment = _load(SH)
    originals = [(p.gross_weight_kg, p.net_weight_kg, p.planning_mass_kg)
                 for p in cargo_adapter.adapt_packages(shipment)]
    enriched, _ = cargo_adapter.adapt_packages_with_weights(shipment)
    assert [(p.gross_weight_kg, p.net_weight_kg, p.planning_mass_kg)
            for p in enriched] == originals
