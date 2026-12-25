"""Two-layer weight-aware packing acceptance tests."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.services.loading.container_specs import get_profile
from app.services.loading.manifest import CargoPackage
from app.services.loading.plan_service import build_plan, plan_from_workbook


FIXTURE = Path(__file__).parent / "fixtures" / "sample_box_sizes_20261105.xlsx"
STRATEGY = {"strategy_code": "TWO_LAYER_WEIGHT_AWARE"}


def pkg(cargo_id: str, length: float, width: float, height: float,
        mass: float, *, stackable_known: bool = False, stackable: bool = False,
        top_load: float | None = None, layers: int | None = None) -> CargoPackage:
    return CargoPackage(
        cargo_id=cargo_id, description=cargo_id, package_type="Box", quantity=1,
        package_count=1, length_mm=length, width_mm=width, height_mm=height,
        gross_weight_kg=mass, net_weight_kg=None, can_rotate_90=True,
        stackable=stackable, stackable_known=stackable_known,
        max_top_load_kg=top_load, max_stack_layers=layers,
    )


def _plan(packages, code="40GP"):
    return build_plan([], packages, get_profile(code), strategy_options=STRATEGY)


def test_40hq_search_fits_all_22_without_changing_cargo():
    plan = plan_from_workbook(FIXTURE.read_bytes(), "40HQ", strategy_options=STRATEGY)
    assert plan["summary"]["placed_count"] == 22
    assert plan["summary"]["unplaced_count"] == 0
    assert plan["summary"]["stack_count"] == 10
    assert plan["summary"]["bottom_count"] == 12
    assert plan["summary"]["top_count"] == 10
    assert plan["layer_summary"]["large_bottom_small_top"] is True
    error_codes = {f["code"] for f in plan["validation"]["findings"] if f["severity"] == "error"}
    assert not error_codes & {"OVERLAP", "WIDTH_OVERFLOW", "LENGTH_OVERFLOW", "HEIGHT_OVERFLOW",
                              "RESERVE_VIOLATION", "INSUFFICIENT_SUPPORT"}


def test_each_box_is_solved_against_its_own_confirmed_dimensions():
    """40HC and 40HQ are not the same box any more.

    The confirmed 40HC figures (11800x2350x2650) are smaller than the 40HQ ones
    (12032x2352x2698), so the same 22-box fixture no longer closes in a 40HC.
    That is the correction showing up where it should — as capacity, reported
    honestly — instead of as cargo quietly pushed past a boundary.
    """
    hq = plan_from_workbook(FIXTURE.read_bytes(), "40HQ", strategy_options=STRATEGY)
    hc = plan_from_workbook(FIXTURE.read_bytes(), "40HC", strategy_options=STRATEGY)

    assert hq["summary"]["placed_count"] == 22
    assert hc["summary"]["placed_count"] == 20
    assert hc["summary"]["unplaced_count"] == 2
    # Nothing is invented to make the smaller box look full.
    assert hc["summary"]["placed_count"] + hc["summary"]["unplaced_count"] == 22
    # And they are no longer interchangeable, which is the whole point.
    assert hq["solve"]["placements"] != hc["solve"]["placements"]


def test_cj_22_boxes_build_true_two_layer_plan():
    plan = plan_from_workbook(FIXTURE.read_bytes(), "45HQ", strategy_options=STRATEGY)
    assert plan["summary"]["placed_count"] == 22
    assert plan["summary"]["unplaced_count"] == 0
    assert plan["summary"]["bottom_count"] == 12
    assert plan["summary"]["top_count"] == 10
    assert plan["summary"]["stack_count"] == 10
    assert plan["summary"]["bottom_mass_kg"] == pytest.approx(10030.0)
    assert plan["summary"]["top_mass_kg"] == pytest.approx(5020.0)
    assert plan["strategy"]["layer_summary"]["heavy_bottom_light_top"] is True
    assert plan["strategy"]["layer_summary"]["large_bottom_small_top"] is True
    assert plan["status"] == "CONDITIONAL"
    assert plan["strategy"]["validation"]["verification_mode"] == "TRIAL"
    assert plan["strategy"]["validation"]["formal_ready"] is False
    assert plan["summary"]["top_load_unverified_count"] == 10
    assert "TOP_LOAD_UNVERIFIED" in {f["code"] for f in plan["validation"]["findings"]}
    assert not {"OVERLAP", "HEIGHT_OVERFLOW", "WIDTH_OVERFLOW"} & {
        f["code"] for f in plan["validation"]["findings"] if f["severity"] == "error"
    }


def test_every_stack_has_support_and_heavy_below():
    plan = plan_from_workbook(FIXTURE.read_bytes(), "45HQ", strategy_options=STRATEGY)
    by_id = {p["cargo_id"]: p for p in plan["solve"]["placements"]}
    tops = [p for p in plan["solve"]["placements"] if p["tier"] == 1]
    assert len(tops) == 10
    for top in tops:
        assert top["support_below"]
        base = by_id[top["support_below"][0]]
        assert top["stack_id"] == base["stack_id"]
        assert top["z"] == pytest.approx(base["z"] + base["height_mm"])
        assert top["gross_weight_kg"] <= base["gross_weight_kg"]
        assert top["x"] >= base["x"] - 0.01
        assert top["y"] >= base["y"] - 0.01
        assert top["x"] + top["length_mm"] <= base["x"] + base["length_mm"] + 0.01
        assert top["y"] + top["width_mm"] <= base["y"] + base["width_mm"] + 0.01
        assert "承压待确认" in " ".join(top["warnings"])


def test_explicitly_non_stackable_is_not_stacked():
    packages = [pkg("HEAVY", 1000, 800, 500, 1000, stackable_known=True, stackable=False),
                pkg("LIGHT", 500, 400, 300, 100)]
    plan = _plan(packages)
    assert plan["summary"]["stack_count"] == 0
    assert all(p["tier"] == 0 for p in plan["solve"]["placements"])


def test_known_top_load_is_enforced():
    packages = [pkg("HEAVY", 1000, 800, 500, 1000, stackable_known=True, stackable=True,
                    top_load=50, layers=2),
                pkg("LIGHT", 500, 400, 300, 100, stackable_known=True, stackable=True)]
    plan = _plan(packages)
    assert plan["summary"]["stack_count"] == 0


def test_insufficient_footprint_support_is_not_paired():
    packages = [pkg("HEAVY", 1000, 500, 500, 1000), pkg("TOO_WIDE", 800, 600, 300, 100)]
    plan = _plan(packages)
    assert plan["summary"]["stack_count"] == 0


def test_stack_height_must_fit_container():
    packages = [pkg("TALL", 1000, 800, 2200, 1000), pkg("TOP", 500, 400, 500, 100)]
    plan = _plan(packages)
    assert plan["summary"]["stack_count"] == 0


def test_rotation_is_used_when_needed_for_support():
    # Top is 500 x 1000; as declared it cannot sit on a 900 x 900 base, but
    # rotating it gives a 1000 x 500 footprint, which still does not fit.  Use a
    # 1000 x 500 base so the rotated top fits.
    packages = [pkg("BASE", 1000, 900, 500, 1000), pkg("TOP", 500, 1000, 300, 100)]
    plan = _plan(packages)
    by_id = {p["cargo_id"]: p for p in plan["solve"]["placements"]}
    top = next(p for p in plan["solve"]["placements"] if p["cargo_id"] == "TOP")
    assert top["tier"] == 1
    base = by_id[top["support_below"][0]]
    assert top["x"] >= base["x"] - 0.01
    assert top["y"] >= base["y"] - 0.01
    assert top["x"] + top["length_mm"] <= base["x"] + base["length_mm"] + 0.01
    assert top["y"] + top["width_mm"] <= base["y"] + base["width_mm"] + 0.01


def test_large_volume_is_preferred_as_bottom():
    packages = [pkg("LARGE", 1000, 1000, 1000, 600),
                pkg("SMALL", 500, 500, 500, 500)]
    plan = _plan(packages)
    by_id = {p["cargo_id"]: p for p in plan["solve"]["placements"]}
    assert by_id["LARGE"]["tier"] == 0
    assert by_id["SMALL"]["tier"] == 1
    assert by_id["SMALL"]["support_below"] == ["LARGE"]
    assert plan["layer_summary"]["large_bottom_small_top"] is True


def test_formal_mode_rejects_unverified_stack_data():
    packages = [pkg("BASE", 1000, 900, 500, 1000), pkg("TOP", 500, 800, 300, 100)]
    plan = build_plan([], packages, get_profile("40GP"), strategy_options={
        "strategy_code": "TWO_LAYER_WEIGHT_AWARE", "trial_mode": False,
    })
    codes = {f["code"] for f in plan["validation"]["findings"]}
    assert plan["status"] == "INFEASIBLE"
    assert "STACK_NOT_CONFIRMED" in codes
    assert "STACK_DATA_MISSING" in codes


def test_two_layer_is_reproducible():
    packages = [pkg("BASE", 1000, 900, 500, 1000), pkg("TOP", 500, 800, 300, 100)]
    first = _plan(packages)
    second = _plan(packages)
    assert first["solve"]["placements"] == second["solve"]["placements"]
    assert first["layer_summary"] == second["layer_summary"]


def test_layer_filter_diagram_contains_only_requested_layer():
    from app.services.loading.diagrams import render_view
    from app.services.loading.solver import Placement
    plan = _plan([pkg("BASE", 1000, 900, 500, 1000), pkg("TOP", 500, 800, 300, 100)])
    placements = [Placement(**{k: v for k, v in p.items() if k in Placement.__dataclass_fields__})
                  for p in plan["solve"]["placements"]]
    top_svg = render_view("top", placements, get_profile("40GP"), status=plan["status"],
                          strategy=plan["strategy"], layer_filter="top")
    assert 'data-cargo-id="TOP"' in top_svg
    assert 'data-cargo-id="BASE"' not in top_svg
    bottom_svg = render_view("top", placements, get_profile("40GP"), status=plan["status"],
                             strategy=plan["strategy"], layer_filter="bottom")
    assert 'data-cargo-id="BASE"' in bottom_svg
    assert 'data-cargo-id="TOP"' not in bottom_svg


def test_two_layer_plan_can_be_saved_and_restored(app_env):
    packages = [pkg("BASE", 1000, 900, 500, 1000), pkg("TOP", 500, 800, 300, 100)]
    plan = _plan(packages)
    saved = app_env.post("/api/v1/loading/plans", json={
        "name": "双层保存验收", "container_code": "40GP",
        "plan": plan, "input_data": {"packages": [p.__dict__ for p in packages],
                                      "strategy": STRATEGY},
    })
    assert saved.status_code == 201, saved.text
    plan_id = saved.json()["data"]["plan_id"]
    got = app_env.get(f"/api/v1/loading/plans/{plan_id}")
    assert got.status_code == 200
    restored = got.json()["data"]["plan"]
    assert restored["strategy"]["strategy_code"] == "TWO_LAYER_WEIGHT_AWARE"
    assert restored["layer_summary"] == plan["layer_summary"]
    assert restored["solve"]["placements"] == plan["solve"]["placements"]
