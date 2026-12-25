"""V4 Phase A1 — weight semantics must survive into the engineering report.

Regression for the "net printed as gross" defect: the frozen coord already
carries ``mass_basis`` (weight_semantics class), but the report renderer used
to hard-code ``mass_basis="gross"`` and copy ``mass_kg`` into
``gross_weight_kg``.  A net-only package therefore appeared as verified G.W.
in every engineering drawing.

These tests lock the corrected behaviour:
  * declared gross  -> gross_weight_kg populated
  * net / unlabelled / estimated / missing -> gross_weight_kg is None
  * planning_mass_kg keeps the real magnitude in every case (balance/CG need it)
"""
from __future__ import annotations

from app.services.simple_packing.v351_engineering_pdf import _placements


def _bin(*coords):
    return {"coords": list(coords)}


def _coord(**overrides):
    base = {
        "cargo_id": "PKG-1", "x": 0, "y": 0, "z": 0,
        "length_mm": 500, "width_mm": 400, "height_mm": 300,
        "mass_kg": 120.0,
        "mass_basis": "gross",
    }
    base.update(overrides)
    return base


def test_declared_gross_keeps_gross_weight():
    p = _placements(_bin(_coord(mass_basis="gross")))[0]
    assert p.mass_basis == "gross"
    assert p.gross_weight_kg == 120.0
    assert p.planning_mass_kg == 120.0


def test_line_total_gross_is_verified_gross():
    p = _placements(_bin(_coord(mass_basis="line_total_gross")))[0]
    assert p.gross_weight_kg == 120.0


def test_net_only_never_becomes_gross():
    for basis in ("net", "line_total_net"):
        p = _placements(_bin(_coord(mass_basis=basis)))[0]
        assert p.gross_weight_kg is None, basis
        assert p.planning_mass_kg == 120.0, basis


def test_unlabelled_never_becomes_gross():
    for basis in ("package_total_unlabelled", "unlabelled", "", None):
        p = _placements(_bin(_coord(mass_basis=basis)))[0]
        assert p.gross_weight_kg is None, repr(basis)
        assert p.planning_mass_kg == 120.0, repr(basis)


def test_estimated_and_missing_never_become_gross():
    for basis in ("estimated", "missing"):
        p = _placements(_bin(_coord(mass_basis=basis)))[0]
        assert p.gross_weight_kg is None, basis


def test_weight_semantics_key_is_also_honoured():
    # Older coords may store the class under weight_semantics instead of mass_basis.
    p = _placements(_bin(_coord(mass_basis=None, weight_semantics="net")))[0]
    assert p.mass_basis == "net"
    assert p.gross_weight_kg is None


def test_no_mass_yields_no_weights():
    p = _placements(_bin(_coord(mass_kg=None, mass_basis="gross")))[0]
    assert p.gross_weight_kg is None
    assert p.planning_mass_kg is None


def test_bad_mass_string_does_not_crash():
    p = _placements(_bin(_coord(mass_kg="N/A", mass_basis="gross")))[0]
    assert p.gross_weight_kg is None
    assert p.planning_mass_kg is None
