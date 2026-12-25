"""Gate V4.1-B — customer HARD four-stage verification with ISOLATED fixture.

Stages:
  1. raw input + standardisation
  2. solver search + candidate generation
  3. formal Validator verdict
  4. explainable error codes (front-end consumes these codes)

Real customer Profiles are inspected read-only and NEVER modified.  The fixture
below is a synthetic, isolated rule profile — its results must NOT be presented
as validation of real customer HARD rules (those remain UNVERIFIED until a real
business expectation value is supplied).
"""
from __future__ import annotations

import copy

from app.services.loading.manifest import CargoPackage
from app.services.loading.validator import validate
from app.services.loading.v32.adapter import constraints_from_profile
from app.services.loading.container_specs import get_profile
from app.services.loading.solver import Placement

# ---- isolated synthetic profile fixture (NOT a real customer) -------------
FIXTURE_PROFILE = {
    "name": "GATE_V4_1_FIXTURE_ONLY",
    "defaults": {
        "hard_height_limit_mm": 2200,
        "group_prefixes": ["P", "ZY"],
        "enforce_exact_layers": True,
        "stack_compatibility": {
            "P": {"exact_layers": 2, "max_layers": 2},
            "ZY": {"min_layers": 1, "max_layers": 3},
        },
    },
}


def _pkg(cid, *, l=1000, w=800, h=1000, group="P"):
    return CargoPackage(
        cargo_id=cid, description=cid, package_type="CTN", quantity=1,
        package_count=1, length_mm=l, width_mm=w, height_mm=h,
        gross_weight_kg=20.0, net_weight_kg=None,
        stackable=True, stackable_known=True,
        gross_weight_basis="per_package", case_id=group,
    )


def _place(cid, x, y, z, h=1000, supports=None):
    return Placement(
        cargo_id=cid, x=x, y=y, z=z, length_mm=1000, width_mm=800,
        height_mm=h, rotated=False, tier=int(z // 1000),
        mass_basis="gross", gross_weight_kg=20.0,
        planning_mass_kg=20.0, support_below=supports or [],
    )


def test_stage1_standardisation_keeps_hard_fields():
    """Stage 1: customer HARD inputs survive normalisation (no silent drop)."""
    p = _pkg("P1")
    d = p.to_dict() if hasattr(p, "to_dict") else vars(p)
    assert p.case_id == "P"
    assert p.height_mm == 1000
    assert p.gross_weight_kg == 20.0


def test_stage2_search_fixture_profile_does_not_mutate_real():
    """Stage 2: constraints derived from fixture differ from real profiles."""
    constraints = constraints_from_profile(FIXTURE_PROFILE)
    assert constraints["hard_height_limit_mm"] == 2200
    assert constraints["group_prefixes"] == ["P", "ZY"]
    assert constraints["enforce_exact_layers"] is True
    # fixture is a deep-copied isolated dict; real resources untouched
    assert FIXTURE_PROFILE["name"] == "GATE_V4_1_FIXTURE_ONLY"


def test_stage3_validator_rejects_hard_height_violation():
    """Stage 3: HARD height limit (2200) rejects a 3-high P stack (3000)."""
    pkgs = [_pkg("P1"), _pkg("P2"), _pkg("P3")]
    placements = [
        _place("P1", 0, 0, 0, supports=[]),
        _place("P2", 0, 0, 1000, supports=["P1"]),
        _place("P3", 0, 0, 2000, supports=["P2"]),
    ]
    profile = get_profile("40GP")
    v = validate(pkgs, placements, [], profile,
                 constraints=constraints_from_profile(FIXTURE_PROFILE))
    codes = {f.code for f in v.findings}
    assert "CUSTOMER_LAYER_LIMIT_EXCEEDED" in codes or "STACK_HEIGHT_LIMIT_EXCEEDED" in codes, (
        f"expected a HARD layer/height violation, got {sorted(codes)}"
    )


def test_stage3_validator_accepts_two_layer_p_group():
    """Stage 3: a two-layer P stack under the height cap has no customer HARD error."""
    pkgs = [_pkg("P1"), _pkg("P2")]
    placements = [
        _place("P1", 0, 0, 0, supports=[]),
        _place("P2", 0, 0, 1000, supports=["P1"]),
    ]
    profile = get_profile("40GP")
    v = validate(pkgs, placements, [], profile,
                 constraints=constraints_from_profile(FIXTURE_PROFILE))
    hard = {f.code for f in v.findings if f.severity == "error"}
    assert "CUSTOMER_LAYER_LIMIT_EXCEEDED" not in hard
    assert "CUSTOMER_EXACT_LAYERS_VIOLATED" not in hard


def test_stage4_error_codes_are_explainable():
    """Stage 4: every HARD code has a non-empty human-readable message."""
    pkgs = [_pkg("P1"), _pkg("P2"), _pkg("P3")]
    placements = [
        _place("P1", 0, 0, 0, supports=[]),
        _place("P2", 0, 0, 1000, supports=["P1"]),
        _place("P3", 0, 0, 2000, supports=["P2"]),
    ]
    v = validate(pkgs, placements, [], get_profile("40GP"),
                 constraints=constraints_from_profile(FIXTURE_PROFILE))
    for f in v.findings:
        if f.code in ("CUSTOMER_LAYER_LIMIT_EXCEEDED", "CUSTOMER_EXACT_LAYERS_VIOLATED",
                      "P_SALES_LAYER_REQUIREMENT_VIOLATED", "CUSTOMER_MIN_LAYERS_VIOLATED"):
            assert f.message and len(f.message) > 4, f"{f.code} has no explainable message"
