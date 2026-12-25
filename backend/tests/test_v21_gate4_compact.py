"""V2.1 Gate 4 acceptance: compactness without touching a single rule.

Two capabilities, both measurable:

* CG centring — a rigid translation of the whole load.  It must move the centre
  of mass toward mid-ship/mid-width without creating a collision, changing a
  support relation, or pushing anything outside the walls.
* surplus space — where the empty space is, measured from the placed geometry.
"""

from __future__ import annotations

import json
from pathlib import Path

from app.services.loading.compact import (centre_offsets, centre_solve,
                                          surplus_report)
from app.services.loading.container_specs import get_profile
from app.services.loading.manifest import CargoPackage
from app.services.loading.multi_container import plan_multi_container
from app.services.loading.n_layer import LayerConfig, solve_layers

BACKEND = Path(__file__).resolve().parents[1]


def pkg(cargo_id: str, length: float, width: float, height: float, mass: float,
        stackable: bool = False) -> CargoPackage:
    return CargoPackage(
        cargo_id=cargo_id, description=cargo_id, package_type="Box", quantity=1,
        package_count=1, length_mm=length, width_mm=width, height_mm=height,
        gross_weight_kg=mass, net_weight_kg=None, can_rotate_90=True,
        stackable=stackable, stackable_known=True, max_top_load_kg=None,
        max_stack_layers=None, case_id=cargo_id, color_group=None,
    )


def test_centring_slides_the_load_toward_the_middle():
    container = get_profile("20GP")
    # One heavy box parked hard in the front-left corner.
    placement = type("P", (), dict(
        cargo_id="A", x=0.0, y=0.0, z=0.0, length_mm=1200.0, width_mm=800.0,
        height_mm=600.0, rotated=False, tier=0, gross_weight_kg=1000.0,
        support_below=[], warnings=[], validated=False, stack_id="S1"))()
    dx, dy = centre_offsets([placement], container)
    assert dx > 2000, "the box should move toward mid-ship"
    assert dy > 500, "the box should move toward mid-width"
    # Clamped by the walls: it can never be asked to leave the box.
    assert 0.0 <= 0.0 + dx <= container.internal_length_mm - 1200.0
    assert 0.0 <= 0.0 + dy <= container.internal_width_mm - 800.0


def test_centring_is_a_rigid_translation():
    container = get_profile("20GP")
    solve = solve_layers(
        [pkg(f"A{i}", 1200, 800, 600, 300) for i in range(1, 7)],
        container, LayerConfig())
    if len(solve.placements) < 2:
        return  # nothing to translate on this synthetic input
    before = sorted((p.x, p.y, p.z, p.cargo_id) for p in solve.placements)
    centred, report = centre_solve(solve, container)
    after = sorted((p.x, p.y, p.z, p.cargo_id) for p in centred.placements)
    shifts = {round(a[0] - b[0], 6) for a, b in zip(after, before)}
    shifts |= {round(a[1] - b[1], 6) for a, b in zip(after, before)}
    assert len(shifts) <= 2, "every placement must move by the same offset"
    if report["applied"]:
        assert {report["dx_mm"], report["dy_mm"]} & {round(s, 1) for s in shifts}


def test_centring_never_leaves_the_container():
    container = get_profile("20GP")
    solve = solve_layers(
        [pkg(f"A{i}", 1200, 800, 600, 300) for i in range(1, 7)],
        container, LayerConfig())
    centred, _report = centre_solve(solve, container)
    for p in centred.placements:
        assert -1e-6 <= p.x
        assert p.x + p.length_mm <= container.internal_length_mm + 1e-6
        assert -1e-6 <= p.y
        assert p.y + p.width_mm <= container.internal_width_mm + 1e-6


def test_support_chains_survive_centring():
    container = get_profile("20GP")
    heavy = pkg("HEAVY", 1200, 800, 600, 900.0, stackable=True)
    light = pkg("LIGHT", 1200, 800, 600, 300.0, stackable=True)
    solve = solve_layers([heavy, light], container, LayerConfig())
    assert any(p.tier > 0 for p in solve.placements), "fixture must stack"
    before = {p.cargo_id: tuple(p.support_below) for p in solve.placements}
    tiers = {p.cargo_id: p.tier for p in solve.placements}
    centred, report = centre_solve(solve, container)
    assert {p.cargo_id: tuple(p.support_below) for p in centred.placements} == before
    assert {p.cargo_id: p.tier for p in centred.placements} == tiers
    assert report["method"] == "RIGID_TRANSLATION"


def test_surplus_report_measures_a_known_gap():
    container = get_profile("20GP")
    placement = type("P", (), dict(
        cargo_id="A", x=0.0, y=0.0, z=0.0, length_mm=1200.0, width_mm=800.0,
        height_mm=600.0, rotated=False, tier=0, gross_weight_kg=500.0,
        support_below=[], warnings=[], validated=False, stack_id="S1"))()
    report = surplus_report([placement], container, height_limit_mm=2150.0)
    assert report["occupied"]["length_span_mm"] == 1200.0
    assert report["occupied"]["width_span_mm"] == 800.0
    assert report["wall_gaps_mm"]["rear"] == round(
        container.internal_length_mm - 1200.0, 1)
    assert report["free"]["height_mm"] == round(2150.0 - 600.0, 1)
    assert report["ceiling_source"] == "CUSTOMER_HARD_LIMIT"
    assert report["free"]["largest_free_rectangle"]["area_m2"] > 10.0
    assert report["floor_utilization"] > 0


def test_surplus_report_reports_an_empty_container():
    container = get_profile("20GP")
    report = surplus_report([], container)
    assert report["occupied"]["length_span_mm"] == 0.0
    assert report["free"]["floor_area_m2"] == round(
        container.internal_length_mm * container.internal_width_mm / 1e6, 3)
    assert report["ceiling_source"] == "CONTAINER_INTERNAL"


# ------------------------------------------------------------- the real thing
def test_real_three_container_plan_is_centred_and_measured():
    profile = json.loads(
        (BACKEND / "app/resources/sample_customer_profile.json").read_text(encoding="utf-8"))
    from app.services.loading.excel_engine import CargoItem, inspect_workbook, to_packages
    workbook = BACKEND.parent / "samples" / "PL-示例贸易-2026029(2).xlsx"
    preview = inspect_workbook(workbook.read_bytes(), workbook.name, None, None, None)
    packages = to_packages([CargoItem(**item) for item in preview["items"]],
                           expand_quantity=True)
    result = plan_multi_container(
        packages, list(profile["defaults"]["container_types"]), None, profile)

    # V3.0.1: 79/80 under the authoritative 5850 20GP preset (JS-2 unplaced);
    # package_count is still 80.  See reports/V3.0.1/DEMO2026001_79v80_根因诊断.json.
    assert result["placed_count"] == 79
    assert result["package_count"] == 80
    assert result["container_count"] == 3
    for container in result["containers"]:
        label = container["container_label"]
        wd = container["weight_distribution"]
        for p in container["solve"]["placements"]:
            assert p["x"] >= -1e-6 and p["y"] >= -1e-6
        # The plan must sit at the translation optimum: re-running centring on
        # the shipped geometry finds nothing left to move.  (A load that spans
        # the full width cannot be re-balanced by translation at all — the clamp
        # makes that honest instead of pretending the offset is zero.)
        from app.services.loading.compact import centre_offsets
        dx, dy = centre_offsets(
            [type("P", (), p)() for p in container["solve"]["placements"]],
            get_profile(container["container_code"]))
        assert abs(dx) < 1e-6 and abs(dy) < 1e-6, (
            f"{label} is not at the wall-clamped centre: dx={dx}, dy={dy}")
        surplus = container["surplus"]
        assert surplus["free"]["height_mm"] >= 0
        assert surplus["free"]["floor_area_m2"] >= 0
        assert surplus["ceiling_source"] == "CUSTOMER_HARD_LIMIT"
        # The measured free floor must match the validator-visible geometry.
        assert surplus["floor_utilization"] > 70.0, label


def test_surplus_is_labelled_as_a_two_dimensional_floor_estimate():
    """The free rectangle is a floor scan; the payload must say so.

    A 20 mm grid over the floor cannot answer "how much 3-D space is left": it
    ignores the height above the rectangle, stacking, reachability and unloading
    order.  The report carries that limit explicitly so no caller (or reader)
    can mistake it for optimised 3-D fragmentation.
    """
    from app.services.loading.compact import surplus_report
    from app.services.loading.container_specs import get_profile
    from app.services.loading.solver import Placement

    container = get_profile("20GP")
    placements = [
        Placement(cargo_id="A", x=0, y=0, z=0, length_mm=1000, width_mm=800,
                  height_mm=600, rotated=False, tier=0, mass_basis="DECLARED",
                  gross_weight_kg=100.0, support_below=[], warnings=[],
                  validated=True),
    ]
    report = surplus_report(placements, container, 2150)
    estimate = report["estimate"]
    assert estimate["kind"] == "FLOOR_GRID_2D"
    assert estimate["resolution_mm"] == 20.0
    assert estimate["scope"] == "CONTAINER_FLOOR_PLANE"
    assert estimate["usable_volume_claimed"] is False
    assert "二维" in estimate["caveat"] and "三维" in estimate["caveat"]
