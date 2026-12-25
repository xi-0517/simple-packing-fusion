"""Focused tests for the additive V3 confirmed-session application service."""

from __future__ import annotations

from decimal import Decimal

import pytest

from app.services.simple_packing.v3_packing_application import (
    build_v351_snapshot,
    confirm_parse_packages,
    normalize_session_package,
    packing_request_for_confirmed_source,
    solve_confirmed_cargo,
)
from app.v3_contracts import ConfirmationError, PackingCandidate


def _real_parser_row() -> dict:
    return {
        "cargo_id": "C1-1",
        "length_mm": 1200.0, "width_mm": 800.0, "height_mm": 900.0,
        "package_count": 2, "gross_weight_kg": 260.0, "net_weight_kg": 240.0,
        "declared_gross_weight_kg": 520.0,
        "gross_weight_basis": "per_package_declared",
        "remarks": "P（双层）", "color_group": "A", "min_exact_stack_layers": 2,
        "source_file": "gate_t1.xlsx", "sheet": "Sheet1", "row_index": 2,
    }


def _solver_result() -> dict:
    return {
        "module": "SIMPLE_PACKING_FULL_LOAD",
        "result_id": "FULLLOAD-V3TEST",
        "rule_version": "R-TEST",
        "stopped": False,
        "cargo_count": 1,
        "request": {
            "container_codes": ["40GP"],
            "container_slots": [{"code": "40GP"}],
            "detected_company": None,
        },
        "rule_snapshot": {"profile_id": "generic", "version": "R-TEST"},
        "result": {
            "per_bin": [{
                "slot": 0, "placed": 1, "count": 1,
                "coords": [{
                    "cargo_id": "C1-1", "x": 0.0, "y": 0.0, "z": 0.0,
                    "length_mm": 1200.0, "width_mm": 800.0, "height_mm": 900.0,
                    "rotated": False, "warnings": [],
                }],
                "unplaced": [],
            }],
        },
        "space": {"per_bin": [{"slot": 0, "floor_utilization": 0.031}]},
        "elapsed_seconds": 0.01,
    }


def test_confirm_parse_packages_accepts_real_per_package_declared_row():
    confirmed = confirm_parse_packages(
        [_real_parser_row()], import_id="SESSION-1", source_file="gate_t1.xlsx")
    assert confirmed.confirmed is True
    assert len(confirmed.packages) == 1
    assert confirmed.packages[0].gross_weight_kg == Decimal("260.0")
    assert confirmed.packages[0].declared_line_total_gross_kg == Decimal("520.0")


def _simple_package_row(semantics: str = "gross") -> dict:
    return {
        "package_id": "SP-1", "cargo_name": "A", "quantity": 1, "pieces": 20.0,
        "length_mm": 1200.0, "width_mm": 800.0, "height_mm": 900.0,
        "weight_kg": 260.0, "weight_semantics": semantics,
        "weight_source": "real.xlsx#Sheet1", "remarks": None,
        "source_refs": [{"file": "real.xlsx", "sheet": "Sheet1", "row": 2}],
    }


def test_simple_package_row_with_verified_gross_can_be_confirmed():
    confirmed = confirm_parse_packages(
        [_simple_package_row("gross")], import_id="SESSION-SP")
    pkg = confirmed.packages[0]
    assert pkg.cargo_id == "SP-1"
    assert pkg.package_count == Decimal("1")
    assert pkg.gross_weight_kg == Decimal("260.0")
    assert normalize_session_package(_simple_package_row("gross"))[
        "_v3_source_weight_semantics"] == "gross"


def test_simple_package_line_total_gross_is_already_a_per_carton_value():
    confirmed = confirm_parse_packages(
        [_simple_package_row("line_total_gross")], import_id="SESSION-SPL")
    assert confirmed.packages[0].gross_weight_kg == Decimal("260.0")
    assert confirmed.packages[0].declared_line_total_gross_kg is None


def test_simple_package_customer_rule_gross_is_not_promoted_to_verified_gross():
    row = _simple_package_row("customer_rule_gross")
    normalized = normalize_session_package(row)
    assert normalized["gross_weight_kg"] is None
    assert normalized["net_weight_kg"] is None
    with pytest.raises(ConfirmationError) as exc:
        confirm_parse_packages([row], import_id="SESSION-SPC")
    assert "gross_weight_kg" in str(exc.value)


def test_simple_package_net_is_kept_as_net_and_blocks_confirmation():
    normalized = normalize_session_package(_simple_package_row("net"))
    assert normalized["gross_weight_kg"] is None
    assert normalized["net_weight_kg"] == 260.0
    with pytest.raises(ConfirmationError):
        confirm_parse_packages([_simple_package_row("net")], import_id="SESSION-SPN")


def test_confirm_parse_packages_blocks_missing_verified_gross():
    row = _real_parser_row()
    row["gross_weight_kg"] = None
    with pytest.raises(ConfirmationError) as exc:
        confirm_parse_packages([row], import_id="SESSION-BLOCK")
    assert "gross_weight_kg" in str(exc.value)


def test_request_preserves_production_only_fields_from_source_rows():
    confirmed = confirm_parse_packages([_real_parser_row()], import_id="SESSION-2")
    request = packing_request_for_confirmed_source(
        confirmed, [_real_parser_row()], profile_id="generic",
        container_codes=["40GP"], slots=[{"code": "40GP"}])
    pkg = request.packages[0]
    assert pkg["remarks"] == "P（双层）"
    assert pkg["color_group"] == "A"
    assert pkg["min_exact_stack_layers"] == 2
    assert pkg["gross_weight_kg"] == 260.0
    assert "gross_weight_basis" in pkg


def test_request_rejects_count_mismatch_instead_of_silently_dropping_rows():
    confirmed = confirm_parse_packages([_real_parser_row()], import_id="SESSION-3")
    with pytest.raises(ValueError):
        packing_request_for_confirmed_source(confirmed, [])


def test_solution_wraps_solver_output_as_non_authoritative_candidate():
    confirmed = confirm_parse_packages([_real_parser_row()], import_id="SESSION-4")
    request = packing_request_for_confirmed_source(
        confirmed, [_real_parser_row()], container_codes=["40GP"])
    calls: list[dict] = []

    def fake_solver(**kwargs):
        calls.append(kwargs)
        return _solver_result()

    solution = solve_confirmed_cargo(confirmed, request, fake_solver)
    assert len(calls) == 1
    assert solution.solver_stopped is False
    assert solution.candidate.candidate_id == "FULLLOAD-V3TEST"
    assert solution.candidate.is_authoritative_plan is False
    assert solution.candidate.authority_reference == "V351"
    assert calls[0]["packages"][0]["remarks"] == "P（双层）"


def test_snapshot_carries_candidate_evidence_without_claiming_plan_authority():
    confirmed = confirm_parse_packages([_real_parser_row()], import_id="SESSION-5")
    request = packing_request_for_confirmed_source(
        confirmed, [_real_parser_row()], container_codes=["40GP"],
        slots=[{"code": "40GP"}])
    solution = solve_confirmed_cargo(confirmed, request, lambda **_: _solver_result())
    snapshot = build_v351_snapshot(
        solution, parse_session_id="SESSION-5", profile_id="generic",
        source_file="gate_t1.xlsx")
    assert snapshot["per_bin"][0]["code"] == "40GP"
    assert snapshot["per_bin"][0]["coords"][0]["cargo_id"] == "C1-1"
    assert snapshot["cargo_packages"][0]["min_exact_stack_layers"] == 2
    evidence = snapshot["v3_confirmation"]
    assert evidence["candidate_is_authoritative_plan"] is False
    assert evidence["candidate_authority"] == "V351"
    assert evidence["authority"] == "V351"
    assert evidence["source_rows_passed_to_solver_unchanged"] is True
    assert evidence["confirmation_id"] == confirmed.confirmation_id
    assert isinstance(solution.candidate, PackingCandidate)
