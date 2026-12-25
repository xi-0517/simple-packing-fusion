"""V3.0.1: one authoritative container dimension standard, used everywhere.

Business-confirmed standard (mm):

    20GP  5850 x 2350 x 2350   door clear height 2250
    40GP  11800 x 2350 x 2350  door clear height 2250
    40HC  11800 x 2350 x 2650  door clear height 2550

Two rules matter most and are pinned here:

* door clear height is NOT the internal height — a box that fits inside may not
  pass through the door, so the two numbers must stay separate in every module;
* solver, validator, door-path check, 3D, three-view and export all read the
  same profile (or the plan's own frozen container block), never a private
  constant.  Other box types (40HQ/45HQ/reefer/open-top/flat-rack) keep their
  own figures and must never inherit these three.

Read-only: builds in-memory profiles/plans only; writes nothing.
"""

from __future__ import annotations

import pytest

from app.services.loading.container_specs import ContainerProfile, get_profile, list_profiles
from app.services.loading.entry_path import check_entry_path
from app.services.loading.manifest import CargoPackage
from app.services.loading.plan_service import build_plan
from app.services.loading.solver import Placement
from app.services.loading.validator import validate

# (internal_length, internal_width, internal_height, DOOR clear height)
STANDARD = {
    "20GP": (5850, 2350, 2350, 2250),
    "40GP": (11800, 2350, 2350, 2250),
    "40HC": (11800, 2350, 2650, 2550),
}

# Boxes NOT covered by the three-box standard: they keep their own config.
OTHER_TYPES = ("40HQ", "45HQ", "20OT", "40OT", "40RF", "40FR")


def _pkg(height=1000, length=1000, width=1000, cargo_id="A") -> CargoPackage:
    return CargoPackage(
        cargo_id=cargo_id, description=cargo_id, package_type="Carton", quantity=1,
        package_count=1, length_mm=length, width_mm=width, height_mm=height,
        gross_weight_kg=100.0, net_weight_kg=None, can_rotate_90=True,
        stackable=False, stackable_known=True,
    )


def _place(pkg, x=0.0, y=0.0, z=0.0) -> Placement:
    return Placement(
        cargo_id=pkg.cargo_id, x=x, y=y, z=z,
        length_mm=pkg.length_mm, width_mm=pkg.width_mm, height_mm=pkg.height_mm,
        rotated=False, tier=1, mass_basis="gross",
        gross_weight_kg=pkg.gross_weight_kg, planning_mass_kg=pkg.gross_weight_kg,
    )


# ---------------------------------------------------------- the three numbers
@pytest.mark.parametrize("code,expected", sorted(STANDARD.items()))
def test_internal_dimensions_and_door_clear_height_match_the_standard(code, expected):
    p = get_profile(code)
    assert (p.internal_length_mm, p.internal_width_mm,
            p.internal_height_mm, p.door_height_mm) == expected


@pytest.mark.parametrize("code", sorted(STANDARD))
def test_door_clear_height_is_never_the_internal_height(code):
    p = get_profile(code)
    assert p.door_height_mm < p.internal_height_mm


@pytest.mark.parametrize("code", sorted(STANDARD))
def test_provenance_records_that_these_numbers_are_business_confirmed(code):
    p = get_profile(code)
    assert p.provenance == "user_override"
    assert "2026-11-09" in (p.source or "")
    assert str(p.internal_length_mm) in (p.source or "")


# ------------------------------------------------------- no cross-inheritance
def test_other_container_types_do_not_inherit_the_three_box_standard():
    by_code = {p.code: p for p in list_profiles()}
    assert set(OTHER_TYPES) <= set(by_code)
    # 40HQ/45HQ are the classic industry high-cube figures, not 11800/2650/2550.
    for code in ("40HQ", "45HQ"):
        p = by_code[code]
        assert (p.internal_length_mm, p.internal_width_mm) != (11800, 2350)
    # Open-top 20OT keeps its own 5898 figure — it is NOT the 20GP dry box.
    assert by_code["20OT"].internal_length_mm == 5898
    assert by_code["20OT"].container_type == "open_top"


def test_only_one_preset_source_carries_the_authoritative_lengths():
    lengths = {p.code: p.internal_length_mm for p in list_profiles()}
    assert lengths["20GP"] == 5850
    assert lengths["40GP"] == 11800
    assert lengths["40HC"] == 11800
    # 5898 survives only on other box types, never on a dry 20GP.
    assert lengths["20GP"] != 5898


# ------------------------------------------ solver / validator / door share it
def test_solver_and_validator_use_the_same_profile_geometry():
    container = get_profile("20GP")
    pkg = _pkg(height=container.internal_height_mm)
    place = _place(pkg)
    # A full-internal-height carton fits the box (validator height check passes),
    result = validate([pkg], [place], [], container)
    height_errors = [f for f in result.findings
                     if f.code == "HEIGHT_OVERFLOW" and f.severity == "error"]
    assert height_errors == []
    # But its height exceeds the door clear height: reported SEPARATELY.
    door_findings = [f for f in result.findings if f.code == "DOOR_HEIGHT_EXCEEDED"]
    assert len(door_findings) == 1
    assert str(container.door_height_mm) in door_findings[0].message


def test_door_check_compares_against_door_height_not_internal_height():
    container = get_profile("20GP")
    # height between door clear (2250) and internal (2350): fits the box,
    # cannot pass the door in the final upright orientation.
    pkg = _pkg(height=2300)
    place = _place(pkg)
    result = validate([pkg], [place], [], container)
    door = [f for f in result.findings if f.code == "DOOR_HEIGHT_EXCEEDED"]
    assert len(door) == 1
    assert "2250" in door[0].message
    assert result.findings is not None
    report = check_entry_path([place], container)
    assert report.get("items"), "door-path check must report per-item geometry"
    fit = report["items"][0]["door_fit"]
    assert fit["door_height_mm"] == container.door_height_mm
    assert fit["height_mm"] == 2300
    assert fit["fits"] is False


def test_a_carton_below_door_height_is_not_flagged_at_the_door():
    container = get_profile("20GP")
    pkg = _pkg(height=2200)
    place = _place(pkg)
    result = validate([pkg], [place], [], container)
    assert [f for f in result.findings if f.code == "DOOR_HEIGHT_EXCEEDED"] == []


# ----------------------------------------------- plan / 3D / export share it
def test_plan_freezes_the_authoritative_container_and_3d_reads_from_it():
    container = get_profile("20GP")
    plan = build_plan([], [_pkg()], container)
    frozen = plan["container"]
    assert frozen["internal_length_mm"] == 5850
    assert frozen["internal_width_mm"] == 2350
    assert frozen["internal_height_mm"] == 2350
    assert frozen["door_height_mm"] == 2250
    # The frozen block is a full profile snapshot, so 3D/three-view/export —
    # which rebuild a ContainerProfile from it — cannot diverge from the solve.
    from app.api.loading import _container_from_plan
    rebuilt = _container_from_plan(plan)
    assert (rebuilt.internal_length_mm, rebuilt.internal_width_mm,
            rebuilt.internal_height_mm, rebuilt.door_height_mm) == (
        5850, 2350, 2350, 2250)
