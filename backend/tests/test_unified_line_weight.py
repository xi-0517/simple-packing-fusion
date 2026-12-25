"""Unified line-level weight extraction and CASE aggregation (Phase A/B).

Locks the user's accepted rules without touching any solver:
* every original detail line survives with a source cell;
* same CASE No. -> sum, never max;
* TOTAL.W == N.W x qty -> CONTENT_NET, never VERIFIED_GW;
* per-package G.W. -> VERIFIED_GW; group total / count -> ESTIMATED_GW;
* subtotal/duplicate rows are excluded before aggregation.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from app.services.loading import cargo_adapter, line_weight as lw
from app.services.loading import weight_semantics as ws

ROOT = Path(__file__).resolve().parents[2]


def _load(rel: str):
    path = ROOT / rel
    return cargo_adapter.parse_document(path.read_bytes(), path.name)


def _book(rel: str, template_config=None):
    return lw.extract_case_weights(_load(rel), template_config)


PL = "samples/PL-示例贸易-2026036.xlsx"
SH = "pl ci model/营口圣合 箱单发票-YKSI202610.22 起运港.xlsx"
YK = "pl ci model/勇坤实业-箱单发票报关单.xlsx"
YQD = "pl ci model/元启达国际贸易-箱单发票报关单.xlsx"
JY = "pl ci model/俊衣 发票箱单 2026.09.13 目的港单据 名古屋海运.xls"
XT = "pl ci model/星霆 神户 箱单发票2026001(1).xls"


# --- acceptance 1: every original detail line traceable ---
def test_sample_all_57_detail_lines_preserved():
    book = _book(PL)
    assert len(book.line_facts) == 57
    for fact in book.line_facts:
        assert fact.source_row > 0
        assert f"#{fact.source_row}#" in fact.line_id
        assert fact.source_cells  # at least one source cell retained


# --- acceptance 2: same CASE No. summed, incl. the three multi-line cases ---
def test_sample_54_cases_and_multiline_sums():
    book = _book(PL)
    assert len(book.case_content) == 54
    by_case = book.content_by_case()
    assert by_case["ZZ-1"].content_weight_kg == 664.0
    assert by_case["ZZ-6"].content_weight_kg == 855.0
    assert by_case["ZY-18"].content_weight_kg == 189.0
    assert by_case["ZZ-1"].aggregation_rule == lw.AGG_SUM
    assert "I15" in by_case["ZZ-1"].calc_expression
    assert "I16" in by_case["ZZ-1"].calc_expression


def test_sample_content_total_and_no_gross_layer():
    book = _book(PL)
    assert round(sum(c.content_weight_kg or 0 for c in book.case_content), 2) == 34569.9
    assert not book.case_gross  # no per-package G.W. anywhere in the source


# --- acceptance 4/5: TOTAL.W -> CONTENT_NET, never converted to G.W. ---
def test_sample_total_w_is_content_net_from_proven_relation():
    book = _book(PL)  # no template declaration: weak signal must still be correct
    assert all(c.semantics == lw.CONTENT_NET for c in book.case_content)
    assert all(not ws.is_verified_gross(lw.CONTENT_NET)
               for _ in book.case_content)


def test_template_map_can_declare_content_net_bound_to_sheet():
    cfg = {"weight_template_map": {
        "template_id": "PL",
        "match": {"sheet": "示例箱单", "header_row": 7},
        "case_continuation": "inherit",
        "fields": {"total_w": {"canonical": "line_net_weight",
                               "semantics": lw.CONTENT_NET}},
    }}
    book = _book(PL, cfg)
    assert book.template_id == "PL"
    assert all(c.semantics == lw.CONTENT_NET for c in book.case_content)


def test_template_map_not_applied_when_sheet_differs():
    cfg = {"weight_template_map": {
        "template_id": "WRONG", "match": {"sheet": "另一个表"}, "fields": {}}}
    book = _book(PL, cfg)
    assert book.template_id is None


# --- acceptance 7: genuine per-package G.W. -> VERIFIED_GW ---
def test_shenghe_per_package_gw_verified():
    book = _book(SH)
    verified = [g for g in book.case_gross if g.semantics == lw.VERIFIED_GW]
    assert len(verified) == 3
    values = {g.gross_weight_kg for g in verified}
    assert values == {910.16, 12403.44, 9511.65}
    assert all(g.gross_weight_kg is not None for g in verified)


def test_junyi_and_xingting_keep_only_real_per_package_gw():
    """Correction: a bare ``G.W`` header is not a kg declaration.

    Phase A/B assumed kg for Junyi's unit-less ``G.W`` column.  The Correction
    keeps the raw cell but refuses to invent ``*_kg`` or VERIFIED_GW from it.
    Xingting's sheet does state KG for its one declared gross, so it stays.
    """
    junyi = _book(JY)
    assert not any(g.semantics == lw.VERIFIED_GW for g in junyi.case_gross)
    gw_facts = [f for f in junyi.line_facts if f.weight_value_raw is not None]
    assert {f.weight_value_raw for f in gw_facts} == {13.0, 70.0, 30.0}
    assert all(f.normalized_weight_unit == ws.WEIGHT_UNIT_UNKNOWN
               and f.gw_raw_kg is None for f in gw_facts)

    xingting = _book(XT)
    verified = {g.gross_weight_kg for g in xingting.case_gross
                if g.semantics == lw.VERIFIED_GW}
    assert verified == {17784.58}
    assert all(f.weight_semantics in (lw.CONTENT_MISSING, lw.CONTENT_UNLABELLED)
               for f in xingting.line_facts if f.gw_raw_kg is None)


# --- acceptance 3/6: group total / count -> ESTIMATED_GW, never VERIFIED ---
def test_yongkun_group_gross_is_estimated_not_verified():
    book = _book(YK)
    assert not any(g.semantics == lw.VERIFIED_GW for g in book.case_gross)
    estimated = [g for g in book.case_gross if g.semantics == lw.ESTIMATED_GW]
    assert estimated
    assert all(g.estimation_method == "group_gross_divided_by_package_count_legacy"
               for g in estimated)
    assert all(g.gross_weight_kg is None for g in estimated)


def test_yuanqida_keeps_line_gross_facts_without_false_verified_or_attachment():
    """K10/K11 are LINE_GROSS inside the compound carton ``1+2``.

    Phase A/B promoted them to VERIFIED_GW and case 6's group estimate was
    attached to 30 CargoPackages.  The Correction keeps the raw cell facts,
    refuses the promotion, and never attaches an estimate to a package.
    """
    from app.services.loading import cargo_adapter

    shipment = _load(YQD)
    book = lw.extract_case_weights(shipment)
    assert not any(g.semantics == lw.VERIFIED_GW for g in book.case_gross)
    k10 = next(f for f in book.line_facts if f.source_sheet == "箱单" and f.source_row == 10)
    k11 = next(f for f in book.line_facts if f.source_sheet == "箱单" and f.source_row == 11)
    assert (k10.weight_value_raw, k11.weight_value_raw) == (11.5, 10.0)
    assert k10.source_cells["gw"] == "箱单!K10"
    assert k11.source_cells["gw"] == "箱单!K11"
    assert k10.gross_object == lw.GROSS_OBJECT_LINE
    assert k11.gross_object == lw.GROSS_OBJECT_LINE

    packages, book = cargo_adapter.adapt_packages_with_weights(shipment)
    case6 = [p for p in packages if p.case_id == "6"]
    assert len(case6) == 30
    assert all(p.case_gross_semantics is None for p in case6)
    assert all(p.case_gross_estimation_method is None for p in case6)
    assert not book.unmatched_package_ids  # identities resolved, weights not attached



# --- acceptance 3: no cabinet-level difference spreading anywhere ---
def test_no_cabinet_difference_allocation_values():
    book = _book(PL)
    values = {c.content_weight_kg for c in book.case_content}
    assert 920.769 not in values and 610.769 not in values


# --- acceptance: subtotal / duplicate rows excluded, not double counted ---
def test_subtotal_and_duplicate_rows_detected_and_excluded():
    book = _book(YK)
    codes = {i["code"] for i in book.detected_issues}
    assert "SUBTOTAL_ROW_EXCLUDED" in codes
    assert "DUPLICATE_ROW_EXCLUDED" in codes
    excluded = {f.line_id for f in book.line_facts if f.is_subtotal or f.is_duplicate}
    assert excluded  # flagged in the immutable fact layer
    included = {line_id for c in book.case_content for line_id in c.line_ids}
    assert not (excluded & included)  # but never counted in any CASE aggregation


def test_sample_no_false_subtotal_or_duplicate():
    book = _book(PL)
    assert not any(f.is_subtotal or f.is_duplicate for f in book.line_facts)
    assert not book.unassigned_line_ids


# --- different semantics never silently summed ---
def test_mixed_semantics_are_not_summed_into_one_authority():
    facts = [
        lw.LineWeightFact(
            line_id="f1", source_file="x", source_sheet="S", source_row=1,
            cargo_name="a", case_no_raw="C1", case_no_resolved="C1",
            case_key="C1", case_no_fallback=False,
            nw_per_piece_kg=None, nw_line_kg=10.0, total_w_kg=10.0,
            gw_raw_kg=None, piece_weight_kg=None, qty=None, unit="kg",
            weight_semantics=lw.CONTENT_NET, estimation_method=None,
        ),
        lw.LineWeightFact(
            line_id="f2", source_file="x", source_sheet="S", source_row=2,
            cargo_name="b", case_no_raw="C1", case_no_resolved="C1",
            case_key="C1", case_no_fallback=False,
            nw_per_piece_kg=None, nw_line_kg=None, total_w_kg=None,
            gw_raw_kg=12.0, piece_weight_kg=None, qty=None, unit="kg",
            weight_semantics=lw.VERIFIED_GW, estimation_method=None,
        ),
    ]
    cases, _ = lw.aggregate_case_content(facts)
    assert cases[0].semantics == lw.CONTENT_MIXED
    assert cases[0].content_weight_kg is None


# --- Manifest bridge: provenance attached, existing weights untouched ---
def test_manifest_bridge_attaches_provenance_without_changing_weights():
    shipment = _load(PL)
    packages = cargo_adapter.adapt_packages(shipment)
    before = [(p.gross_weight_kg, p.net_weight_kg, p.planning_mass_kg)
              for p in packages]
    enriched, book = cargo_adapter.adapt_packages_with_weights(shipment)
    after = [(p.gross_weight_kg, p.net_weight_kg, p.planning_mass_kg)
             for p in enriched]
    assert before == after  # no numeric weight changed
    assert len(book.line_facts) == 57
    zz1 = next(p for p in enriched if p.case_id == "ZZ-1")
    assert zz1.case_content_weight_kg == 664.0
    assert zz1.case_content_semantics == lw.CONTENT_NET
    assert "I15" in (zz1.case_content_calc or "")


# --- Unit conversion: a canonical unit in the header position still converts ---
def test_canonical_mass_unit_from_the_header_is_converted():
    """Regression: "毛重(t)" became "t" upstream and was then read as kilograms.

    ``manifest._header_unit`` normalises the header to a canonical unit before
    the factor lookup, so the header position has to accept canonical spellings
    too.  Reading 0.1 t as 0.1 kg is a 1000x understatement that no downstream
    check catches, because the number itself stays plausible.
    """
    assert ws.normalise_mass(0.1, None, "t")[0] == 100.0
    assert ws.normalise_mass(0.1, None, "ton")[0] == 100.0
    assert ws.normalise_mass(5000, None, "lb")[0] == pytest.approx(2267.96, rel=1e-4)
    # A unit that is not a canonical spelling stays unknown -- no guessing.
    value, unit, method = ws.normalise_mass(1.0, None, "毛重(t)")
    assert value is None and unit == ws.WEIGHT_UNIT_UNKNOWN
