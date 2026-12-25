"""V5.1.1 TD9 — unified 2D/3D UNKNOWN stackability semantics."""
from __future__ import annotations

from pathlib import Path

import pytest

from app.services.loading import cargo_adapter
from experiments.hybrid.orchestrator import STRATEGIES, solve_hybrid
from experiments.hybrid.stack_semantics import (
    classify_layers_state, classify_stack_state, classify_top_load_state,
    evidence_profile, get_policy,
)

ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = ROOT / "reports/evidence/v5_fusion/floor_tight_标准模板格式.xlsx"


def _base_rows(n: int = 6, **overrides) -> list[dict]:
    rows = []
    for i in range(n):
        rows.append({
            "cargo_id": f"ST-{i + 1:02d}",
            "package_id": f"ST-{i + 1:02d}",
            "source_line_id": f"TD9:{i + 1}",
            "length_mm": 1200, "width_mm": 800, "height_mm": 600,
            "gross_weight_kg": 100.0, "planning_mass_kg": 100.0,
            "gross_weight_basis": "per_package",
            "can_rotate_90": True,
        })
        rows[-1].update(overrides)
    return rows


def _production_template_rows() -> list[dict]:
    """Standard four-column template through the real production parser."""
    from app.services.simple_packing.models import from_cargo_package
    from experiments.hybrid.seed_adapter import normalize_rows

    shipment = cargo_adapter.parse_document(TEMPLATE.read_bytes(), TEMPLATE.name)
    pkgs = cargo_adapter.adapt_packages(shipment)
    rows = []
    for idx, p in enumerate(pkgs, start=2):
        s = from_cargo_package(p)
        row = {
            "cargo_id": s.package_id, "cargo_name": s.cargo_name,
            "length_mm": s.length_mm, "width_mm": s.width_mm, "height_mm": s.height_mm,
            "gross_weight_kg": s.weight_kg, "planning_mass_kg": s.weight_kg,
            "planning_mass_basis": str(getattr(s, "weight_semantics", None) or ""),
            "stackable": s.stackable_declared,
            "stackable_known": s.stackable_declared is not None,
            "declared_top_load_kg": s.declared_top_load_kg,
            "max_stack_layers": s.max_stack_layers,
            "can_rotate_90": s.can_rotate_90, "fragile": s.fragile,
            "source_file": TEMPLATE.name, "source_sheet": shipment.sheet_name,
            "source_line_id": f"{TEMPLATE.name}:{shipment.sheet_name}:{idx}",
        }
        rows.append({k: v for k, v in row.items() if v is not None})
    return normalize_rows(rows)


@pytest.mark.parametrize("raw,expected", [
    ({"stackable": True, "stackable_known": True}, "ALLOWED"),
    ({"stackable": False, "stackable_known": True}, "FORBIDDEN"),
    ({"stackable": False, "stackable_known": False}, "UNKNOWN"),
    ({"stackable": None, "stackable_known": False}, "UNKNOWN"),
    ({}, "UNKNOWN"),
    ({"stackable": "可堆码"}, "ALLOWED"),
    ({"stackable": "不可堆码"}, "FORBIDDEN"),
    ({"stackable": True, "stackable_known": True, "fragile": True}, "FORBIDDEN"),
])
def test_tri_state_classification(raw, expected):
    assert classify_stack_state(raw) == expected


def test_partial_evidence_never_becomes_verified():
    assert classify_top_load_state({"max_stack_layers": 2}) == "UNKNOWN"
    assert classify_layers_state({"declared_top_load_kg": 600}) == "UNKNOWN"
    prof = evidence_profile(_base_rows(3, stackable=True, stackable_known=True,
                                       max_stack_layers=2))
    assert prof["business_evidence_status"] == "UNKNOWN_OR_PARTIAL_EVIDENCE"
    assert prof["top_load_states"]["UNKNOWN"] == 3


@pytest.mark.parametrize("strategy", STRATEGIES)
@pytest.mark.parametrize("mode", ["diagnostic", "strict"])
def test_standard_four_column_template_shared_semantics(strategy, mode):
    rows = _production_template_rows()
    assert evidence_profile(rows)["business_evidence_status"] == "UNKNOWN_OR_PARTIAL_EVIDENCE"
    out = solve_hybrid(rows, container_code="40GP", strategy=strategy,
                       budget_s=3.0, top_k=5, seed=1,
                       options={"stack_policy": mode})
    s = out["summary"]
    assert out["stack_policy"] == mode
    assert s["delivery_eligible"] is False
    assert "STACK_TRIAL_UNVERIFIED" in (s["evidence_codes"] or []) if mode == "diagnostic" and s["stack_layers"] > 1 else True
    if mode == "strict":
        assert s["stack_layers"] == 1
        assert s["business_evidence_status"] == "VERIFIED_EVIDENCE"
    else:
        assert s["business_evidence_status"] in (
            "CONDITIONAL_UNVERIFIED_STACK_DATA", "VERIFIED_EVIDENCE")


@pytest.mark.parametrize("mode", ["diagnostic", "strict"])
def test_explicit_forbidden_never_stacked_in_either_mode(mode):
    rows = _base_rows(4, stackable=False, stackable_known=True,
                      declared_top_load_kg=600.0, max_top_load_kg=600.0,
                      max_stack_layers=2)
    out = solve_hybrid(rows, container_code="20GP", strategy="2d_baseline",
                       budget_s=2.0, top_k=3, seed=1,
                       options={"stack_policy": mode})
    assert out["summary"]["stack_layers"] == 1
    assert out["summary"]["business_evidence_status"] == "VERIFIED_EVIDENCE"


def test_explicit_allowed_with_full_evidence_can_be_verified():
    rows = _base_rows(6, stackable=True, stackable_known=True,
                      declared_top_load_kg=1200.0, max_top_load_kg=1200.0,
                      max_stack_layers=2)
    prof = evidence_profile(rows)
    assert prof["business_evidence_status"] == "VERIFIED_EVIDENCE"
    assert get_policy("diagnostic").allow_unknown_geometric_stack is True
    assert get_policy("strict").allow_unknown_geometric_stack is False
