"""P5 regression: typed cargo -> conservative envelope -> existing solver (Shadow)."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.cargo_library.solver_adapter import (
    prepare_typed_packages, solve_typed_shadow, unplaced_reasons,
)


def _typed_box():
    return {
        "package": {"package_id": "B1", "length_mm": 800, "width_mm": 600,
                    "height_mm": 500, "quantity": 1, "declared_top_load_kg": None},
        "type_id": "box",
        "values": {"length_mm": 800, "width_mm": 600, "height_mm": 500,
                   "gross_weight_kg": 20, "quantity": 1},
    }


def _typed_drum():
    return {
        "package": {"package_id": "D1", "length_mm": 0, "width_mm": 0, "height_mm": 0},
        "type_id": "drum",
        "values": {"diameter_mm": 200, "height_mm": 900,
                   "gross_weight_kg": 40, "quantity": 1},
    }


def test_prepare_applies_conservative_envelope():
    rows = prepare_typed_packages([_typed_drum()], apply=True)
    d = rows[0]
    assert (d["length_mm"], d["width_mm"], d["height_mm"]) == (200.0, 200.0, 900.0)
    assert d["geometry_capability"] == "CONSERVATIVE_APPROX"
    assert d["envelope_applied"] is True


def test_prepare_without_apply_keeps_original_dims():
    rows = prepare_typed_packages([_typed_drum()], apply=False)
    d = rows[0]
    assert (d["length_mm"], d["width_mm"], d["height_mm"]) == (0, 0, 0)
    assert "envelope_applied" not in d


def test_legacy_package_stays_exact_box():
    rows = prepare_typed_packages([{"package": {"package_id": "L1"}}], apply=True)
    assert rows[0]["cargo_type_id"] == "box"
    assert rows[0]["geometry_capability"] == "EXACT"


def test_shadow_solve_runs_existing_solver_without_touching_base():
    result = solve_typed_shadow(
        [_typed_box()], container_codes=["20GP"],
        profile_id="generic",
        options={"multistart_starts": 1, "alns_iterations": 0, "alns_seconds": 0},
    )
    assert result["shadow"] is True and result["base_unchanged"] is True
    assert result["capability_report"]["EXACT"] >= 1
    # A single EXACT 20GP-sized box must actually be placed by the existing
    # solver; "placed in dict" passed even when nothing was placed.
    inner = result["result"].get("result") or {}
    assert inner.get("placed") == 1, inner
    assert inner.get("total") == 1, inner
    assert "不写正式 Plan" in result["note"]


def test_unplaced_reasons_classified_not_all_no_space():
    shadow = {
        "result": {"per_bin": [{"unplaced": ["D1"]}], "space": None},
        "packages": [{"package_id": "D1", "geometry_capability": "EXACT", "issues": [
            {"code": "MISSING_WEIGHT"}]}],
    }
    reasons = unplaced_reasons(shadow)
    assert reasons and reasons[0]["code"] == "DATA_INSUFFICIENT"
    assert "空间不足" not in reasons[0]["reason"]
