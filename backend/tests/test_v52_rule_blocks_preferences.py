"""V5.2 · Selectable rule blocks and Hybrid candidate-preference scoring."""
from __future__ import annotations

import pytest

from app.services.rule_center.service import compile_content, validate_ruleset_content
from experiments.hybrid.datasets import builtin_datasets
from experiments.hybrid.orchestrator import solve_hybrid
from app.services.rule_center.preferences import (
    PREF_EFFECTS, PREFERENCE_RANKING_VERSION, block_catalog,
    preference_cost, preference_rules_from_compile, rules_from_blocks,
)
from experiments.solver3d.models import CandidateSolution, Placement3D


def _compile(ids: list[str]) -> dict:
    content = validate_ruleset_content({"name": "V5.2 blocks", "rules": rules_from_blocks(ids)})
    return compile_content(content)


def test_block_catalog_and_compile_emits_preferences():
    cat = block_catalog()
    assert len(cat["blocks"]) >= 9
    assert set(cat["preference_effects"]) == PREF_EFFECTS
    assert "dense_packing" in {b["block_id"] for b in cat["blocks"]}
    assert "heavy_at_bottom" in {b["block_id"] for b in cat["blocks"]}

    comp = _compile(["dense_packing", "heavy_at_bottom", "fragile_on_top", "hard_height_2250"])
    prefs = preference_rules_from_compile(comp)
    assert len(prefs) == 3
    assert [p["effect"] for p in prefs] == [
        "pref_dense_packing", "pref_heavy_at_bottom", "pref_fragile_on_top"]
    assert comp["validator_constraints"]["hard_height_limit_mm"] == 2250.0
    statuses = {s["rule_id"]: s for s in comp["rule_statuses"]}
    assert statuses["BLK-DENSE_PACKING"]["status"] == "ACTIVE"
    assert statuses["BLK-DENSE_PACKING"]["execution_evidence"]["scope"] == "SELECTION_PREFERENCE_ONLY"
    assert "preference_rules" in statuses["BLK-DENSE_PACKING"]["execution_evidence"]["solver_options_keys"]
    assert statuses["BLK-HARD_HEIGHT_2250"]["status"] == "ACTIVE"
    assert "hard_height_limit_mm" in statuses["BLK-HARD_HEIGHT_2250"]["execution_evidence"]["validator_constraints_keys"]


def test_hard_unsupported_idea_is_not_promoted_to_hard():
    comp = _compile(["heavy_at_bottom"])
    st = comp["rule_statuses"][0]
    assert st["severity"] == "PREFERENCE"
    assert st["status"] == "ACTIVE"
    assert st["execution_evidence"]["validator_supported"] is False
    assert st["execution_evidence"]["validator_constraints_keys"] == []


def test_heavy_at_bottom_preference_scores_real_geometry():
    rows = {"A": {"gross_weight_kg": 900.0, "fragile": False},
            "B": {"gross_weight_kg": 100.0, "fragile": False}}
    profile = type("P", (), {"length_mm": 6000.0, "width_mm": 2350.0, "height_mm": 2350.0})()
    pref = [{"rule_id": "BLK-HEAVY_AT_BOTTOM", "action": "prefer_heavy_at_bottom",
             "effect": "pref_heavy_at_bottom", "priority": 75.0}]
    low = CandidateSolution(
        strategy="test", seed=1, order_variant="low_cog",
        placements=[
            Placement3D("A", 0, 0, 0, 1000, 800, 600, False),
            Placement3D("B", 1000, 0, 600, 1000, 800, 600, False),
        ], unplaced=[], elapsed_s=0.1, nodes=1, anchors_generated=1,
        metrics={"floor_utilization": 0.3, "volume_utilization": 0.1},
    )
    high = CandidateSolution(
        strategy="test", seed=1, order_variant="high_cog",
        placements=[
            Placement3D("B", 0, 0, 0, 1000, 800, 600, False),
            Placement3D("A", 1000, 0, 600, 1000, 800, 600, False),
        ], unplaced=[], elapsed_s=0.1, nodes=1, anchors_generated=1,
        metrics={"floor_utilization": 0.3, "volume_utilization": 0.1},
    )
    c_low, d_low = preference_cost(low, pref, rows, profile)
    c_high, d_high = preference_cost(high, pref, rows, profile)
    assert c_low < c_high
    assert d_low[0]["neutral"] is False and d_high[0]["neutral"] is False

    # Missing mass evidence must stay neutral instead of fabricating an effect.
    c_none, d_none = preference_cost(low, pref, {}, profile)
    assert c_none == 0.5 and d_none[0]["neutral"] is True


def test_solve_hybrid_consumes_preference_rules_without_weakening_legality():
    ds = builtin_datasets(("mixed_stackable",))["mixed_stackable"]
    comp = _compile(["dense_packing", "heavy_at_bottom", "weight_balance", "low_handling"])
    rules = {"ruleset_id": "v52-test", "solver_options": dict(comp["solver_options"]),
             "validator_constraints": dict(comp["validator_constraints"]),
             "active_rule_ids": list(comp["active_rule_ids"])}
    plain = solve_hybrid(ds["packages"], container_code=ds["container_code"],
                         strategy="hybrid_destroy_repair", budget_s=1.0, seed=1)
    pref = solve_hybrid(ds["packages"], container_code=ds["container_code"],
                        strategy="hybrid_destroy_repair", rules=rules,
                        budget_s=1.0, seed=1)
    pe = pref["preference_evidence"]
    assert pe["ranking_version"] == PREFERENCE_RANKING_VERSION
    assert len(pe["active_rules"]) == 4
    assert pe["scope"] == "SELECTION_PREFERENCE_ONLY"
    assert len(pe["best_candidate_rule_evaluation"]) == 4
    # Preference ranking may never lose a placed cargo or make an illegal plan legal by fiat.
    assert pref["summary"]["placed"] >= plain["summary"]["placed"]
    assert pref["summary"]["validator_passed"] is True
