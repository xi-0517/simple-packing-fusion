"""P0.3: every container slot carries its own dimensions.

The point of this file is that "per slot" is not a label on a form.  A slot's
length, width, height and corner height have to reach the capacity pre-filter,
the payload ceiling, the spatial solve, the utilisation figures, the drawings,
the exports and the saved scenario — otherwise the operator is editing numbers
that nothing reads.

There is one more rule worth stating out loud: none of this may leak backwards.
A template or a hand-typed dimension belongs to the slot that wore it; the
built-in preset, and every plan already saved, must come out unchanged.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from app.services.loading.container_slots import (normalise_slots, resolve_slots,
                                                  slot_summary)
from app.services.loading.container_specs import get_profile
from app.services.loading.manifest import CargoPackage
from app.services.loading.multi_container import plan_multi_container

BACKEND = Path(__file__).resolve().parents[1]
SAMPLE = BACKEND.parent / "samples" / "PL-示例贸易-2026029(2).xlsx"
PROFILE = json.loads(
    (BACKEND / "app/resources/sample_customer_profile.json").read_text(encoding="utf-8"))

#: A "20GP as the business actually loads it": the usable length, not the internal
#: one.  This is exactly what a user-authored template is for.
USABLE_20GP = {
    "internal_length_mm": 5800,
    "internal_width_mm": 2350,
    "internal_height_mm": 2350,
    "corner_height_mm": 2250,
}


def _package(cargo_id, length=1000, width=800, height=900, mass=100.0, count=1):
    return CargoPackage(
        cargo_id=cargo_id, description=cargo_id, package_type="Carton",
        quantity=count, package_count=count, length_mm=length, width_mm=width,
        height_mm=height, gross_weight_kg=mass, net_weight_kg=None,
        can_rotate_90=True, stackable=False, stackable_known=True,
    )


def _packages(n=6):
    return [_package(f"P{i:02d}", length=900 + i * 10) for i in range(n)]


def _by_label(result):
    return {row["label"]: row for row in result["container_slots"]}


# ------------------------------------------------------------- the slot itself
def test_a_slot_resolves_its_overrides_onto_its_preset():
    specs, profiles = resolve_slots([{"code": "20GP", "overrides": USABLE_20GP}], None)

    assert specs[0].overrides["internal_length_mm"] == 5800
    assert profiles[0].internal_length_mm == 5800
    assert profiles[0].internal_height_mm == 2350
    # Everything the slot did not mention still comes from the preset.
    assert profiles[0].door_width_mm == get_profile("20GP").door_width_mm
    assert profiles[0].max_payload_kg == get_profile("20GP").max_payload_kg


def test_a_slot_never_writes_back_into_the_preset():
    resolve_slots([{"code": "20GP", "overrides": USABLE_20GP}], None)

    assert get_profile("20GP").internal_length_mm == 5850
    assert get_profile("20GP").internal_height_mm == 2350


def test_a_bare_list_of_codes_still_works():
    """Every older caller sends codes; nothing about them may change."""
    specs, profiles = resolve_slots(None, ["20GP", "20GP"])

    assert [s.code for s in specs] == ["20GP", "20GP"]
    assert all(not s.overrides for s in specs)
    assert [p.internal_length_mm for p in profiles] == [5850, 5850]


def test_an_unknown_dimension_key_is_dropped_not_smuggled_through():
    specs, _ = resolve_slots([{"code": "20GP", "overrides": {
        "internal_length_mm": 5800, "provenance": "confirmed", "name": "hijack",
    }}], None)

    assert specs[0].overrides == {"internal_length_mm": 5800}


def test_a_slot_reports_where_its_numbers_came_from():
    specs, profiles = resolve_slots([
        {"code": "20GP"},
        {"code": "20GP", "source": "template", "template_id": "t1",
         "template_name": "20GP 可用长度", "overrides": USABLE_20GP},
    ], None)

    plain = slot_summary(specs[0], profiles[0])
    templated = slot_summary(specs[1], profiles[1])

    assert plain["is_preset"] is True and plain["source"] == "preset"
    assert templated["is_preset"] is False
    assert templated["template_name"] == "20GP 可用长度"
    assert templated["capacity_m3"] < plain["capacity_m3"]


# --------------------------------------------------- the slot reaches the solve
def test_each_box_is_solved_with_its_own_dimensions():
    slots = [
        {"code": "20GP"},
        {"code": "20GP", "source": "template", "overrides": USABLE_20GP},
    ]
    result = plan_multi_container(_packages(8), None, None, dict(PROFILE), slots=slots)
    rows = _by_label(result)

    assert rows["C1"]["internal_length_mm"] == 5850
    assert rows["C2"]["internal_length_mm"] == 5800
    # Whatever got solved was solved in the box its slot describes — never in the
    # preset, and never in a sibling's dimensions.
    for plan in result["containers"]:
        row = rows[plan["container_label"]]
        assert plan["container"]["internal_length_mm"] == row["internal_length_mm"]
        assert plan["container"]["internal_height_mm"] == row["internal_height_mm"]
        assert plan["container"]["max_payload_kg"] == row["max_payload_kg"]


def test_the_allocator_filters_on_slot_capacity_not_the_preset():
    """Two boxes share a code; the shrunken one must not be credited with 5850."""
    slots = [
        {"code": "20GP"},
        {"code": "20GP", "overrides": USABLE_20GP},
    ]
    result = plan_multi_container(_packages(2), None, None, dict(PROFILE), slots=slots)
    rows = _by_label(result)

    assert rows["C1"]["capacity_m3"] > rows["C2"]["capacity_m3"]
    assert rows["C2"]["internal_length_mm"] == 5800


def test_a_slot_can_mix_box_types_in_one_plan():
    slots = [{"code": "20GP"}, {"code": "40HC"}]
    result = plan_multi_container(_packages(10), None, None, dict(PROFILE), slots=slots)
    rows = _by_label(result)

    assert rows["C1"]["code"] == "20GP"
    assert rows["C2"]["code"] == "40HC"
    assert rows["C2"]["capacity_m3"] > rows["C1"]["capacity_m3"]


def test_the_receipt_row_carries_the_geometry_that_was_solved():
    slots = [{"code": "20GP", "overrides": USABLE_20GP}]
    result = plan_multi_container(_packages(3), None, None, dict(PROFILE), slots=slots)
    row = result["container_slots"][0]

    assert (row["internal_length_mm"], row["internal_width_mm"],
            row["internal_height_mm"]) == (5800, 2350, 2350)
    assert row["corner_height_mm"] == 2250
    assert row["corner_height_geometry"]["is_uniform_height_limit"] is False
    # The receipt row reports what the container actually achieved, not a copy of
    # the input.
    assert row["used"] is True
    assert row["placed_count"] == 3
    assert row["remaining_length_mm"] is not None


def test_the_scenario_payload_carries_the_slots():
    slots = [
        {"code": "20GP"},
        {"code": "20GP", "source": "template", "template_id": "t1",
         "overrides": USABLE_20GP},
    ]
    result = plan_multi_container(_packages(4), None, None, dict(PROFILE), slots=slots)

    assert [s["code"] for s in result["slot_specs"]] == ["20GP", "20GP"]
    assert result["slot_specs"][1]["overrides"]["internal_length_mm"] == 5800
    # Which is what makes a re-solve reproduce the same geometry.
    assert result["slot_specs"][1]["template_id"] == "t1"


def test_the_receipt_reports_utilisation_against_its_own_capacity():
    """A field the receipt advertises has to be filled, per slot.

    Two boxes share a code and differ in length, so their capacities differ.  The
    utilisation is checked back against each box's own placement volume: a shared
    denominator — the preset, or a sibling's capacity — would show up here.
    """
    slots = [{"code": "20GP"}, {"code": "20GP", "overrides": USABLE_20GP}]
    result = plan_multi_container(_packages(40), None, None, dict(PROFILE), slots=slots)
    rows = _by_label(result)
    plans = {c["container_label"]: c for c in result["containers"]}

    assert rows["C1"]["capacity_m3"] > rows["C2"]["capacity_m3"]
    for label, row in rows.items():
        assert row["used"] is True, label
        assert row["volume_utilization"] is not None, label
        assert 0 <= row["volume_utilization"] <= 1.0001, label
        placed = plans[label]["solve"]["placements"]
        volume = sum(p["length_mm"] * p["width_mm"] * p["height_mm"]
                     for p in placed) / 1e9
        assert abs(row["volume_utilization"] * row["capacity_m3"] - volume) < 0.05, label


def test_an_auto_added_box_copies_the_slot_it_extends():
    profile = json.loads(json.dumps(PROFILE))
    profile["defaults"]["allow_container_auto_add"] = True
    profile["defaults"]["container_count"] = 2
    slots = [{"code": "20GP", "overrides": {"internal_height_mm": 2200}}]

    result = plan_multi_container(_packages(1), None, None, profile, slots=slots)

    for row in result["container_slots"]:
        assert row["internal_height_mm"] == 2200, row["label"]


def test_an_impossible_corner_height_is_refused_at_the_slot():
    with pytest.raises(ValueError, match="cannot exceed internal_height_mm"):
        resolve_slots([{"code": "20GP", "overrides": {
            "internal_height_mm": 2000, "corner_height_mm": 2100}}], None)


def test_a_slot_with_an_unknown_box_type_is_reported_not_guessed():
    with pytest.raises(KeyError):
        resolve_slots([{"code": "99XX"}], None)


def test_an_unknown_box_type_in_a_plan_returns_a_conflict():
    result = plan_multi_container(_packages(2), None, None, dict(PROFILE),
                                  slots=[{"code": "99XX"}])

    assert result["ok"] is False
    assert result["conflicts"][0]["code"] == "MISSING_CONTAINER_PROFILE"


# ------------------------------------------------- the dimensions reach output
@pytest.mark.skipif(not SAMPLE.is_file(), reason="DEMO2026001 sample not present")
def test_utilisation_and_surplus_use_the_slot_geometry():
    from app.services.loading.excel_engine import CargoItem, inspect_workbook, to_packages

    preview = inspect_workbook(SAMPLE.read_bytes(), SAMPLE.name, None, None, None)
    packages = to_packages([CargoItem(**item) for item in preview["items"]],
                           expand_quantity=True)
    slots = [
        {"code": "20GP"},
        {"code": "20GP", "overrides": USABLE_20GP},
    ]
    result = plan_multi_container(packages, None, None, dict(PROFILE), slots=slots)
    plans = {c["container_label"]: c for c in result["containers"]}

    for label, plan in plans.items():
        free = plan["surplus"]["free"]
        box = plan["container"]
        # The free box is measured against that container's own ceiling, not a
        # sibling's and not the preset's.
        assert free["height_mm"] <= box["internal_height_mm"], label
        assert free["length_mm"] <= box["internal_length_mm"], label
        assert free["width_mm"] <= box["internal_width_mm"], label
        capacity = (box["internal_length_mm"] * box["internal_width_mm"]
                    * box["internal_height_mm"]) / 1e9
        free_volume = (free["length_mm"] * free["width_mm"] * free["height_mm"]) / 1e9
        assert free_volume <= capacity + 1e-6, label


@pytest.mark.skipif(not SAMPLE.is_file(), reason="DEMO2026001 sample not present")
def test_the_drawings_are_made_at_the_slot_length_not_the_preset():
    """The plan's own container block is what the renderers read."""
    from app.api.loading import _container_from_plan
    from app.services.loading.diagrams import render_view
    from app.services.loading.excel_engine import CargoItem, inspect_workbook, to_packages
    from app.services.loading.solver import Placement

    preview = inspect_workbook(SAMPLE.read_bytes(), SAMPLE.name, None, None, None)
    packages = to_packages([CargoItem(**item) for item in preview["items"]],
                           expand_quantity=True)
    slots = [{"code": "20GP", "overrides": USABLE_20GP}]
    result = plan_multi_container(packages[:4], None, None, dict(PROFILE), slots=slots)
    plan = result["containers"][0]

    # Exactly the path the diagram endpoints take.
    container = _container_from_plan(plan)
    assert container.internal_length_mm == 5800

    svg = render_view("side", [Placement(**p) for p in plan["solve"]["placements"]],
                      container, status=plan.get("status"))

    assert "5800" in svg
    # And it did not sneak the preset's 5850 in behind the operator's back.
    assert "5850" not in svg
