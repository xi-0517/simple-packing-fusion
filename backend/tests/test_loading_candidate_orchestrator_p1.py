"""V3.0 P1: production orchestration of the three-strategy candidate engine.

Contract proved here:
* default OFF -- build_plan output shape/heuristic unchanged, no additive field;
* explicit opt-in -- three candidates, local rearrangement, FINAL re-validation
  and entry-path check, graded winner, additive metadata;
* winner_is_executable is a REAL verdict -- never a hardcoded constant;
* a proven BLOCKED entry path can never produce an executable winner;
* no container is added and specified count is honoured.
"""

from __future__ import annotations

import ast
from pathlib import Path

from app.services.loading.candidate_orchestrator import (
    CandidateSelectionOptions,
    run_candidate_selection,
)
from app.services.loading.container_specs import apply_overrides, get_profile
from app.services.loading.entry_path import ENTRY_PATH_BLOCKED, ENTRY_PATH_PASS
from app.services.loading.local_rearrange import RearrangeBudget
from app.services.loading.manifest import CargoPackage, expand_packages
from app.services.loading.plan_service import build_plan


def pkg(cid, length, width, height, mass, *, top_load=800, layers=3):
    return CargoPackage(
        cargo_id=cid, description=cid, package_type="Box", quantity=1,
        package_count=1, length_mm=length, width_mm=width, height_mm=height,
        gross_weight_kg=mass, net_weight_kg=None, can_rotate_90=True,
        stackable=True, stackable_known=True,
        max_top_load_kg=top_load, max_stack_layers=layers,
    )


def _samples(n=8):
    return [pkg(f"P{i}", 1200, 800, 700, 250) for i in range(n)]


def _constraints():
    return {
        "hard_height_limit_mm": None, "preferred_height_mm": None,
        "stack_compatibility": {}, "group_prefixes": [],
        "enforce_exact_layers": True,
        "same_size": {"mode": "off", "tolerance_mm": 0, "compare_orientation": True},
    }


def test_default_build_plan_has_no_candidate_field():
    plan = build_plan([], _samples(), get_profile("20GP"))
    assert "candidate_selection" not in plan
    assert not plan["solve"]["heuristic"].startswith("CANDIDATE_ENGINE:")


def test_optin_build_plan_adds_metadata_and_uses_winner_coordinates():
    plan = build_plan(
        [], _samples(), get_profile("20GP"),
        strategy_options={"candidate_optimization": True})
    assert "candidate_selection" in plan
    sel = plan["candidate_selection"]
    assert sel["experiment"] is True
    assert sel["default_flow_changed"] is False
    assert sel["status"] == "SELECTED"
    assert sel["chosen_strategy"] == sel["winner_strategy"]
    assert plan["solve"]["heuristic"].startswith("CANDIDATE_ENGINE:")
    # Formal plan coordinates must come from the chosen winner, single-source.
    assert len(plan["cargo_coordinates"]) == len(plan["solve"]["placements"])
    assert len(plan["loading_order"]) == len(plan["solve"]["placements"])


def test_three_candidates_all_revalidated_and_entry_checked():
    out = run_candidate_selection(
        expand_packages(_samples()), get_profile("20GP"), _constraints(),
        CandidateSelectionOptions(enable_local_rearrange=False))
    strategies = {c["strategy"] for c in out["final_candidates"]}
    assert strategies == {"base", "layered", "residual"}
    for c in out["final_candidates"]:
        assert c["entry_state"] in (ENTRY_PATH_PASS, ENTRY_PATH_BLOCKED, "ENTRY_PATH_UNVERIFIED")
        # Final metrics are present for every candidate (not just the winner).
        assert "validation_status" in c
    assert out["all_validated_by"] == "loading.validator.validate (on FINAL placements)"


def test_winner_is_executable_is_a_real_verdict():
    # A clean small case: straight push clears the real door, no hard violation.
    out = run_candidate_selection(
        expand_packages(_samples()), get_profile("20GP"), _constraints(),
        CandidateSelectionOptions(enable_local_rearrange=False))
    assert out["winner_is_executable"] is True
    assert out["winner_non_executable_reasons"] == []
    # The verdict follows the data, not a constant: the generation-time engine
    # itself reports winner_is_executable=False for the very same candidates.
    from app.services.loading.candidate_engine import (
        compare_candidates, generate_candidates)
    generated = generate_candidates(expand_packages(_samples()), get_profile("20GP"))
    assert compare_candidates(generated)["winner_is_executable"] is False


def test_blocked_entry_path_never_yields_executable_winner():
    # A door far narrower than the cargo: a straight horizontal push is proven
    # blocked for every item, so no winner may be claimed executable.
    container = apply_overrides(
        get_profile("20GP"), {"door_width_mm": 300, "door_height_mm": 300})
    out = run_candidate_selection(
        expand_packages(_samples()), container, _constraints(),
        CandidateSelectionOptions(enable_local_rearrange=False))
    assert out["winner_is_executable"] is False
    assert any("门径" in r for r in out["winner_non_executable_reasons"])
    # Every candidate is eliminated by the entry gate -> honest fallback to Base.
    assert out["fallback_used"] is True
    assert out["chosen_strategy"] == "base"


def test_local_rearrangement_and_no_container_growth():
    budget = RearrangeBudget(max_nodes=20, max_moves=10, max_candidates=30, beam_width=2)
    out = run_candidate_selection(
        expand_packages(_samples()), get_profile("20GP"), _constraints(),
        CandidateSelectionOptions(
            enable_local_rearrange=True, rearrange_budget=budget))
    for name, stage in out["per_candidate_stages"].items():
        assert stage["rearrange_status"] in ("IMPROVED", "NO_IMPROVEMENT", "DISABLED")
    # The orchestrator never adds a container: it only returns placements for
    # the single container its caller handed in.
    assert isinstance(out["chosen"]["placements"], list)
    assert len(out["chosen"]["placements"]) <= len(_samples())


def test_no_professional_rule_contamination():
    import app.services.loading.candidate_orchestrator as mod
    tree = ast.parse(Path(mod.__file__).read_text(encoding="utf-8"))
    imports = [n.module for n in ast.walk(tree)
               if isinstance(n, ast.ImportFrom) and n.module]
    assert not any("simple_packing" in name for name in imports)


# --- API layer opt-in propagation -----------------------------------------
def _api_packages(n=6):
    return [pkg(f"P{i}", 1200, 800, 700, 250).to_dict() for i in range(n)]


def test_solve_endpoint_optin_is_off_by_default(app_env):
    resp = app_env.post("/api/v1/loading/solve", json={
        "packages": _api_packages(), "container_code": "20GP"})
    assert resp.status_code == 200, resp.text
    plan = resp.json()["data"]
    assert "candidate_selection" not in plan


def test_solve_endpoint_propagates_optin(app_env):
    resp = app_env.post("/api/v1/loading/solve", json={
        "packages": _api_packages(), "container_code": "20GP",
        "candidate_optimization": True})
    assert resp.status_code == 200, resp.text
    plan = resp.json()["data"]
    assert "candidate_selection" in plan
    assert plan["candidate_selection"]["chosen_strategy"] in (
        "base", "layered", "residual")


def test_solve_endpoint_optin_with_rearrange_disabled(app_env):
    resp = app_env.post("/api/v1/loading/solve", json={
        "packages": _api_packages(), "container_code": "20GP",
        "candidate_optimization": True,
        "candidate_optimization_options": {"enable_local_rearrange": False}})
    assert resp.status_code == 200, resp.text
    plan = resp.json()["data"]
    opts = plan["candidate_selection"]["options"]
    assert opts["enable_local_rearrange"] is False


def test_multi_container_optin_honours_specified_count(app_env):
    created = app_env.post("/api/v1/loading/customer-profiles", json={
        "name": "P1 多柜测试",
        "rules": [],
        "defaults": {"container_count": 2, "container_types": ["20GP", "20GP"],
                     "strategy": {"strategy_code": "N_LAYER"}},
        "objectives": ["maximize_loaded_packages"],
    })
    assert created.status_code == 201, created.text
    pid = created.json()["data"]["profile_id"]
    body = {
        "packages": _api_packages(8),
        "container_codes": ["20GP", "20GP"],
        "candidate_optimization": True,
    }
    resp = app_env.post(f"/api/v1/loading/customer-profiles/{pid}/plan", json=body)
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    # Specified container count is a hard ceiling: never more than requested.
    assert len(data["containers"]) <= 2
    assert data["requested_container_count"] <= 2
    # Each container's plan carries the additive P1 metadata.
    for container_plan in data["containers"]:
        assert "candidate_selection" in container_plan


def test_build_plan_fallback_keeps_original_production_base():
    # With a door far too narrow for every item, no candidate qualifies.
    narrow = apply_overrides(
        get_profile("20GP"), {"door_width_mm": 300, "door_height_mm": 300})
    default = build_plan([], _samples(), narrow)
    opted = build_plan([], _samples(), narrow,
                       strategy_options={"candidate_optimization": True})
    sel = opted["candidate_selection"]
    assert sel["fallback_used"] is True
    assert sel["adopted"] is False
    # The original production Base result is kept unchanged, NOT the candidate
    # engine's base (which uses allow_stacking=True).
    assert opted["solve"]["heuristic"] == default["solve"]["heuristic"]
    assert opted["candidate_selection"]["winner_is_executable"] is False
