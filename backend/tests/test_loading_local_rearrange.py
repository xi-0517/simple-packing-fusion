"""Gate 2E: bounded, rollback-safe local rearrangement tests."""

from __future__ import annotations

import ast
import copy
import json
from pathlib import Path

import pytest

from app.services.loading.candidate_engine import generate_candidates
from app.services.loading.container_specs import get_profile
from app.services.loading.layer_based_strategy import LayerStrategyConfig, _constraints
from app.services.loading.local_rearrange import (
    RearrangeBudget,
    _children_map,
    _subtree_closure,
    rearrange_locally,
)
from app.services.loading.manifest import CargoPackage
from app.services.loading.solver import Placement

FIXTURE = Path(__file__).parent / "fixtures" / "sample_box_sizes_20261105.xlsx"


def pkg(cid, l, w, h, mass, *, top_load=None, layers=None):
    return CargoPackage(
        cargo_id=cid, description=cid, package_type="Box", quantity=1,
        package_count=1, length_mm=l, width_mm=w, height_mm=h,
        gross_weight_kg=mass, net_weight_kg=None, can_rotate_90=True,
        stackable=True, stackable_known=True,
        max_top_load_kg=top_load, max_stack_layers=layers)


def pl(cid, x, y, z, support=()):
    return Placement(
        cargo_id=cid, x=x, y=y, z=z, length_mm=500, width_mm=400, height_mm=400,
        rotated=False, tier=0, mass_basis="test", gross_weight_kg=10,
        planning_mass_kg=10, support_below=list(support))


# --- subtree atomicity ------------------------------------------------------
def test_subtree_closure_includes_all_descendants():
    placements = [
        pl("ROOT", 0, 0, 0),
        pl("CHILD", 0, 0, 400, support=("ROOT",)),
        pl("GRAND", 0, 0, 800, support=("CHILD",)),
        pl("OTHER", 1000, 0, 0),
    ]
    children = _children_map(placements)
    assert _subtree_closure("ROOT", children) == {"ROOT", "CHILD", "GRAND"}
    assert _subtree_closure("OTHER", children) == {"OTHER"}


def test_no_bottom_alone_move_flag_and_atomicity_declaration():
    packages = [pkg("A", 500, 400, 400, 10)]
    result = rearrange_locally(
        [pl("A", 0, 0, 0)], packages, [], get_profile("20GP"),
        _constraints(LayerStrategyConfig(), get_profile("20GP")),
        RearrangeBudget(max_nodes=4, max_moves=2, max_candidates=8))
    assert result["no_bottom_alone_move"] is True
    assert result["subtree_atomicity"] == "FULL_DESCENDANT_CLOSURE_MOVED_TOGETHER"


# --- rollback / input safety ------------------------------------------------
def test_inputs_not_mutated():
    placements = [pl("A", 0, 0, 0), pl("B", 600, 0, 0)]
    packages = [pkg("A", 500, 400, 400, 10), pkg("B", 500, 400, 400, 10)]
    snapshot = copy.deepcopy(placements)
    rearrange_locally(
        placements, packages, [], get_profile("20GP"),
        _constraints(LayerStrategyConfig(), get_profile("20GP")),
        RearrangeBudget(max_nodes=4, max_moves=2, max_candidates=8))
    assert placements == snapshot


def test_rejected_moves_record_why():
    packages = [pkg(f"P{i}", 1200, 900, 700, 200) for i in range(12)]
    container = get_profile("20GP")
    g = generate_candidates(packages, container)
    base = [c for c in g["candidates"] if c["strategy"] == "base"][0]
    result = rearrange_locally(
        base["_placements"], packages, base["_unplaced"], container,
        _constraints(LayerStrategyConfig(), container),
        RearrangeBudget(max_nodes=20, max_moves=5, max_candidates=30))
    for entry in result["history"]:
        assert entry["result"] in ("ACCEPTED", "REJECTED_HARD", "REJECTED_ENTRY")
        if entry["result"] == "REJECTED_HARD":
            assert entry["codes"]


# --- honest no-improvement --------------------------------------------------
def test_no_improvement_reported_when_nothing_can_move():
    packages = [pkg("ONLY", 500, 400, 400, 10)]
    result = rearrange_locally(
        [pl("ONLY", 0, 0, 0)], packages, [], get_profile("20GP"),
        _constraints(LayerStrategyConfig(), get_profile("20GP")),
        RearrangeBudget(max_nodes=4, max_moves=2, max_candidates=8))
    assert result["status"] == "NO_IMPROVEMENT"
    assert result["delta"]["placed_volume_m3"] == 0


# --- budget -----------------------------------------------------------------
def test_budget_respected_strictly():
    packages = [pkg(f"P{i}", 1000, 700, 600, 150) for i in range(10)]
    container = get_profile("20GP")
    g = generate_candidates(packages, container)
    base = [c for c in g["candidates"] if c["strategy"] == "base"][0]
    budget = RearrangeBudget(max_nodes=10, max_moves=3, max_candidates=15)
    result = rearrange_locally(
        base["_placements"], packages, base["_unplaced"], container,
        _constraints(LayerStrategyConfig(), container), budget)
    o = result["observed"]
    assert o["nodes"] <= budget.max_nodes
    assert o["moves"] <= budget.max_moves
    assert o["candidates_tried"] <= budget.max_candidates


def test_no_time_based_acceptance_in_code():
    import app.services.loading.local_rearrange as mod
    tree = ast.parse(Path(mod.__file__).read_text(encoding="utf-8"))
    imported = [n.module for n in ast.walk(tree)
                if isinstance(n, ast.ImportFrom) and n.module]
    assert "time" not in imported


# --- determinism / real data ------------------------------------------------
def test_deterministic_with_fixed_budget():
    packages = [pkg(f"P{i}", 1150, 780, 620, 200) for i in range(12)]
    container = get_profile("20GP")
    g = generate_candidates(packages, container)
    base = [c for c in g["candidates"] if c["strategy"] == "base"][0]
    dumps = []
    for _ in range(3):
        result = rearrange_locally(
            base["_placements"], packages, base["_unplaced"], container,
            _constraints(LayerStrategyConfig(), container),
            RearrangeBudget(max_nodes=20, max_moves=6, max_candidates=30))
        dumps.append(json.dumps(
            {"status": result["status"], "delta": result["delta"],
             "best_placements": result["best_placements"]},
            sort_keys=True, ensure_ascii=False))
    assert dumps[0] == dumps[1] == dumps[2]


def test_real_workbook_rearrange_never_increases_hard_violations():
    if not FIXTURE.exists():
        pytest.xfail("NOT_COVERED(REQ_FIXTURE): fixture workbook not present")
    from app.services.loading import cargo_adapter
    ship = cargo_adapter.parse_document(FIXTURE.read_bytes(), FIXTURE.name)
    packages = cargo_adapter.adapt_packages(ship)
    container = get_profile("40HQ")
    g = generate_candidates(packages, container)
    base = [c for c in g["candidates"] if c["strategy"] == "base"][0]
    result = rearrange_locally(
        base["_placements"], packages, base["_unplaced"], container,
        _constraints(LayerStrategyConfig(), container),
        RearrangeBudget(max_nodes=20, max_moves=6, max_candidates=30))
    assert not result["best"]["hard_violations"]
    assert result["delta"]["entry_blocked_change"] <= 0
    assert result["sea_stability_verified"] is False
