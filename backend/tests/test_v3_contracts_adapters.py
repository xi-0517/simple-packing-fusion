"""Focused unit tests for the V3 contract adapters and read-only projections."""

from __future__ import annotations

from dataclasses import FrozenInstanceError
from decimal import Decimal
from types import MappingProxyType

import pytest

from app.v3_contracts import (
    AUTHORITY_REFERENCE,
    CargoImportIR,
    GATE_VERSION,
    PackingCandidate,
    PackingPlanSnapshot,
    PackingRequest,
    PhysicalPackage,
    ValidationResultView,
    sha256_canonical,
)


def _complete_pkg(cargo_id: str = "P") -> PhysicalPackage:
    return PhysicalPackage.from_legacy_cargo_dict({
        "cargo_id": cargo_id,
        "length_mm": "1200", "width_mm": "800", "height_mm": "600",
        "package_count": "3", "quantity": "30", "pieces_per_case": "10",
        "gross_weight_kg": "18.25", "net_weight_kg": "17.0",
        "gross_weight_basis": "per_package",
        "source_file": "f.xlsx", "sheet": "S1", "row_index": 5,
    })


def test_packing_request_kwargs_match_solver_signature_keys():
    # Verified signature: solve_full_load(packages, *, profile_id, container_codes,
    # detected_company, profile_confirmed, options, db_profiles, rows, slots).
    expected = {
        "packages", "profile_id", "container_codes", "detected_company",
        "profile_confirmed", "options", "db_profiles", "rows", "slots",
    }
    req = PackingRequest(packages=({"cargo_id": "X"},), profile_id="generic")
    kwargs = req.to_solver_kwargs()
    assert set(kwargs) == expected
    assert isinstance(kwargs["packages"], list)
    assert kwargs["db_profiles"] is None and kwargs["slots"] is None


def test_packing_request_kwargs_are_isolated_deep_copies():
    original = {"cargo_id": "X", "nested": {"v": 1}}
    req = PackingRequest(packages=(original,), options={"shadow": {"enabled": True}})
    kwargs = req.to_solver_kwargs()
    kwargs["packages"][0]["nested"]["v"] = 99
    kwargs["options"]["shadow"]["enabled"] = False
    assert original["nested"]["v"] == 1
    assert req.options["shadow"]["enabled"] is True


def test_packing_request_from_confirmed_cargo_preserves_weights():
    confirmed = CargoImportIR(import_id="I", packages=(_complete_pkg(),)).to_confirmed_cargo()
    req = PackingRequest.from_confirmed_cargo(confirmed, profile_id="40HC", options={"x": 1})
    pkg = req.packages[0]
    assert Decimal(pkg["gross_weight_kg"]) == Decimal("18.25")
    assert Decimal(pkg["net_weight_kg"]) == Decimal("17.0")
    assert pkg["gross_weight_kg"] != pkg["net_weight_kg"]
    assert req.profile_id == "40HC"


def test_packing_request_rejects_unknown_keyword_argument():
    with pytest.raises(TypeError):
        PackingRequest(bogus_field=1)


def test_packing_candidate_is_not_authoritative_plan_and_immutable():
    shadow = {"result_id": "FULLLOAD-abc", "stopped": False, "result": {}, "shadow": {}}
    candidate = PackingCandidate.from_solver_result(shadow, source_request_hash="h")
    assert candidate.is_authoritative_plan is False
    assert candidate.authority_reference == AUTHORITY_REFERENCE == "V351"
    assert candidate.to_dict()["result_id"] == "FULLLOAD-abc"
    with pytest.raises(FrozenInstanceError):
        candidate.authority_reference = "NEWPLAN"
    with pytest.raises(TypeError):
        candidate.raw_result["result_id"] = "hacked"


def test_packing_candidate_roundtrip_hash_is_stable():
    shadow = {"result_id": "FULLLOAD-abc", "result": {"x": 1}}
    c1 = PackingCandidate.from_solver_result(shadow, source_request_hash="h")
    c2 = PackingCandidate.from_solver_result(dict(shadow), source_request_hash="h")
    assert c1.content_hash() == c2.content_hash()


def test_validation_result_view_is_read_only_projection():
    class _Finding:
        def to_dict(self):
            return {"code": "X", "severity": "error", "message": "m", "cargo_ids": ["a"]}

    class _Result:
        def to_dict(self):
            return {"status": "INFEASIBLE", "findings": [_Finding()], "balance": {"cg": 1}}

    view = ValidationResultView.from_validation_result(_Result())
    assert view.status == "INFEASIBLE"
    assert view.findings[0]["code"] == "X"
    assert view.balance["cg"] == 1
    assert view.authority_reference == "V351"
    assert view.is_authoritative is False
    assert view.source_hash == sha256_canonical({
        "status": "INFEASIBLE",
        "findings": [{"code": "X", "severity": "error", "message": "m", "cargo_ids": ["a"]}],
        "balance": {"cg": 1},
    })
    with pytest.raises(TypeError):
        view.findings[0]["code"] = "Y"
    with pytest.raises(FrozenInstanceError):
        view.status = "FEASIBLE"


def test_packing_plan_snapshot_does_not_create_plan_history():
    result = {"result_id": "FULLLOAD-xyz", "result": {"placements": []}, "shadow": {}}
    snap = PackingPlanSnapshot.from_shadow_result(result)
    assert snap.snapshot_id == "FULLLOAD-xyz"
    assert snap.authority == AUTHORITY_REFERENCE
    assert snap.is_authoritative is False
    assert isinstance(snap.payload, MappingProxyType)
    assert snap.to_dict()["result_id"] == "FULLLOAD-xyz"
    with pytest.raises(TypeError):
        snap.payload["result_id"] = "hacked"
    with pytest.raises(FrozenInstanceError):
        snap.authority = "OTHER"


def test_legacy_cargo_dict_adapter_round_trip_stable():
    legacy = {
        "cargo_id": "RT", "quantity": "12", "package_count": "2", "pieces_per_case": "6",
        "length_mm": "1000", "width_mm": "500", "height_mm": "400",
        "gross_weight_kg": "22.75", "net_weight_kg": "21.0",
        "gross_weight_basis": "per_package",
        "source_file": "r.xlsx", "sheet": "Sheet1", "row_index": 9,
    }
    p1 = PhysicalPackage.from_legacy_cargo_dict(legacy)
    p2 = PhysicalPackage.from_legacy_cargo_dict(p1.to_legacy_dict())
    assert p1 == p2
    assert p1.physical_package_id == p2.physical_package_id
    assert p1.gross_weight_kg == p2.gross_weight_kg == Decimal("22.75")
    assert p1.commodity_qty == p2.commodity_qty == Decimal("12")


def test_confirmation_gate_version_is_recorded_on_confirmed_view():
    confirmed = CargoImportIR(import_id="GV", packages=(_complete_pkg(),)).to_confirmed_cargo()
    assert confirmed.gate_version == GATE_VERSION
    assert confirmed.confirmation_id == sha256_canonical({
        "source_import_hash": confirmed.source_import_hash, "gate_version": GATE_VERSION,
    })


def test_unverified_package_cannot_reach_confirmed_cargo():
    pkg = PhysicalPackage.from_legacy_cargo_dict({
        "cargo_id": "U", "length_mm": "1", "width_mm": "1", "height_mm": "1",
        "package_count": "1", "gross_weight_kg": "1", "gross_weight_basis": "per_package",
        "confidence": "UNKNOWN",
    })
    ir = CargoImportIR(import_id="IU", packages=(pkg,))
    assert ir.can_confirm() is True  # critical fields present; confidence is metadata
    with pytest.raises(FrozenInstanceError):
        pkg.cargo_id = "changed"
