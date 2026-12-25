"""V2.1 Gate 3 acceptance: the scorer decides, it does not just report.

Two things are asserted here:

* the profile's ``objectives`` change *which container a bucket goes to*, not
  only the wording of the report;
* the score is a real measurement — it reads colour from the manifest and
  payload from the container profile, so a plan cannot "pass" 同色同柜 by having
  no colour data at all.
"""

from __future__ import annotations

import json
from pathlib import Path

from app.services.loading import scoring as S
from app.services.loading.constraints import placement_field
from app.services.loading.manifest import CargoPackage
from app.services.loading.multi_container import plan_multi_container

BACKEND = Path(__file__).resolve().parents[1]


def pkg(i: int, color: str, *, mass: float = 300.0, length: float = 1200.0,
        width: float = 800.0, height: float = 600.0) -> CargoPackage:
    return CargoPackage(
        cargo_id=f"{color}-{i}", description=f"{color} case {i}", package_type="Box",
        quantity=1, package_count=1, length_mm=length, width_mm=width,
        height_mm=height, gross_weight_kg=mass, net_weight_kg=None,
        can_rotate_90=True, stackable=False, stackable_known=True,
        max_top_load_kg=None, max_stack_layers=None, case_id=f"{color}-{i}",
        color_group=color,
    )


def profile(objectives: list[str], *, grouping: bool = True,
            containers: list[str] | None = None) -> dict:
    types = containers or ["20GP", "20GP"]
    return {
        "name": "Scoring Fixture",
        "rules": [],
        "defaults": {
            "container_count": len(types),
            "container_types": types,
            "default_strategy": "TWO_LAYER_WEIGHT_AWARE",
            "enable_color_grouping": grouping,
            "allow_container_auto_add": False,
        },
        "objectives": objectives,
    }


# ------------------------------------------------------------------ bin_rank
def test_a_container_that_already_holds_the_colour_beats_an_empty_one():
    colour_objectives = ["same_color_same_container"]
    together = S.bin_rank(colour_objectives, preferred=False, empty=False,
                          holds_colour=True, fill_after=0.95, mass_after=900.0, index=1)
    empty = S.bin_rank(colour_objectives, preferred=False, empty=True,
                       holds_colour=False, fill_after=0.10, mass_after=100.0, index=0)
    assert together < empty


def test_without_a_colour_objective_the_fullest_container_wins():
    no_colour = ["minimize_cg_offset"]
    together = S.bin_rank(no_colour, preferred=False, empty=False, holds_colour=True,
                          fill_after=0.30, mass_after=900.0, index=1)
    empty = S.bin_rank(no_colour, preferred=False, empty=True, holds_colour=False,
                       fill_after=0.80, mass_after=100.0, index=0)
    assert empty < together


def test_the_customers_own_container_map_outranks_everything():
    objectives = ["same_color_same_container", "minimize_cg_offset"]
    mapped = S.bin_rank(objectives, preferred=True, empty=True, holds_colour=False,
                        fill_after=0.05, mass_after=999.0, index=2)
    ideal = S.bin_rank(objectives, preferred=False, empty=False, holds_colour=True,
                       fill_after=0.99, mass_after=1.0, index=0)
    assert mapped < ideal


def test_mass_only_breaks_ties_when_the_profile_asks_for_it():
    with_mass = S.bin_rank(["minimize_cg_offset"], preferred=False, empty=True,
                           holds_colour=False, fill_after=0.5, mass_after=900.0, index=0)
    with_mass_light = S.bin_rank(["minimize_cg_offset"], preferred=False, empty=True,
                                 holds_colour=False, fill_after=0.5, mass_after=100.0, index=1)
    assert with_mass_light < with_mass

    without = S.bin_rank([], preferred=False, empty=True, holds_colour=False,
                         fill_after=0.5, mass_after=900.0, index=0)
    without_light = S.bin_rank([], preferred=False, empty=True, holds_colour=False,
                               fill_after=0.5, mass_after=100.0, index=1)
    assert without < without_light, "index must break the tie when mass is not an objective"


def test_ranking_is_deterministic():
    args = dict(preferred=False, empty=True, holds_colour=False, fill_after=0.42,
                mass_after=500.0)
    assert S.bin_rank([], index=1, **args) == S.bin_rank([], index=1, **args)


# ---------------------------------------------------------- objectives decide
def test_colour_objective_keeps_a_colour_in_one_container():
    packages = [pkg(i, "RED") for i in range(1, 5)] + [pkg(i, "BLUE") for i in range(1, 5)]
    result = plan_multi_container(packages, None, None,
                                  profile(["same_color_same_container"]))
    assert result["ok"] is True
    assert result["container_count"] == 2
    holders = {c["container_label"]: c for c in result["scoring"]["containers"]}
    assert holders["C1"]["color_groups"] == ["RED"]
    assert holders["C2"]["color_groups"] == ["BLUE"]
    assert result["scoring"]["colour_splits"] == {}
    assert result["scoring"]["objectives"]["same_color_same_container"]["satisfied"] is True


def test_without_the_objective_the_same_cargo_is_packed_into_one_container():
    """Same cargo, same containers, no colour objective -> a different answer.

    This is the proof that the objective list is wired into the allocator and
    not just printed at the end.
    """
    packages = [pkg(i, "RED") for i in range(1, 5)] + [pkg(i, "BLUE") for i in range(1, 5)]
    result = plan_multi_container(packages, None, None, profile([]))
    assert result["ok"] is True
    assert result["container_count"] == 1
    assert result["scoring"]["objectives"] == {}


# ------------------------------------------------------------------ scoring
def test_score_and_parts_are_consistent():
    packages = [pkg(i, "RED") for i in range(1, 5)]
    result = plan_multi_container(packages, None, None, profile(["heavy_bottom"]))
    scoring = result["scoring"]
    numbers = scoring["score_parts"]
    assert scoring["score"] == round(
        numbers["placed_packages"] + numbers["objectives"]
        + numbers["floor_utilization"] + numbers["mass_balance"], 3)
    assert result["score"] == scoring["score"]
    assert result["score_parts"] == numbers


def test_a_loaded_package_always_outweighs_every_soft_objective():
    assert S.PACKAGE_WEIGHT > sum(S.OBJECTIVE_WEIGHTS.values())


def test_colour_is_read_from_the_manifest_not_the_placement():
    """A placement carries no colour; reading it there would fake a pass."""
    packages = [pkg(i, "RED") for i in range(1, 3)] + [pkg(i, "BLUE") for i in range(1, 3)]
    result = plan_multi_container(packages, None, None,
                                  profile(["same_color_same_container"]))
    container = result["containers"][0]
    placement = container["solve"]["placements"][0]
    assert "color_group" not in placement
    assert placement_field(placement, "cargo_id")
    assert result["scoring"]["containers"][0]["color_groups"]


def test_payload_comes_from_the_container_profile():
    packages = [pkg(i, "RED") for i in range(1, 3)]
    result = plan_multi_container(packages, None, None, profile([]))
    metrics = result["scoring"]["containers"][0]
    assert metrics["payload_kg"] > 0, "payload must be read, not assumed"
    assert metrics["payload_usage"] > 0
    assert metrics["volume_utilization"] > 0


def test_container_score_survives_an_empty_plan():
    metrics = S.container_score({})
    assert metrics["placed_count"] == 0
    assert metrics["floor_utilization"] == 0.0
    assert metrics["payload_usage"] == 0.0
    assert metrics["heavy_bottom"] is True


def test_unknown_objective_is_ignored_not_invented():
    packages = [pkg(i, "RED") for i in range(1, 3)]
    result = plan_multi_container(packages, None, None,
                                  profile(["make_it_look_good"]))
    assert "make_it_look_good" not in result["scoring"]["objectives"]


def test_heavy_bottom_objective_detects_an_upside_down_stack():
    plan = {
        "container": {"internal_length_mm": 5898, "internal_width_mm": 2352,
                      "internal_height_mm": 2393, "max_payload_kg": 28000},
        "summary": {"placed_count": 2, "total_mass_kg": 800.0,
                    "used_volume_m3": 2.0, "max_loaded_height_mm": 1200.0},
        "manifest": [{"cargo_id": "A", "color_group": "RED"},
                     {"cargo_id": "B", "color_group": "RED"}],
        "solve": {"placements": [
            {"cargo_id": "A", "tier": 0, "z": 0.0, "height_mm": 600.0, "length_mm": 1200.0,
             "width_mm": 800.0, "gross_weight_kg": 100.0, "support_below": []},
            {"cargo_id": "B", "tier": 1, "z": 600.0, "height_mm": 600.0, "length_mm": 1200.0,
             "width_mm": 800.0, "gross_weight_kg": 700.0, "support_below": ["A"]},
        ]},
    }
    metrics = S.container_score(plan)
    assert metrics["layers"] == 2
    assert metrics["heavy_bottom"] is False


# ------------------------------------------------------- real three-container
def test_real_three_container_plan_scores_the_customer_objectives():
    """The production profile must satisfy its own stated objectives."""
    from app.services.loading.constraints import group_prefixes
    from app.services.loading.excel_engine import CargoItem, inspect_workbook, to_packages

    profile_data = json.loads(
        (BACKEND / "app/resources/sample_customer_profile.json").read_text(encoding="utf-8"))
    workbook = BACKEND.parent / "samples" / "PL-示例贸易-2026029(2).xlsx"
    preview = inspect_workbook(workbook.read_bytes(), workbook.name, None, None, None)
    packages = to_packages([CargoItem(**item) for item in preview["items"]],
                           expand_quantity=True)
    result = plan_multi_container(
        packages, list(profile_data["defaults"]["container_types"]), None, profile_data)

    # V3.0.1: 79/80 under the authoritative 5850 20GP preset (JS-2 unplaced);
    # package_count is still 80.  See reports/V3.0.1/DEMO2026001_79v80_根因诊断.json.
    assert result["placed_count"] == 79
    assert result["package_count"] == 80
    assert result["container_count"] == 3
    objectives = result["scoring"]["objectives"]
    declared = {str(o).lower() for o in profile_data["objectives"]}
    assert set(objectives) <= declared
    for name, check in objectives.items():
        if name == "maximize_loaded_packages":
            # V3.0.1: under the authoritative 5850 preset this shipment is 79/80
            # (JS-2 cannot fit in C3).  "maximize" cannot be fully satisfied, but
            # the plan still loads the maximum achievable under the shorter box.
            assert "79/80" in check["detail"], f"{name}: {check['detail']}"
            continue
        assert check["satisfied"] is True, f"{name}: {check['detail']}"
    assert result["scoring"]["colour_splits"] == {}
    assert group_prefixes(profile_data)  # profile still owns its grouping
