"""V4 Phase B4 — independent supplemental physics audit.

LoadZa-style: recompute load transfer / CG with code that does not call the
solver's own support helpers.  Missing G.W. must stay UNKNOWN, never a net
weight silently promoted to a load-bearing conclusion.
"""
from __future__ import annotations

from app.services.simple_packing.physics_audit import (
    OK, UNKNOWN, VIOLATION, audit, cumulative_above,
)


def _c(cid, x=0, y=0, z=0, mass=100, basis="gross", supports=None, top=None):
    row = {
        "cargo_id": cid, "x": x, "y": y, "z": z,
        "length_mm": 500, "width_mm": 400, "height_mm": 300,
        "mass_kg": mass, "mass_basis": basis,
        "support_below": supports or [],
    }
    if top is not None:
        row["max_top_load_kg"] = top
    return row


def test_cumulative_above_follows_support_chain():
    coords = [
        _c("A", mass=200),
        _c("B", mass=50, supports=["A"]),
        _c("C", mass=30, supports=["B"]),
    ]
    carried = cumulative_above(coords)
    assert carried["A"] == 80.0, "A 承载 B+C"
    assert carried["B"] == 30.0
    assert carried["C"] == 0.0


def test_top_load_violation_when_verified_gross_exceeds_limit():
    coords = [_c("A", mass=200, top=100), _c("B", mass=150, supports=["A"])]
    out = audit(coords)
    entry = out["top_load"][0]
    assert entry["status"] == VIOLATION
    assert entry["cumulative_above_kg"] == 150.0
    assert out["status"] == VIOLATION


def test_net_mass_never_becomes_a_violation_or_pass():
    coords = [
        _c("A", mass=200, top=100),
        _c("B", mass=150, basis="net", supports=["A"]),
    ]
    out = audit(coords)
    entry = out["top_load"][0]
    assert entry["over_limit"] is True, "数值上确实超了"
    assert entry["status"] == UNKNOWN, "但口径非 G.W.，不能下结论"
    assert entry["gross_verified"] is False


def test_centre_of_gravity_unknown_when_mass_missing():
    coords = [_c("A", x=100, mass=100), _c("B", x=300, mass=None)]
    out = audit(coords)
    assert out["centre_of_gravity"]["status"] == UNKNOWN
    assert out["centre_of_gravity"]["x_mm"] is None
    assert "B" in out["unknown_mass_cargo_ids"]


def test_centre_of_gravity_computed_when_all_verified():
    coords = [_c("A", x=0, mass=100), _c("B", x=400, mass=100)]
    out = audit(coords)
    assert out["centre_of_gravity"]["status"] == OK
    assert out["centre_of_gravity"]["x_mm"] == 200.0


def test_payload_violation_with_profile():
    coords = [_c("A", mass=200), _c("B", mass=100)]
    out = audit(coords, profile={"max_payload_kg": 250})
    assert out["payload"]["status"] == VIOLATION
    assert out["status"] == VIOLATION


def test_audit_never_claims_validator_pass():
    coords = [_c("A", mass=100)]
    out = audit(coords)
    assert "不替代生产 Validator" in out["note"]
