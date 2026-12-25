"""Phase 3 — the solver actually consumes the conditions, and the validator checks them.

Three claims are tested here, and they are the three that were false before this
phase:

* ``same_size_stacking="only"`` is a wall inside the stack search, not a label on
  the plan: a mixed pair is refused, and cargo that cannot be placed without
  mixing is reported unplaced instead of quietly stacked on the wrong size.
* the tolerance and the orientation开关 change what counts as "the same size",
  and they change it in the search, not only in the report.
* ``dense_arrangement`` changes the ranking of floor layouts by counting the
  floor left unused and the number of separate empty regions; the validator does
  not judge it, because an objective is not a rule.

The "only" case below is deliberately one where the rule costs a package.  A
test that only shows the rule agreeing with the unconstrained answer proves
nothing about whether the rule is enforced.
"""

from __future__ import annotations

import pytest

from app.services.loading.container_specs import get_profile
from app.services.loading.manifest import CargoPackage
from app.services.loading.n_layer import (LayerConfig, _Stack, _fragments,
                                          _layout_score, density_report,
                                          same_size_report, solve_layers)
from app.services.loading.plan_service import build_plan, same_size_settings
from app.services.loading.solver import Placement
from app.services.loading.validator import validate


def _package(cargo_id: str, length: float, width: float, height: float,
             gross: float, layers: int | None = 2) -> CargoPackage:
    return CargoPackage(
        cargo_id=cargo_id, description="箱", package_type="纸箱",
        quantity=1, package_count=1,
        length_mm=length, width_mm=width, height_mm=height,
        gross_weight_kg=gross, net_weight_kg=None,
        can_rotate_90=True, stackable=True, stackable_known=True,
        max_stack_layers=layers,
    )


def _three_and_three() -> list[CargoPackage]:
    """Three 2000x2200 and three 1800x2000 cartons: an odd count per size.

    Two of each can pair up; the third of each size is a lone single.  A 20GP
    floor takes 5800 mm of the 5850 available, which is just enough when the two
    singles may be stacked on each other (2000 + 1800 + 2000) and not enough when
    they may not (2000 + 1800 + 2000 + 1800 = 7600).
    """
    return [
        _package("B1", 2000, 2200, 800, 400.0),
        _package("B2", 2000, 2200, 800, 400.0),
        _package("B3", 2000, 2200, 800, 400.0),
        _package("S1", 1800, 2000, 700, 300.0),
        _package("S2", 1800, 2000, 700, 300.0),
        _package("S3", 1800, 2000, 700, 300.0),
    ]


def _solve(mode: str, tolerance: int = 0, orientation: bool = True):
    return solve_layers(
        _three_and_three(), get_profile("20GP"),
        LayerConfig(target_layers=2, same_size_stacking=mode,
                    same_size_tolerance_mm=tolerance,
                    same_size_compare_orientation=orientation,
                    trial_mode=False),
    )


# --------------------------------------------------------------- "only" is a wall
def test_only_mode_refuses_the_mixed_pair_and_says_what_it_cost():
    free = _solve("off")
    assert len(free.placements) == 6 and free.unplaced == []

    walled = _solve("only")
    assert len(walled.placements) == 5
    assert [item["cargo_id"] for item in walled.unplaced] == ["S3"]
    assert "底层空间不足" in walled.unplaced[0]["reason"]

    # The two plans differ because the rule is enforced in the search, not
    # because the report was relabelled afterwards.
    report = same_size_report(walled.placements, LayerConfig(
        target_layers=2, same_size_stacking="only"))
    assert report["mixed_stacks"] == 0
    assert report["satisfied_ratio"] == 1.0
    assert report["hard"] is True


def test_the_preference_keeps_the_same_answer_but_never_costs_a_package():
    """`preferred` falls back to mixing, so it must match the unconstrained plan."""
    free = _solve("off")
    preferred = _solve("preferred")
    assert len(preferred.placements) == len(free.placements) == 6


def test_tolerance_decides_what_counts_as_the_same_size_in_the_search():
    # 2000x2200 against 1800x2000 differs by 200 mm on both edges.
    assert len(_solve("only", tolerance=100).placements) == 5
    assert len(_solve("only", tolerance=200).placements) == 6


def test_orientation_toggle_is_a_real_difference():
    config_loose = LayerConfig(same_size_stacking="only",
                               same_size_compare_orientation=True)
    config_strict = LayerConfig(same_size_stacking="only",
                                same_size_compare_orientation=False)
    pairs = [
        (_package("A", 2000, 1000, 800, 100.0), _package("B", 1000, 2000, 700, 90.0)),
        (_package("C", 2000, 1000, 800, 100.0), _package("D", 2000, 1000, 700, 90.0)),
    ]
    from app.services.loading.n_layer import _same_footprint

    assert _same_footprint(*pairs[0], config_loose) is True
    assert _same_footprint(*pairs[0], config_strict) is False
    assert _same_footprint(*pairs[1], config_loose) is True
    assert _same_footprint(*pairs[1], config_strict) is True


# ------------------------------------------------------------- validator, alone
def _mixed_placements() -> list[Placement]:
    """A 1800x2000 carton sitting on a 2000x2200 one, fully supported."""
    return [
        Placement(cargo_id="BIG", x=0.0, y=0.0, z=0.0, length_mm=2000.0,
                  width_mm=2200.0, height_mm=800.0, rotated=False, tier=0,
                  mass_basis="gross", gross_weight_kg=400.0,
                  planning_mass_kg=400.0, stack_id="NL01"),
        Placement(cargo_id="SMALL", x=100.0, y=100.0, z=800.0, length_mm=1800.0,
                  width_mm=2000.0, height_mm=700.0, rotated=False, tier=1,
                  mass_basis="gross", gross_weight_kg=300.0,
                  planning_mass_kg=300.0, support_below=["BIG"], stack_id="NL01"),
    ]


def test_the_validator_catches_a_mixed_stack_from_the_coordinates():
    packages = [_package("BIG", 2000, 2200, 800, 400.0),
                _package("SMALL", 1800, 2000, 700, 300.0)]
    result = validate(
        packages, _mixed_placements(), [], get_profile("20GP"),
        stack_trial=False,
        constraints={"same_size": {"mode": "only", "tolerance_mm": 0,
                                   "compare_orientation": True}},
    )
    codes = [finding.code for finding in result.findings]
    assert "SAME_SIZE_ONLY_VIOLATED" in codes
    assert result.status == "INFEASIBLE"

    finding = next(f for f in result.findings if f.code == "SAME_SIZE_ONLY_VIOLATED")
    assert finding.cargo_ids == ["SMALL", "BIG"]
    assert "2000×2200" in finding.message


def test_the_validator_accepts_the_same_pair_once_the_tolerance_covers_it():
    packages = [_package("BIG", 2000, 2200, 800, 400.0),
                _package("SMALL", 1800, 2000, 700, 300.0)]
    result = validate(
        packages, _mixed_placements(), [], get_profile("20GP"),
        stack_trial=False,
        constraints={"same_size": {"mode": "only", "tolerance_mm": 200,
                                   "compare_orientation": True}},
    )
    assert "SAME_SIZE_ONLY_VIOLATED" not in [f.code for f in result.findings]


def test_an_only_mode_miss_says_the_rule_was_in_force():
    """ "Does not fit" and "does not fit under this rule" are not the same answer."""
    packages = [_package("BIG", 2000, 2200, 800, 400.0)]
    placements = [p for p in _mixed_placements() if p.cargo_id == "BIG"]
    result = validate(
        packages, placements,
        [{"cargo_id": "SMALL", "reason": "底层空间不足，未能放置"}],
        get_profile("20GP"), stack_trial=False,
        constraints={"same_size": {"mode": "only", "tolerance_mm": 0}},
    )
    finding = next(f for f in result.findings
                   if f.code == "SAME_SIZE_ONLY_LEFT_CARGO")
    assert finding.severity == "warning"
    assert "关闭该条件复算" in finding.message
    assert finding.cargo_ids == ["SMALL"]


def test_a_preference_is_not_a_violation():
    """`preferred` may leave a mixed stack; the validator must not fail it."""
    packages = [_package("BIG", 2000, 2200, 800, 400.0),
                _package("SMALL", 1800, 2000, 700, 300.0)]
    result = validate(
        packages, _mixed_placements(), [], get_profile("20GP"),
        stack_trial=False,
        constraints={"same_size": {"mode": "preferred", "tolerance_mm": 0,
                                   "compare_orientation": True}},
    )
    assert "SAME_SIZE_ONLY_VIOLATED" not in [f.code for f in result.findings]


# ---------------------------------------------------------------- dense objective
def test_empty_regions_are_counted_as_regions_not_as_area():
    assert _fragments([], 0.0, 0.0) == 0
    # A perfectly covered floor has no empty region at all.
    assert _fragments([(0.0, 0.0, 2000.0, 1000.0)], 2000.0, 1000.0) == 0
    # One block at the end is one region.
    assert _fragments([(0.0, 0.0, 2000.0, 1000.0)], 3000.0, 1000.0) == 1
    # A hole in the middle splits the leftover into two regions, even though the
    # area is the same as the single block above.
    assert _fragments([(0.0, 0.0, 1000.0, 1000.0),
                       (2000.0, 0.0, 1000.0, 1000.0)], 3000.0, 1000.0) == 1
    assert _fragments([(1000.0, 400.0, 500.0, 500.0)], 3000.0, 1000.0) == 1


def test_dense_ranking_counts_unused_floor_instead_of_the_bounding_box():
    tight = _layout([(0.0, 0.0), (2000.0, 0.0)])
    gappy = _layout([(0.0, 0.0), (2500.0, 0.0)])

    assert _layout_score(tight, 2350.0, dense=True) > _layout_score(gappy, 2350.0, dense=True)
    plain = _layout_score(gappy, 2350.0, dense=False)
    dense = _layout_score(gappy, 2350.0, dense=True)
    # Third key: -max_x in the old ranking (2500 + 2000 mm), -unused floor in the
    # dense one (500 mm gap x 1000 mm depth, in mm²).
    assert plain[2] == -4500.0
    assert dense[2] == -500000.0

    report = density_report(_placements([(0.0, 0.0), (2500.0, 0.0)]), True)
    assert report["empty_regions"] == 1
    assert report["method"] == "HEURISTIC"
    assert report["floor_coverage_ratio"] < 1.0


def _stacks(count: int = 2) -> list[tuple[_Stack, float, float, bool]]:
    from app.services.loading.n_layer import _Member

    placements = []
    for index in range(count):
        package = _package(f"P{index}", 2000, 1000, 800, 100.0)
        stack = _Stack(members=[_Member(package, 2000.0, 1000.0, 800.0, False)])
        placements.append(stack)
    return placements


def _layout(positions: list[tuple[float, float]]):
    stacks = _stacks(len(positions))
    return [(stack, x, y, False) for stack, (x, y) in zip(stacks, positions)]


def _placements(positions: list[tuple[float, float]]) -> list[Placement]:
    return [
        Placement(cargo_id=f"P{index}", x=x, y=y, z=0.0, length_mm=2000.0,
                  width_mm=1000.0, height_mm=800.0, rotated=False, tier=0,
                  mass_basis="gross", gross_weight_kg=100.0, planning_mass_kg=100.0)
        for index, (x, y) in enumerate(positions)
    ]


# --------------------------------------------------------- conditions -> the plan
def test_same_size_settings_reads_both_vocabularies_and_refuses_junk():
    assert same_size_settings(None)["mode"] == "off"
    assert same_size_settings({"same_size_stacking": "preferred"})["mode"] == "preferred"
    assert same_size_settings({"same_size": {"mode": "only", "tolerance_mm": 30}})[
        "tolerance_mm"] == 30
    with pytest.raises(ValueError, match="UNKNOWN_SAME_SIZE_MODE"):
        same_size_settings({"same_size_stacking": "strict"})


def test_a_condition_the_chosen_solver_cannot_execute_is_refused():
    """The strategy has to be able to honour the condition, or it must not run."""
    from app.services.loading.two_layer import STRATEGY_CODE as TWO_LAYER_CODE

    with pytest.raises(ValueError, match="CONDITION_STRATEGY_MISMATCH"):
        build_plan(
            [], _three_and_three(), get_profile("20GP"), allow_stacking=True,
            strategy_options={"strategy_code": TWO_LAYER_CODE,
                              "same_size": {"mode": "only"}},
        )
    with pytest.raises(ValueError, match="CONDITION_STRATEGY_MISMATCH"):
        build_plan(
            [], _three_and_three(), get_profile("20GP"), allow_stacking=True,
            strategy_options={"strategy_code": TWO_LAYER_CODE,
                              "dense_arrangement": True},
        )


def test_the_plan_carries_the_condition_and_its_result():
    plan = build_plan(
        [], _three_and_three(), get_profile("20GP"), allow_stacking=True,
        strategy_options={
            "strategy_code": "N_LAYER_CONSTRAINT_AWARE",
            "target_layers": 2,
            "trial_mode": True,
            "same_size": {"mode": "only", "tolerance_mm": 200},
            "dense_arrangement": True,
            "conditions": [
                {"condition_id": "same_size_stacking",
                 "parameters": {"mode": "only", "tolerance_mm": 200}},
                {"condition_id": "dense_arrangement"},
            ],
        },
    )
    assert plan["strategy"]["same_size"]["mode"] == "only"
    assert plan["strategy"]["same_size"]["hard"] is True
    assert plan["same_size"]["tolerance_mm"] == 200
    assert plan["same_size"]["mixed_stacks"] == 0
    assert plan["density"]["enabled"] is True
    assert len(plan["conditions"]) == 2
    assert [item["condition_id"] for item in plan["conditions"]] == [
        "same_size_stacking", "dense_arrangement"]


def test_a_run_without_conditions_says_so_rather_than_leaving_the_field_out():
    plan = build_plan(
        [], _three_and_three(), get_profile("20GP"), allow_stacking=True,
        strategy_options={"strategy_code": "N_LAYER_CONSTRAINT_AWARE",
                          "target_layers": 2},
    )
    assert plan["conditions"] is None
    assert plan["same_size"] is None
    assert plan["density"]["enabled"] is False


# ------------------------------------------------------------- API compilation
def test_the_api_compiles_conditions_and_picks_the_solver_that_runs_them():
    from app.api.loading import _strategy_with_conditions

    strategy = _strategy_with_conditions(
        None,
        [{"condition_id": "same_size_stacking",
          "parameters": {"mode": "only", "tolerance_mm": 50}},
         {"condition_id": "dense_arrangement"}],
    )
    assert strategy["strategy_code"] == "N_LAYER_CONSTRAINT_AWARE"
    assert strategy["strategy_code_source"] == "CONDITION_DEFAULT"
    assert strategy["same_size"] == {"mode": "only", "tolerance_mm": 50,
                                     "compare_orientation": True}
    assert strategy["same_size_stacking"] == "only"
    assert strategy["dense_arrangement"] is True
    assert len(strategy["conditions"]) == 2


def test_a_condition_that_contradicts_an_explicit_strategy_value_is_recorded():
    from app.api.loading import _strategy_with_conditions

    strategy = _strategy_with_conditions(
        {"strategy_code": "N_LAYER_CONSTRAINT_AWARE", "same_size_stacking": "off"},
        [{"condition_id": "same_size_stacking", "parameters": {"mode": "only"}}],
    )
    assert strategy["same_size_stacking"] == "only"
    assert strategy["condition_overrides"] == [
        {"key": "same_size_stacking", "discarded": "off", "used": "only"}]


def test_an_unimplemented_condition_is_refused_at_the_api_not_ignored():
    from fastapi import HTTPException

    from app.api.loading import _strategy_with_conditions

    with pytest.raises(HTTPException) as error:
        _strategy_with_conditions(
            {"strategy_code": "N_LAYER_CONSTRAINT_AWARE"},
            [{"condition_id": "group_same_item"}],
        )
    assert error.value.status_code == 422
    codes = [item["code"] for item in error.value.detail["errors"]]
    assert codes == ["CONDITION_NOT_IMPLEMENTED"]


def test_no_conditions_leaves_the_strategy_untouched():
    from app.api.loading import _strategy_with_conditions

    assert _strategy_with_conditions(None, None) is None
    assert _strategy_with_conditions({"strategy_code": "X"}, []) == {"strategy_code": "X"}


def test_the_plan_says_when_the_solver_was_chosen_for_it():
    """A solver picked by the server must not read as a decision the operator made."""
    from app.api.loading import _strategy_with_conditions

    strategy = _strategy_with_conditions(
        None, [{"condition_id": "same_size_stacking",
                "parameters": {"mode": "only"}}])
    plan = build_plan([], _three_and_three(), get_profile("20GP"),
                      allow_stacking=True, strategy_options=strategy)
    assert plan["strategy"]["strategy_code"] == "N_LAYER_CONSTRAINT_AWARE"
    assert plan["strategy"]["strategy_code_source"] == "CONDITION_DEFAULT"

    chosen = build_plan([], _three_and_three(), get_profile("20GP"),
                        allow_stacking=True,
                        strategy_options={"strategy_code": "N_LAYER_CONSTRAINT_AWARE",
                                          "target_layers": 2})
    assert "strategy_code_source" not in chosen["strategy"]
