"""`same_size_stacking` — the customer rule "identical cartons stack together".

Two things have to hold at once:

* the preference must be visible in the result (no 1550 mm case sitting on a
  1740 mm one when the floor can take it), and
* it must never cost loading space, because that is what "尽量" means.  The
  strict pass is tried first and is kept only when it places everything.
"""

from __future__ import annotations

import pytest

from app.services.loading.container_specs import get_profile
from app.services.loading.manifest import CargoPackage
from app.services.loading.n_layer import (LayerConfig, build_stacks, solve_layers,
                                          strategy_block)

#: The nine cases of the SampleShipper 11.8 booking note, dims from column K and gross
#: from column J.  Three of them (06/07/08) are the same 1740x1300x1080 box,
#: which is the whole point of the test.
BOXES = [
    ("SZM-01", 1360, 780, 530, 350.0),
    ("SZM-02", 1550, 960, 680, 260.0),
    ("SZM-03", 1420, 960, 1100, 420.0),
    ("SZM-04", 1560, 740, 900, 500.0),
    ("SZM-05", 2460, 2000, 1670, 950.0),
    ("SZM-06", 1740, 1300, 1080, 390.0),
    ("SZM-07", 1740, 1300, 1080, 390.0),
    ("SZM-08", 1740, 1300, 1080, 400.0),
    ("SZM-09", 4780, 2180, 880, 1790.0),
]


def _packages() -> list[CargoPackage]:
    return [
        CargoPackage(
            cargo_id=cargo_id, description="罐体", package_type="木箱",
            quantity=1, package_count=1,
            length_mm=length, width_mm=width, height_mm=height,
            gross_weight_kg=gross, net_weight_kg=None,
            can_rotate_90=True, stackable=False, stackable_known=False,
        )
        for cargo_id, length, width, height, gross in BOXES
    ]


def _footprint(package: CargoPackage) -> tuple[float, float]:
    a, b = float(package.length_mm), float(package.width_mm)
    return (min(a, b), max(a, b))


def _vertical_groups(placements) -> dict[tuple[float, float], list]:
    groups: dict[tuple[float, float], list] = {}
    for placement in placements:
        groups.setdefault((round(placement.x, 1), round(placement.y, 1)), []).append(placement)
    return groups


def _mixed_stacks(packages: list[CargoPackage], config: LayerConfig):
    stacks, _blocked = build_stacks(packages, config, get_profile("40HC").internal_height_mm)
    mixed = []
    for stack in stacks:
        footprints = {_footprint(m.package) for m in stack.members}
        if len(footprints) > 1:
            mixed.append([m.package.cargo_id for m in stack.members])
    return stacks, mixed


def test_preferred_keeps_identical_cases_together_and_never_mixes_sizes():
    container = get_profile("40HC")
    config = LayerConfig(same_size_stacking="preferred")
    result = solve_layers(_packages(), container, config)

    placed = {p.cargo_id for p in result.placements}
    assert placed == {cargo_id for cargo_id, *_ in BOXES}
    assert result.unplaced == []

    # Read the answer off the plan itself, not off the stack builder: every
    # column of boxes standing on one floor position must be one and the same
    # footprint class.
    groups = _vertical_groups(result.placements)
    for key, members in groups.items():
        footprints = {(min(p.length_mm, p.width_mm), max(p.length_mm, p.width_mm))
                      for p in members}
        assert len(footprints) == 1, (key, [p.cargo_id for p in members])

    # The three identical cases must share at most two floor positions, and the
    # one that is lifted must be identical to the one under it.
    three = [p for p in result.placements if p.cargo_id in {"SZM-06", "SZM-07", "SZM-08"}]
    floors = {(round(p.x, 1), round(p.y, 1)) for p in three if p.z == 0}
    assert len(floors) == 2, sorted(floors)
    stacked = [p for p in three if p.z > 0]
    assert len(stacked) == 1, [p.cargo_id for p in stacked]
    assert stacked[0].z == pytest.approx(1080.0)

    # 2160 = two 1080 boxes; anything taller means a different case got lifted
    # up there, or the box found room on the 4780 case which is another size.
    assert max(p.z + p.height_mm for p in result.placements) <= 2160.1


def test_without_the_rule_the_solver_does_mix_sizes():
    """Control: the preference is doing real work, not restating the default."""
    config = LayerConfig()
    _stacks, mixed = _mixed_stacks(_packages(), config)
    assert mixed, "the default solver used to mix sizes on this cargo"


def test_the_rule_is_recorded_in_the_plan_strategy_block():
    block = strategy_block(LayerConfig(same_size_stacking="preferred"), get_profile("40HC"))
    assert block["same_size_stacking"] == "preferred"
    assert strategy_block(LayerConfig(), get_profile("40HC"))["same_size_stacking"] == "off"


def test_an_unknown_mode_is_rejected_rather_than_silently_ignored():
    with pytest.raises(ValueError, match="INVALID_SAME_SIZE_STACKING"):
        LayerConfig(same_size_stacking="strict").validate()


@pytest.mark.parametrize("strict_placed,mixed_placed,expected_calls", [
    (9, 9, 1),   # strict already loaded everything: don't even try mixing
    (7, 9, 2),   # strict came up short and mixing recovers: take the mixed plan
    (7, 7, 2),   # mixing recovers nothing: keep the customer's preference
])
def test_fallback_only_wins_when_it_actually_places_more(
        monkeypatch, strict_placed, mixed_placed, expected_calls):
    from types import SimpleNamespace

    from app.services.loading import n_layer

    calls: list[bool] = []

    def fake_solve(packages, container, config, preference=None):
        # V3.0.1: match the production _solve_once signature (4th arg is the
        # loading preference).  The fallback logic under test does not use it.
        calls.append(config.merge_singles)
        count = strict_placed if not config.merge_singles else mixed_placed
        return SimpleNamespace(placements=[object()] * count, unplaced=[])

    monkeypatch.setattr(n_layer, "_solve_once", fake_solve)
    result = n_layer.solve_layers(_packages(), get_profile("40HC"),
                                  LayerConfig(same_size_stacking="preferred"))

    assert len(calls) == expected_calls
    if expected_calls == 1:
        assert result.placements and len(result.placements) == strict_placed
    elif mixed_placed > strict_placed:
        assert len(result.placements) == mixed_placed
    else:
        assert len(result.placements) == strict_placed
