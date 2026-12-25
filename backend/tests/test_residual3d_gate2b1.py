"""Gate 2B-1: bounded cross-partition maximal empty-box search tests.

The contract under test is about *empty space candidates only*: they may span
many partitions, must never hide an occupied cell, must never change residual
volume, and must report budget exhaustion instead of pretending to be
exhaustive.
"""

from __future__ import annotations

import copy
import json

import pytest

from app.services.residual3d import (
    EnvelopeSearchBudget,
    ResidualBudget,
    analyze_residual_space,
)


BOX = {
    "code": "B2B1",
    "internal_length_mm": 1200.0,
    "internal_width_mm": 900.0,
    "internal_height_mm": 800.0,
    "door_width_mm": 880.0,
    "door_height_mm": 750.0,
}


def placement(cargo_id, x, y, z=0.0, length=100.0, width=100.0, height=100.0):
    return {
        "cargo_id": cargo_id,
        "x": x, "y": y, "z": z,
        "length_mm": length, "width_mm": width, "height_mm": height,
    }


def analyse(placements, container=BOX, **kwargs):
    return analyze_residual_space(
        placements, container,
        envelope_search_mode="maximal_boxes", **kwargs
    )


def boxes_overlap(a, b):
    return (
        a["x_mm"] < b["x_mm"] + b["length_mm"]
        and b["x_mm"] < a["x_mm"] + a["length_mm"]
        and a["y_mm"] < b["y_mm"] + b["width_mm"]
        and b["y_mm"] < a["y_mm"] + a["width_mm"]
        and a["z_mm"] < b["z_mm"] + b["height_mm"]
        and b["z_mm"] < a["z_mm"] + a["height_mm"]
    )


def placement_as_box(pl):
    return {
        "x_mm": pl["x"], "y_mm": pl["y"], "z_mm": pl["z"],
        "length_mm": pl["length_mm"], "width_mm": pl["width_mm"],
        "height_mm": pl["height_mm"],
    }


def assert_candidate_contract(result, placements):
    assert result["status"] == "OK", result["errors"]
    assert result["metrics"] is not None

    envelopes = result["candidate_envelopes"]
    assert envelopes
    for envelope in envelopes:
        length = envelope["length_mm"]
        width = envelope["width_mm"]
        height = envelope["height_mm"]
        assert length > 0 and width > 0 and height > 0
        assert envelope["x_mm"] >= 0 and envelope["y_mm"] >= 0 and envelope["z_mm"] >= 0
        assert envelope["x_mm"] + length <= result["boundaries"]["internal_length_mm"]
        assert envelope["y_mm"] + width <= result["boundaries"]["internal_width_mm"]
        assert envelope["z_mm"] + height <= result["boundaries"]["height_limit_mm"]
        assert envelope["counts_toward_residual_volume"] is False
        assert envelope["generation_rule"] == "MAXIMAL_BOX_LAYERED_HISTOGRAM"
        bounds = envelope["source_cell_bounds"]
        assert bounds is not None and len(bounds) == 6
        i0, i1, j0, j1, k0, k1 = bounds
        assert i1 > i0 and j1 > j0 and k1 > k0
        assert envelope["source_cell_count"] == (i1 - i0) * (j1 - j0) * (k1 - k0)
        for pl in placements:
            assert not boxes_overlap(envelope, placement_as_box(pl)), (
                "候选包围盒穿透了已占用单元", envelope, pl)

    volumes = [e["volume_m3"] for e in envelopes]
    assert result["metrics"]["largest_candidate_envelope_m3"] == pytest.approx(max(volumes))
    assert result["metrics"]["candidate_envelopes_included_in_residual_volume"] is False
    assert "candidate_search" in result
    assert result["completeness"]["partition_covers_all_empty_cells"] is True
    assert result["metrics"]["volume_conservation"]["exact_integer_match"] is True


def assert_no_full_containment(envelopes):
    for index, first in enumerate(envelopes):
        for second in envelopes[index + 1:]:
            first_contains = (
                first["x_mm"] <= second["x_mm"]
                and first["y_mm"] <= second["y_mm"]
                and first["z_mm"] <= second["z_mm"]
                and first["x_mm"] + first["length_mm"] >= second["x_mm"] + second["length_mm"]
                and first["y_mm"] + first["width_mm"] >= second["y_mm"] + second["width_mm"]
                and first["z_mm"] + first["height_mm"] >= second["z_mm"] + second["height_mm"]
            )
            second_contains = (
                second["x_mm"] <= first["x_mm"]
                and second["y_mm"] <= first["y_mm"]
                and second["z_mm"] <= first["z_mm"]
                and second["x_mm"] + second["length_mm"] >= first["x_mm"] + first["length_mm"]
                and second["y_mm"] + second["width_mm"] >= first["y_mm"] + first["width_mm"]
                and second["z_mm"] + second["height_mm"] >= first["z_mm"] + first["height_mm"]
            )
            assert not (first_contains or second_contains), (first, second)


def test_two_adjacent_partitions_combined():
    container = {
        "code": "TWO", "internal_length_mm": 5.0, "internal_width_mm": 5.0,
        "internal_height_mm": 1.0, "door_width_mm": 5.0, "door_height_mm": 1.0,
    }
    placements = [placement("A", 0.0, 4.0, 0.0, 1.0, 1.0, 1.0),
                  placement("B", 2.0, 2.0, 0.0, 1.0, 1.0, 1.0)]
    result = analyse(placements, container)

    assert_candidate_contract(result, placements)
    assert_no_full_containment(result["candidate_envelopes"])
    spanning = [e for e in result["candidate_envelopes"]
                if len(e["source_partition_ids"]) >= 2]
    assert spanning, "应找到跨至少两个 Partition 的候选"
    assert max(e["volume_m3"] for e in spanning) >= max(
        p["volume_m3"] for p in result["partitions"])
    assert any(e["source_cell_count"] > 1 for e in spanning)


def test_three_or_more_partitions_combined():
    container = {
        "code": "MANY", "internal_length_mm": 7.0, "internal_width_mm": 7.0,
        "internal_height_mm": 1.0, "door_width_mm": 7.0, "door_height_mm": 1.0,
    }
    placements = [placement("A", 1.0, 1.0, 0.0, 1.0, 1.0, 1.0),
                  placement("B", 3.0, 3.0, 0.0, 1.0, 1.0, 1.0),
                  placement("C", 5.0, 5.0, 0.0, 1.0, 1.0, 1.0)]
    result = analyse(placements, container)

    assert_candidate_contract(result, placements)
    spanning = [e for e in result["candidate_envelopes"]
                if len(e["source_partition_ids"]) >= 3]
    assert spanning, "应找到跨至少三个 Partition 的候选"
    assert max(len(e["source_partition_ids"]) for e in result["candidate_envelopes"]) >= 3


def test_l_shaped_empty_region():
    container = {
        "code": "L", "internal_length_mm": 3.0, "internal_width_mm": 3.0,
        "internal_height_mm": 1.0, "door_width_mm": 3.0, "door_height_mm": 1.0,
    }
    placements = [placement("BLOCK", 2.0, 2.0, 0.0, 1.0, 1.0, 1.0)]
    result = analyse(placements, container)

    assert_candidate_contract(result, placements)
    largest = result["candidate_envelopes"][0]
    assert largest["volume_m3"] >= 4 / 1e9
    assert not boxes_overlap(largest, placement_as_box(placements[0]))


def test_staircase_empty_region():
    container = {
        "code": "STAIR", "internal_length_mm": 5.0, "internal_width_mm": 5.0,
        "internal_height_mm": 1.0, "door_width_mm": 5.0, "door_height_mm": 1.0,
    }
    placements = [
        placement("S1", 1.0, 0.0, 0.0, 1.0, 1.0, 1.0),
        placement("S2", 2.0, 1.0, 0.0, 1.0, 1.0, 1.0),
        placement("S3", 3.0, 2.0, 0.0, 1.0, 1.0, 1.0),
        placement("S4", 4.0, 3.0, 0.0, 1.0, 1.0, 1.0),
    ]
    result = analyse(placements, container)

    assert_candidate_contract(result, placements)
    assert result["metrics"]["residual_volume_m3"] == pytest.approx(21 / 1e9)
    assert any(len(e["source_partition_ids"]) >= 3
               for e in result["candidate_envelopes"])


def test_different_height_combination():
    placements = [
        placement("LOW", 100.0, 100.0, 0.0, 200.0, 200.0, 100.0),
        placement("MID", 100.0, 100.0, 100.0, 200.0, 100.0, 150.0),
        placement("HIGH", 600.0, 400.0, 0.0, 150.0, 150.0, 400.0),
    ]
    result = analyse(placements)

    assert_candidate_contract(result, placements)
    heights = {e["height_mm"] for e in result["candidate_envelopes"]}
    assert len(heights) >= 2, "错落高度应产生不同高度的候选"
    assert any(e["z_mm"] > 0 for e in result["candidate_envelopes"])


def test_obstacle_inside_outer_bounding_box_must_be_rejected():
    """Counter-example: an outer box looks big enough but contains an obstacle."""

    container = {
        "code": "OBST", "internal_length_mm": 5.0, "internal_width_mm": 5.0,
        "internal_height_mm": 1.0, "door_width_mm": 5.0, "door_height_mm": 1.0,
    }
    placements = [placement("PILLAR", 2.0, 2.0, 0.0, 1.0, 1.0, 1.0)]
    result = analyse(placements, container)

    assert_candidate_contract(result, placements)
    for envelope in result["candidate_envelopes"]:
        covers_pillar = (
            envelope["x_mm"] < 3.0 and 2.0 < envelope["x_mm"] + envelope["length_mm"]
            and envelope["y_mm"] < 3.0 and 2.0 < envelope["y_mm"] + envelope["width_mm"]
        )
        assert not covers_pillar, envelope
    assert result["metrics"]["largest_candidate_envelope_m3"] < 25 / 1e9


def test_partial_overlaps_are_kept():
    container = {
        "code": "OVERLAP", "internal_length_mm": 4.0, "internal_width_mm": 4.0,
        "internal_height_mm": 1.0, "door_width_mm": 4.0, "door_height_mm": 1.0,
    }
    placements = [placement("A", 1.0, 1.0, 0.0, 1.0, 1.0, 1.0),
                  placement("B", 1.0, 3.0, 0.0, 1.0, 1.0, 1.0)]
    result = analyse(placements, container)

    assert_candidate_contract(result, placements)
    envelopes = result["candidate_envelopes"]
    partial_pairs = 0
    for index, first in enumerate(envelopes):
        for second in envelopes[index + 1:]:
            if boxes_overlap(first, second):
                partial_pairs += 1
    assert partial_pairs > 0, "部分交叠候选应保留"
    assert_no_full_containment(envelopes)


def test_full_containment_is_deduplicated():
    result = analyse([])
    assert_candidate_contract(result, [])
    assert len(result["candidate_envelopes"]) == 1
    assert_no_full_containment(result["candidate_envelopes"])

    container = {
        "code": "DEDUP", "internal_length_mm": 5.0, "internal_width_mm": 5.0,
        "internal_height_mm": 1.0, "door_width_mm": 5.0, "door_height_mm": 1.0,
    }
    result = analyse([placement("A", 2.0, 2.0, 0.0, 1.0, 1.0, 1.0)], container)
    assert_no_full_containment(result["candidate_envelopes"])


def test_empty_container_and_single_package():
    empty = analyse([])
    assert_candidate_contract(empty, [])
    assert empty["candidate_envelopes"][0]["volume_m3"] == pytest.approx(
        empty["metrics"]["container_volume_m3"])

    single = analyse([placement("A", 137.0, 211.0, 0.0, 313.0, 179.0, 233.0)])
    assert_candidate_contract(single, [placement(
        "A", 137.0, 211.0, 0.0, 313.0, 179.0, 233.0)])


def test_high_density_small_packages():
    container = {
        "code": "DENSE", "internal_length_mm": 10.0, "internal_width_mm": 10.0,
        "internal_height_mm": 2.0, "door_width_mm": 10.0, "door_height_mm": 2.0,
    }
    placements = [
        placement(f"C{i}-{j}", float(i * 2), float(j * 2), 0.0, 1.0, 1.0, 1.0)
        for i in range(5) for j in range(5)
    ]
    result = analyse(placements, container)

    assert_candidate_contract(result, placements)
    assert result["metrics"]["residual_volume_m3"] == pytest.approx(175 / 1e9)
    assert result["candidate_search"]["completeness"]["search_complete"] is True
    assert_no_full_containment(result["candidate_envelopes"])


def test_candidate_envelope_budget_truncation_keeps_confirmed_candidates():
    placements = [placement("A", 100.0, 100.0, 0.0, 200.0, 200.0, 100.0),
                  placement("B", 600.0, 400.0, 0.0, 150.0, 150.0, 400.0)]
    baseline = analyse(placements)
    limited = analyse(
        placements,
        envelope_search_budget=EnvelopeSearchBudget(max_candidate_envelopes=1),
    )

    assert limited["status"] == "OK"
    assert 0 < len(limited["candidate_envelopes"]) <= 1
    search = limited["candidate_search"]
    assert search["completeness"]["status"] == "TRUNCATED"
    assert search["completeness"]["candidates_truncated"] is True
    assert search["completeness"]["search_complete"] is False
    assert search["completeness"]["exhaustive_all_empty_boxes"] is False
    assert limited["completeness"]["candidate_envelopes_complete"] is False
    assert "BUDGET_CANDIDATE_ENVELOPES_EXCEEDED" in search["stats"]["budget_hit_codes"]
    assert limited["metrics"]["residual_volume_m3"] == baseline["metrics"]["residual_volume_m3"]
    assert limited["metrics"]["volume_utilization"] == baseline["metrics"]["volume_utilization"]
    for envelope in limited["candidate_envelopes"]:
        for pl in placements:
            assert not boxes_overlap(envelope, placement_as_box(pl))


def test_search_node_budget_exhaustion_is_budget_exhausted_not_truncated():
    placements = [placement("A", 100.0, 100.0, 0.0, 200.0, 200.0, 100.0)]
    result = analyse(
        placements,
        envelope_search_budget=EnvelopeSearchBudget(max_search_nodes=3),
    )

    assert result["status"] == "OK"
    search = result["candidate_search"]
    assert search["completeness"]["status"] == "BUDGET_EXHAUSTED"
    assert search["completeness"]["budget_exhausted"] is True
    assert search["completeness"]["search_complete"] is False
    assert "BUDGET_SEARCH_NODES_EXCEEDED" in search["stats"]["budget_hit_codes"]
    assert result["metrics"]["residual_volume_m3"] > 0


def test_search_budget_is_independent_from_partition_volume_budget():
    placements = [placement("A", 100.0, 100.0, 0.0, 200.0, 200.0, 100.0)]
    baseline = analyse(placements)
    limited = analyse(
        placements,
        budget=ResidualBudget(max_compressed_cells=2_000_000),
        envelope_search_budget=EnvelopeSearchBudget(max_search_nodes=1),
    )

    assert limited["status"] == "OK"
    volume_keys = (
        "container_volume_m3", "occupied_cargo_volume_m3", "residual_volume_m3",
        "volume_utilization", "floor_utilization", "partition_count",
        "largest_partition_volume_m3", "volume_conservation",
    )
    assert {key: limited["metrics"][key] for key in volume_keys} == {
        key: baseline["metrics"][key] for key in volume_keys}
    assert limited["partitions"] == baseline["partitions"]
    assert limited["candidate_search"]["completeness"]["status"] == "BUDGET_EXHAUSTED"
    assert "max_search_nodes" not in limited["budget"]["limits"]
    assert "max_search_nodes" in limited["candidate_search"]["budget"]["limits"]


def test_same_input_three_times_is_byte_identical():
    placements = [
        placement("A", 37.0, 41.0, 0.0, 113.0, 79.0, 131.0),
        placement("B", 211.0, 17.0, 0.0, 97.0, 151.0, 89.0),
        placement("C", 37.0, 41.0, 131.0, 61.0, 43.0, 53.0),
    ]
    outputs = [
        json.dumps(analyse(copy.deepcopy(placements)),
                   sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        for _ in range(3)
    ]
    assert outputs[0] == outputs[1] == outputs[2]


def test_default_mode_remains_gate2a_output_shape():
    placements = [placement("A", 100.0, 100.0, 0.0, 200.0, 200.0, 100.0)]
    old = analyze_residual_space(placements, BOX)
    new = analyze_residual_space(placements, BOX, envelope_search_mode="adjacent_pairs")

    assert old == new
    assert "candidate_search" not in old


def test_invalid_search_mode_is_rejected():
    result = analyze_residual_space(
        [], BOX, envelope_search_mode="exhaustive_magic")

    assert result["status"] == "INVALID_INPUT"
    assert result["metrics"] is None
    assert any(e["code"] == "INVALID_ENVELOPE_SEARCH_MODE" for e in result["errors"])
