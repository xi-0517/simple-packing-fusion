"""Gate 2A: read-only residual-space partition tests.

These tests protect the arithmetic contract, not a packing optimisation:
partitions must be disjoint, exhaustive over empty cells, deterministic, and
candidate envelopes must never be admitted into residual volume.
"""

from __future__ import annotations

import copy
import json

import pytest

from app.services.residual3d import (
    CandidateEnvelope,
    ResidualBudget,
    analyze_residual_space,
    deduplicate_candidate_envelopes,
)


CONTAINER = {
    "code": "TEST-20GP",
    "internal_length_mm": 1200.0,
    "internal_width_mm": 900.0,
    "internal_height_mm": 800.0,
    "door_width_mm": 880.0,
    "door_height_mm": 750.0,
}


def placement(cargo_id, x, y, z, length, width, height, **extra):
    return {
        "cargo_id": cargo_id,
        "x": x,
        "y": y,
        "z": z,
        "length_mm": length,
        "width_mm": width,
        "height_mm": height,
        **extra,
    }


def assert_partition_contract(result):
    assert result["status"] == "OK", result["errors"]
    metrics = result["metrics"]
    assert metrics is not None
    assert metrics["volume_conservation"]["exact_integer_match"] is True

    volume_sum = sum(part["volume_m3"] for part in result["partitions"])
    assert volume_sum == pytest.approx(metrics["residual_volume_m3"], abs=1e-9)
    assert (metrics["occupied_cargo_volume_m3"] + metrics["residual_volume_m3"]
            == pytest.approx(metrics["container_volume_m3"], abs=1e-9))

    for i, first in enumerate(result["partitions"]):
        for second in result["partitions"][i + 1:]:
            assert not boxes_overlap(first, second), (first, second)
        assert first["length_mm"] > 0
        assert first["width_mm"] > 0
        assert first["height_mm"] > 0

    assert result["completeness"]["partition_covers_all_empty_cells"] is True
    assert result["completeness"]["partitions_are_disjoint"] is True
    assert result["completeness"]["recomputed_from_final_placements"] is True
    assert result["metrics"]["largest_continuous_empty_box_m3"] >= metrics[
        "largest_partition_volume_m3"]
    assert result["coordinate_system"]["uses_fixed_grid"] is False
    assert result["coordinate_system"]["grid_resolution_mm"] is None


def boxes_overlap(a, b):
    return (
        a["x_mm"] < b["x_mm"] + b["length_mm"]
        and b["x_mm"] < a["x_mm"] + a["length_mm"]
        and a["y_mm"] < b["y_mm"] + b["width_mm"]
        and b["y_mm"] < a["y_mm"] + a["width_mm"]
        and a["z_mm"] < b["z_mm"] + b["height_mm"]
        and b["z_mm"] < a["z_mm"] + a["height_mm"]
    )


def test_empty_container_returns_one_full_volume_partition():
    result = analyze_residual_space([], CONTAINER)

    assert_partition_contract(result)
    assert len(result["partitions"]) == 1
    partition = result["partitions"][0]
    assert (partition["x_mm"], partition["y_mm"], partition["z_mm"]) == (0.0, 0.0, 0.0)
    assert (partition["length_mm"], partition["width_mm"], partition["height_mm"]) == (
        1200.0, 900.0, 800.0)
    assert partition["volume_m3"] == pytest.approx(0.864, abs=1e-9)
    assert set(partition["boundary_faces"]) == {
        "FRONT_X0", "DOOR_X1", "LEFT_Y0", "RIGHT_Y1", "FLOOR_Z0", "ROOF_Z1"}


def test_single_package_residual_volume_and_adjacency():
    result = analyze_residual_space(
        [placement("A", 137.0, 211.0, 0.0, 313.0, 179.0, 233.0)], CONTAINER)

    assert_partition_contract(result)
    assert result["metrics"]["container_volume_m3"] == pytest.approx(0.864, abs=1e-9)
    assert result["metrics"]["occupied_cargo_volume_m3"] == pytest.approx(
        313 * 179 * 233 / 1e9, abs=1e-9)
    touching = [p for p in result["partitions"] if "A" in p["adjacent_cargo_ids"]]
    assert touching, "至少应有空腔与单件货物相邻"


def test_multiple_same_size_packages_are_disjoint_and_conserved():
    placements = [
        placement(f"C{i}", 100.0 + i * 200.0, 100.0, 0.0, 137.0, 111.0, 97.0)
        for i in range(4)
    ]
    result = analyze_residual_space(placements, CONTAINER)

    assert_partition_contract(result)
    assert len(result["input_summary"]["input_fingerprint"]) == 64
    assert result["input_summary"]["placement_count"] == 4


def test_high_low_staggered_packages_use_real_placement_faces():
    placements = [
        placement("LOW-A", 101.0, 103.0, 0.0, 257.0, 191.0, 149.0),
        placement("LOW-B", 503.0, 307.0, 0.0, 173.0, 229.0, 211.0),
        placement("HIGH", 101.0, 103.0, 149.0, 131.0, 97.0, 83.0),
    ]
    result = analyze_residual_space(placements, CONTAINER)

    assert_partition_contract(result)
    xs = {p["x_mm"] for p in result["partitions"]}
    zs = {p["z_mm"] for p in result["partitions"]}
    assert 101.0 in xs and 358.0 in xs and 503.0 in xs
    assert 149.0 in zs and 232.0 in zs and 211.0 in zs


def test_l_shaped_remaining_region_is_partitioned_without_fixed_grid():
    container = {
        "code": "L", "internal_length_mm": 3.0, "internal_width_mm": 3.0,
        "internal_height_mm": 1.0, "door_width_mm": 3.0, "door_height_mm": 1.0,
    }
    # Occupy the top-right cell; the empty plan view is a 3x3 square minus one
    # 1x1 cell.  All boundaries are non-20mm multiples.
    result = analyze_residual_space(
        [placement("BLOCK", 2.0, 2.0, 0.0, 1.0, 1.0, 1.0)], container)

    assert_partition_contract(result)
    assert result["metrics"]["residual_volume_m3"] == pytest.approx(8 / 1e9, abs=1e-15)
    assert len(result["partitions"]) >= 2
    for part in result["partitions"]:
        assert not boxes_overlap(part, {
            "x_mm": 2.0, "y_mm": 2.0, "z_mm": 0.0,
            "length_mm": 1.0, "width_mm": 1.0, "height_mm": 1.0,
        })


def test_multiple_adjacent_cavities_and_envelope_does_not_enter_volume():
    container = {
        "code": "ADJ", "internal_length_mm": 5.0, "internal_width_mm": 5.0,
        "internal_height_mm": 1.0, "door_width_mm": 5.0, "door_height_mm": 1.0,
    }
    occupied_cells = [(0, 4), (2, 2), (4, 0)]
    placements = [
        placement(f"C{index}", x, y, 0.0, 1.0, 1.0, 1.0)
        for index, (x, y) in enumerate(occupied_cells)
    ]
    result = analyze_residual_space(placements, container)

    assert_partition_contract(result)
    assert len(result["partitions"]) == 6
    assert len(result["candidate_envelopes"]) == 2
    assert result["metrics"]["candidate_envelope_count"] == 2
    assert result["metrics"]["candidate_envelopes_included_in_residual_volume"] is False
    assert result["metrics"]["largest_candidate_envelope_m3"] > 0
    envelope_volume = sum(e["volume_m3"] for e in result["candidate_envelopes"])
    # The residual total stays equal to container minus occupied volume even
    # though candidate envelopes exist and may overlap each other.
    assert envelope_volume != result["metrics"]["residual_volume_m3"]
    assert result["metrics"]["residual_volume_m3"] == pytest.approx(
        result["metrics"]["container_volume_m3"]
        - result["metrics"]["occupied_cargo_volume_m3"], abs=1e-15)


def test_adjacent_partitions_can_form_cross_partition_envelope():
    container = {
        "code": "SPAN", "internal_length_mm": 4.0, "internal_width_mm": 4.0,
        "internal_height_mm": 1.0, "door_width_mm": 4.0, "door_height_mm": 1.0,
    }
    placements = [
        placement("A", 0.0, 2.0, 0.0, 1.0, 1.0, 1.0),
        placement("B", 2.0, 0.0, 0.0, 1.0, 1.0, 1.0),
    ]
    result = analyze_residual_space(placements, container)

    assert_partition_contract(result)
    assert result["candidate_envelopes"], "相邻空腔应产生跨 Partition 候选包络"
    envelope = result["candidate_envelopes"][0]
    assert len(envelope["source_partition_ids"]) >= 2
    assert envelope["generation_rule"].startswith("FACE_ADJACENT_")
    assert envelope["counts_toward_residual_volume"] is False
    assert envelope["overlap_policy"] == "PARTIAL_OVERLAP_ALLOWED"


def test_contained_candidate_envelopes_are_deduplicated_and_partial_overlap_allowed():
    first = CandidateEnvelope(
        envelope_id="CE001", container_id="T",
        source_partition_ids=("P001", "P002"),
        x_mm=0.0, y_mm=0.0, z_mm=0.0,
        length_mm=6.0, width_mm=4.0, height_mm=2.0, volume_m3=0.048,
        generation_rule="TEST",
    )
    contained = CandidateEnvelope(
        envelope_id="CE002", container_id="T",
        source_partition_ids=("P001",),
        x_mm=1.0, y_mm=1.0, z_mm=0.0,
        length_mm=2.0, width_mm=1.0, height_mm=1.0, volume_m3=0.002,
        generation_rule="TEST",
    )
    partial = CandidateEnvelope(
        envelope_id="CE003", container_id="T",
        source_partition_ids=("P003",),
        x_mm=5.0, y_mm=2.0, z_mm=0.0,
        length_mm=3.0, width_mm=3.0, height_mm=1.0, volume_m3=0.009,
        generation_rule="TEST",
    )

    kept = deduplicate_candidate_envelopes([contained, partial, first])

    assert [e.envelope_id for e in kept] == ["CE001", "CE003"]
    assert boxes_overlap(first.to_dict(), partial.to_dict())
    assert first.counts_toward_residual_volume is False
    assert partial.overlap_policy == "PARTIAL_OVERLAP_ALLOWED"


def test_partitions_touch_all_required_container_boundaries():
    result = analyze_residual_space([], CONTAINER)
    faces = {face for p in result["partitions"] for face in p["boundary_faces"]}
    assert {
        "FRONT_X0", "DOOR_X1", "LEFT_Y0", "RIGHT_Y1", "FLOOR_Z0", "ROOF_Z1"
    }.issubset(faces)


def test_usable_height_limit_limits_partition_volume_explicitly():
    result = analyze_residual_space(
        [], CONTAINER, height_limit_mm=750.0)

    assert_partition_contract(result)
    assert result["boundaries"]["height_limit_mm"] == 750.0
    assert result["metrics"]["container_volume_m3"] == pytest.approx(0.81, abs=1e-9)
    assert any(w["code"] == "USABLE_HEIGHT_LIMIT_APPLIED" for w in result["warnings"])
    assert result["boundaries"]["height_limit_source"] == "CALLER_HEIGHT_LIMIT"


def test_overlapping_placements_are_rejected():
    placements = [
        placement("A", 0.0, 0.0, 0.0, 100.0, 100.0, 100.0),
        placement("B", 50.0, 50.0, 50.0, 100.0, 100.0, 100.0),
    ]
    result = analyze_residual_space(placements, CONTAINER)

    assert result["status"] == "INVALID_INPUT"
    assert result["metrics"] is None
    assert result["partitions"] == []
    assert any(e["code"] == "PLACEMENT_OVERLAP" for e in result["errors"])


@pytest.mark.parametrize("bad", [
    placement("OUT-X", 1150.0, 0.0, 0.0, 100.0, 100.0, 100.0),
    placement("OUT-Y", 0.0, 850.0, 0.0, 100.0, 100.0, 100.0),
    placement("OUT-Z", 0.0, 0.0, 750.0, 100.0, 100.0, 100.0),
    placement("NEG", -1.0, 0.0, 0.0, 100.0, 100.0, 100.0),
])
def test_out_of_bounds_placements_are_rejected(bad):
    result = analyze_residual_space([bad], CONTAINER)

    assert result["status"] == "INVALID_INPUT"
    assert result["metrics"] is None
    assert result["errors"]


def test_budget_exceeded_returns_degraded_result_without_volume():
    budget = ResidualBudget(max_boundary_points_per_axis=2, max_compressed_cells=1)
    result = analyze_residual_space(
        [placement("A", 0.0, 0.0, 0.0, 100.0, 100.0, 100.0)],
        CONTAINER, budget=budget)

    assert result["status"] == "DEGRADED"
    assert result["metrics"] is None
    assert result["partitions"] == []
    assert any(e["code"] == "BUDGET_BOUNDARY_POINTS_EXCEEDED" for e in result["errors"])


def test_large_cell_budget_is_explicit_not_silent_truncation():
    budget = ResidualBudget(max_compressed_cells=0, max_merge_cells=0)
    result = analyze_residual_space([], CONTAINER, budget=budget)

    assert result["status"] == "DEGRADED"
    assert result["metrics"] is None
    assert any(e["code"] == "BUDGET_COMPRESSED_CELLS_EXCEEDED" for e in result["errors"])
    assert result["budget"]["observed"]["compressed_cells"] == 1


def test_partition_overlap_budget_exhaustion_is_not_reported_as_overlap():
    placements = [
        placement(f"C{i}", 50.0 + i * 90.0, 50.0 + (i % 3) * 120.0, 0.0,
                  37.0, 41.0, 53.0)
        for i in range(8)
    ]
    result = analyze_residual_space(
        placements, CONTAINER, budget=ResidualBudget(max_overlap_checks=1))

    assert result["status"] == "DEGRADED"
    assert result["metrics"] is None
    assert result["partitions"] == []
    codes = [error["code"] for error in result["errors"]]
    assert "BUDGET_PARTITION_OVERLAP_CHECKS_EXCEEDED" in codes
    assert "PARTITION_OVERLAP" not in codes
    error = next(e for e in result["errors"]
                 if e["code"] == "BUDGET_PARTITION_OVERLAP_CHECKS_EXCEEDED")
    assert error["stage"] == "PARTITION_DISJOINTNESS"
    assert result["budget"]["observed"]["partition_overlap_checks"] == 2


def test_placement_overlap_budget_exhaustion_is_degraded_not_geometry_error():
    placements = [placement(f"C{i}", i * 40.0, 0.0, 0.0, 20.0, 20.0, 20.0)
                  for i in range(5)]
    result = analyze_residual_space(
        placements, CONTAINER, budget=ResidualBudget(max_overlap_checks=1,
                                                    max_placements=4))

    assert result["status"] == "DEGRADED"
    assert result["metrics"] is None
    codes = [error["code"] for error in result["errors"]]
    assert "BUDGET_PLACEMENTS_EXCEEDED" in codes
    assert "BUDGET_OVERLAP_CHECKS_EXCEEDED" not in codes
    assert "PLACEMENT_OVERLAP" not in codes


def test_adjacency_budget_is_global_across_partitions():
    placements = [placement(f"C{i}", 100.0 + i * 110.0, 100.0, 0.0, 80.0, 80.0, 80.0)
                  for i in range(4)]
    full = analyze_residual_space(placements, CONTAINER)
    limited = analyze_residual_space(
        placements, CONTAINER, budget=ResidualBudget(max_adjacency_pairs=2))

    assert_partition_contract(limited)
    assert sum(len(p["adjacent_cargo_ids"]) for p in full["partitions"]) > 0
    assert limited["completeness"]["adjacency_complete"] is False
    warning = next(w for w in limited["warnings"]
                   if w["code"] == "BUDGET_ADJACENCY_TRUNCATED")
    assert warning["limit"] == 2
    assert warning["checks"] == 10
    assert limited["budget"]["observed"]["adjacency_checks"] == 10
    assert all(part["volume_m3"] == pytest.approx(part["volume_m3"], abs=1e-9)
               for part in limited["partitions"])


def test_candidate_pairs_have_independent_budget():
    container = {
        "code": "ADJ", "internal_length_mm": 5.0, "internal_width_mm": 5.0,
        "internal_height_mm": 1.0, "door_width_mm": 5.0, "door_height_mm": 1.0,
    }
    occupied_cells = [(0, 4), (2, 2), (4, 0)]
    placements = [
        placement(f"C{index}", x, y, 0.0, 1.0, 1.0, 1.0)
        for index, (x, y) in enumerate(occupied_cells)
    ]
    result = analyze_residual_space(
        placements, container, budget=ResidualBudget(max_candidate_pairs=1))

    assert_partition_contract(result)
    assert result["completeness"]["candidate_envelopes_complete"] is False
    assert any(w["code"] == "BUDGET_CANDIDATE_ENVELOPES_TRUNCATED"
               for w in result["warnings"])
    assert result["budget"]["limits"]["max_candidate_pairs"] == 1
    assert result["budget"]["limits"]["max_adjacency_pairs"] == 250_000


def test_zero_candidate_envelope_budget_has_no_off_by_one():
    result = analyze_residual_space(
        [], CONTAINER, budget=ResidualBudget(max_candidate_envelopes=0))

    assert_partition_contract(result)
    assert result["candidate_envelopes"] == []
    assert result["metrics"]["candidate_envelope_count"] == 0
    assert result["completeness"]["candidate_envelopes_complete"] is False
    assert any(w["code"] == "BUDGET_CANDIDATE_ENVELOPES_TRUNCATED"
               for w in result["warnings"])


def test_largest_continuous_basis_is_not_exhaustive_when_candidates_truncated():
    result = analyze_residual_space(
        [], CONTAINER, budget=ResidualBudget(max_candidate_envelopes=0))

    assert result["status"] == "OK"
    assert result["metrics"]["largest_continuous_basis"] == (
        "PARTITION_OR_GENERATED_ENVELOPE_PARTIAL")


def test_same_input_three_times_is_byte_identical():
    placements = [
        placement("A", 37.0, 41.0, 0.0, 113.0, 79.0, 131.0),
        placement("B", 211.0, 17.0, 0.0, 97.0, 151.0, 89.0),
        placement("C", 37.0, 41.0, 131.0, 61.0, 43.0, 53.0),
    ]
    outputs = [
        json.dumps(analyze_residual_space(copy.deepcopy(placements), CONTAINER),
                   sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        for _ in range(3)
    ]
    assert outputs[0] == outputs[1] == outputs[2]


def test_analysis_does_not_mutate_input_placements():
    placements = [placement("A", 10.0, 20.0, 0.0, 30.0, 40.0, 50.0)]
    before = copy.deepcopy(placements)

    result = analyze_residual_space(placements, CONTAINER)

    assert placements == before
    assert all("partition" not in key for key in placements[0])
    assert all("container_index" not in p for p in result["partitions"])
