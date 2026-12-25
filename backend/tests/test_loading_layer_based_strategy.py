"""Gate 2C-A: professional LayerBasedStrategy adapter + base comparison.

The adapter must reuse the EXISTING professional layered solver and validator,
never import simple packing, never add the 25 kg rule, never change defaults,
and report honest no-improvement / validation-rejected verdicts.
"""

from __future__ import annotations

import copy
import json

import pytest

from app.services.loading.container_specs import get_profile
from app.services.loading.layer_based_strategy import (
    LayerStrategyConfig,
    compare_with_base,
    run_layer_based_strategy,
)
from app.services.loading.manifest import CargoPackage

FIXTURE = __import__("pathlib").Path(__file__).parent / "fixtures" / "sample_box_sizes_20261105.xlsx"


def pkg(cid, length, width, height, mass, *, top_load=None, layers=None):
    return CargoPackage(
        cargo_id=cid, description=cid, package_type="Box", quantity=1,
        package_count=1, length_mm=length, width_mm=width, height_mm=height,
        gross_weight_kg=mass, net_weight_kg=None, can_rotate_90=True,
        stackable=True, stackable_known=True,
        max_top_load_kg=top_load, max_stack_layers=layers,
    )


# --- delegation / no-reimplementation --------------------------------------
def test_delegates_to_existing_professional_solver():
    packages = [pkg(f"P{i}", 1200, 800, 700, 300) for i in range(12)]
    result = run_layer_based_strategy(packages, get_profile("20GP"))
    assert result["delegates_to"] == "loading.n_layer.solve_layers"
    assert result["strategy"] == "LayerBasedStrategy"
    assert result["eligible_for_default"] is False


def test_module_never_imports_simple_packing_or_25kg_rule():
    import ast
    import app.services.loading.layer_based_strategy as mod
    tree = ast.parse(open(mod.__file__, encoding="utf-8").read())
    imported = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            imported.append(node.module)
        elif isinstance(node, ast.Import):
            imported.extend(a.name for a in node.names)
    assert not any("simple_packing" in name for name in imported)
    assert not any("UPPER_LOAD_TOLERANCE" in name for name in imported)
    # No 25 kg tolerance constant is defined anywhere in the module body.
    assigned = [n.targets[0].id for n in tree.body
                if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name)]
    assert "UPPER_LOAD_TOLERANCE_KG" not in assigned


def test_inputs_are_not_mutated():
    packages = [pkg(f"P{i}", 1000, 800, 600, 200) for i in range(8)]
    snapshot = copy.deepcopy(packages)
    run_layer_based_strategy(packages, get_profile("20GP"))
    assert packages == snapshot


# --- professional rules only -----------------------------------------------
def test_uses_professional_validator_with_customer_constraints():
    packages = [pkg(f"P{i}", 1100, 800, 600, 250, layers=2) for i in range(10)]
    result = run_layer_based_strategy(
        packages, get_profile("20GP"),
        LayerStrategyConfig(target_layers=2, hard_height_limit_mm=2250))
    assert result["validation"]
    assert result["metrics"]["validation_status"] in (
        "FEASIBLE", "CONDITIONAL", "INFEASIBLE", "NOT_ENOUGH_DATA")
    assert "hard_violations" in result["metrics"]
    assert "fill_outcome_findings" in result["metrics"]


def test_layer_evidence_is_from_final_coordinates():
    packages = [pkg(f"P{i}", 1150, 780, 620, 260) for i in range(10)]
    result = run_layer_based_strategy(packages, get_profile("20GP"))
    assert result["density"]["method"] == "HEURISTIC"
    assert "floor_coverage_ratio" in result["density"]
    assert "method_note" in result["density"]
    assert result["same_size"]


# --- comparison contract ----------------------------------------------------
def test_compare_returns_raw_dimensions_without_blended_score():
    packages = [pkg(f"P{i}", 1200, 800, 700, 300) for i in range(12)]
    cmp = compare_with_base(packages, get_profile("20GP"))
    assert cmp["status"] == "COMPARED"
    assert set(cmp["delta"]) >= {
        "placed_count", "placed_volume_m3", "floor_utilization",
        "volume_utilization", "unplaced_count"}
    assert not any("score" in k for k in cmp)
    assert cmp["verdict"] in (
        "LAYER_IMPROVES", "NO_IMPROVEMENT", "LAYER_WORSE", "REJECTED_VALIDATION")


def test_unplaced_is_not_counted_as_safety_violation():
    packages = [pkg(f"P{i}", 1500, 1200, 900, 800) for i in range(30)]
    cmp = compare_with_base(packages, get_profile("20GP"))
    reasons = cmp["layered"]["hard_violations"]
    assert all(r.get("code") not in ("UNPLACED", "MISSING_PLACEMENT") for r in reasons)


def test_no_improvement_is_reported_honestly():
    # One tiny package: both solvers place it, no possible improvement.
    packages = [pkg("ONE", 500, 400, 300, 50)]
    cmp = compare_with_base(packages, get_profile("20GP"))
    # One tiny package: nothing to improve, so the honest verdict is
    # NO_IMPROVEMENT. "NO_IMPROVEMENT or LAYER_IMPROVES" asserted nothing —
    # either branch passed and the delta assertion was skipped half the time.
    assert cmp["verdict"] == "NO_IMPROVEMENT"
    assert cmp["delta"]["placed_count"] == 0


def test_comparison_deterministic_without_timing():
    packages = [pkg(f"P{i}", 1180, 760, 640, 240) for i in range(11)]
    dumps = []
    for _ in range(3):
        cmp = compare_with_base(packages, get_profile("20GP"))
        dumps.append(json.dumps(cmp, sort_keys=True, ensure_ascii=False))
    assert dumps[0] == dumps[1] == dumps[2]


def test_real_fixture_layered_validates_without_regression():
    if not FIXTURE.exists():
        pytest.xfail("NOT_COVERED(REQ_FIXTURE): fixture workbook not present")
    from app.services.loading import cargo_adapter
    shipment = cargo_adapter.parse_document(FIXTURE.read_bytes(), FIXTURE.name)
    packages = cargo_adapter.adapt_packages(shipment)
    cmp = compare_with_base(packages, get_profile("40HQ"), LayerStrategyConfig(target_layers=4))
    # "validates without regression" must not accept LAYER_WORSE or
    # REJECTED_VALIDATION — those are exactly the two outcomes the test name
    # promises cannot happen. Observed on the tracked fixture: LAYER_IMPROVES.
    assert cmp["verdict"] in ("LAYER_IMPROVES", "NO_IMPROVEMENT"), cmp["verdict"]
    assert cmp["delta"]["placed_count"] >= 0
    assert not cmp["layered"]["hard_violations"]
