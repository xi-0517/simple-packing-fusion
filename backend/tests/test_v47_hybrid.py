"""V4.7 Hybrid Solver · unit + integration tests (additive, no core edits)."""
from __future__ import annotations

import pytest

from experiments.hybrid.candidate_pool import CandidatePool, candidate_id
from experiments.hybrid.datasets import builtin_datasets
from experiments.hybrid.orchestrator import (
    STRATEGIES, load_rules, run_benchmark, solve_hybrid,
)
from experiments.hybrid.pareto import hard_legality, pareto_front
from experiments.hybrid.seed_adapter import (
    normalize_rows, seed_from_2d, to_production_packages,
)
from experiments.hybrid.shared_validation import (
    build_search_config, build_shared_constraints, constraints_fingerprint,
    make_shared_validator,
)


@pytest.fixture(scope="module")
def mixed_light():
    return builtin_datasets(("mixed_light",))["mixed_light"]


def test_normalize_rows_preserves_identity_and_single_top_load_evidence(mixed_light):
    rows = normalize_rows(mixed_light["packages"])
    assert len(rows) == 12
    assert len({r["source_line_id"] for r in rows}) == 12
    for r in rows:
        assert r["declared_top_load_kg"] == r["max_top_load_kg"] == 800.0
        assert r["gross_weight_basis"] == "per_package"
        assert r["planning_mass_kg"] == r["gross_weight_kg"]
    pkgs = to_production_packages(rows)
    assert len(pkgs) == len(rows)
    assert all(p.max_top_load_kg == 800.0 for p in pkgs)


def test_shared_validator_is_identical_for_every_strategy(mixed_light):
    cons = build_shared_constraints(None, {})
    v1 = make_shared_validator(cons)
    v2 = make_shared_validator(cons)
    assert v1.fingerprint == v2.fingerprint == constraints_fingerprint(cons)
    assert v1.stack_trial is True and v2.stack_trial is True
    assert v1.shared_constraints == v2.shared_constraints


def test_seed_adapter_preserves_coords_support_and_unplaced_reason(mixed_light):
    from app.services.loading.container_specs import get_profile

    out = solve_hybrid(mixed_light["packages"], container_code="20GP",
                       strategy="2d_baseline", budget_s=2.0, seed=1)
    assert out["summary"]["placed"] == 12
    # Rebuild the seed from the same 2D baseline through the adapter directly.
    from experiments.hybrid.orchestrator import _seed_2d

    cons = build_shared_constraints(None, {})
    seed = _seed_2d(mixed_light["packages"], get_profile("20GP"), "20GP", cons,
                    make_shared_validator(cons))
    assert seed.metadata["2d_result_id"]
    assert len(seed.placements) == 12
    assert all(p.source_line_id for p in seed.placements)
    assert all(0 <= p.x and 0 <= p.y and p.z >= 0 for p in seed.placements)


def test_five_strategies_all_use_production_validator(mixed_light):
    for st in STRATEGIES:
        r = solve_hybrid(mixed_light["packages"], container_code="20GP",
                         strategy=st, budget_s=2.0, seed=1)
        assert r["is_authoritative_plan"] is False
        assert r["validator_identity"]["validator_authority"].endswith("validator.validate")
        s = r["summary"]
        assert s["validator_status"] in ("FEASIBLE", "PARTIAL", "CONDITIONAL", "INFEASIBLE")
        assert isinstance(s["validator_passed"], bool)
        assert s["placed"] + len(s["unplaced_codes"]) >= 0
        assert r["candidate_pool"]["legal_unique_count"] >= 1


def test_destroy_repair_operators_really_relocate_seeded_items():
    ds = builtin_datasets(("mixed_stackable",))["mixed_stackable"]
    r = solve_hybrid(ds["packages"], container_code="40GP",
                     strategy="hybrid_destroy_repair", budget_s=4.0, seed=1)
    ops = r["operation_stats"]
    assert ops["iterations"] > 0
    assert ops["items_removed"] > 0
    assert ops["repair_calls"] > 0
    assert ops["moves_accepted"] > 0
    assert ops["items_relocated"] > 0, "D&R must move original 2D items, not only add unplaced"
    # On a fully-loaded dataset blocker_removal has no unplaced target; the
    # other two operators still run.  Blocker Removal is asserted separately
    # on floor_tight below.
    assert len(set(ops["operator_sequence"])) >= 2
    assert ops["stack_removal_calls"] > 0 and ops["region_destroy_calls"] > 0


def test_blocker_removal_runs_on_floor_tight():
    ds = builtin_datasets(("floor_tight",))["floor_tight"]
    r = solve_hybrid(ds["packages"], container_code="40GP",
                     strategy="hybrid_destroy_repair", budget_s=4.0, seed=1)
    ops = r["operation_stats"]
    assert ops["blocker_removal_calls"] > 0
    assert ops["stack_removal_calls"] > 0
    assert ops["region_destroy_calls"] > 0


def test_candidate_pool_dedupe_topk_pareto_and_illegal_quarantine(mixed_light):
    from experiments.hybrid.shared_validation import evaluate_candidate
    from experiments.hybrid.orchestrator import _seed_2d

    from app.services.loading.container_specs import get_profile

    cons = build_shared_constraints(None, {})
    vf = make_shared_validator(cons)
    seed = _seed_2d(mixed_light["packages"], get_profile("20GP"), "20GP", cons, vf)
    pool = CandidatePool(top_k=3)
    a = evaluate_candidate(seed.baseline_candidate, seed.packages, seed.profile, vf)
    assert pool.add(a, protected=True, strategy="2d_seed")["accepted"] is True
    assert pool.add(a, strategy="copy")["duplicate"] is True
    b = evaluate_candidate(type(a)(strategy="test", seed=2, order_variant="x",
                                    placements=[], unplaced=[], elapsed_s=0.0,
                                    nodes=0, anchors_generated=0),
                           seed.packages, seed.profile, vf)
    # Empty layout is a PARTIAL legal candidate, not a hard-infeasible one.
    assert hard_legality(b)[0] == 0
    assert pool.add(b, strategy="empty")["accepted"] is True
    d = pool.to_dict()
    assert d["legal_unique_count"] == 2
    assert d["protected_2d_baseline_id"] == candidate_id(a)
    assert len(d["top_k"]) <= 3
    assert len(d["pareto_front"]) >= 1
    assert hard_legality(a)[0] == 0


def test_rule_center_compile_entry_hard_active_and_disabled_gating(app_env):
    ruleset = {
        "name": "V4.7 测试规则", "customer_name": "测试客户",
        "container_codes": ["20GP"],
        "rules": [{
            "rule_id": "R47", "name": "限高2100", "severity": "HARD",
            "priority": 10, "enabled": True,
            "condition": {"logic": "AND", "children": [
                {"field": "package_type", "op": "equals", "value": "carton"}]},
            "actions": [{"action": "set_hard_height_limit_mm", "value": 2100}],
        }],
    }
    created = app_env.post("/api/v1/rule-center/rule-sets", json=ruleset)
    assert created.status_code == 200, created.text
    rid = created.json()["data"]["id"]
    compiled = app_env.get(f"/api/v1/rule-center/rule-sets/{rid}/compiled")
    assert compiled.status_code == 200, compiled.text
    data = compiled.json()["data"]
    assert data["enabled"] is True
    assert data["compile"]["active_rule_ids"] == ["R47"]
    assert data["compile"]["validator_constraints"]["hard_height_limit_mm"] == 2100

    app_env.post(f"/api/v1/rule-center/rule-sets/{rid}/enabled", json={"enabled": False})
    off = app_env.get(f"/api/v1/rule-center/rule-sets/{rid}/compiled").json()["data"]
    assert off["enabled"] is False
    assert off["compile"]["validator_constraints"] == {}
    assert off["compile"]["active_rule_ids"] == []


def test_hybrid_api_solve_and_benchmark(app_env):
    caps = app_env.get("/api/v1/hybrid-solver/capabilities")
    assert caps.status_code == 200, caps.text
    assert caps.json()["data"]["strategies"] == list(STRATEGIES)

    ds = builtin_datasets(("mixed_light",))["mixed_light"]
    solved = app_env.post("/api/v1/hybrid-solver/solve", json={
        "packages": ds["packages"], "container_code": "20GP",
        "strategy": "hybrid_destroy_repair", "budget_s": 2.0, "seed": 1,
    })
    assert solved.status_code == 200, solved.text
    data = solved.json()["data"]
    assert data["is_authoritative_plan"] is False
    assert data["operation_stats"]["repair_calls"] > 0

    bench = app_env.post("/api/v1/hybrid-solver/benchmark", json={
        "dataset_names": ["mixed_light"], "budget_s": 2.0, "seed": 1,
    })
    assert bench.status_code == 200, bench.text
    b = bench.json()["data"]
    assert set(b["datasets"]["mixed_light"]["strategies"]) == set(STRATEGIES)
    assert b["fairness"]["identical_validator_config"] is True
    assert b["fairness"]["identical_cargo_rows"] is True


# ---------------------------------------------------------------------------
# V4.7 Final Closeout · regression tests for audited defects
# ---------------------------------------------------------------------------

def test_top_k_never_duplicates_and_protected_baseline_survives(mixed_light):
    """Protected 2D baseline must stay a live pool member when its layout is
    replaced by a better-ranked identical layout; Top-K must not duplicate IDs."""
    from app.services.loading.container_specs import get_profile
    from experiments.hybrid.shared_validation import evaluate_candidate
    from experiments.hybrid.orchestrator import _seed_2d
    from experiments.solver3d.models import CandidateSolution

    cons = build_shared_constraints(None, {})
    vf = make_shared_validator(cons)
    seed = _seed_2d(mixed_light["packages"], get_profile("20GP"), "20GP", cons, vf)
    pool = CandidatePool(top_k=4)
    base = evaluate_candidate(type(seed.baseline_candidate)(
        strategy=seed.baseline_candidate.strategy, seed=0,
        order_variant="2d_solve_full_load",
        placements=[type(p)(**p.to_dict()) for p in seed.baseline_candidate.placements],
        unplaced=list(seed.baseline_candidate.unplaced),
        elapsed_s=0.9, nodes=0, anchors_generated=0),
        seed.packages, seed.profile, vf)
    assert pool.add(base, protected=True, strategy="2d_seed")["accepted"] is True
    same_layout = type(base)(strategy="hybrid_add_only", seed=1, order_variant="add_only",
                             placements=[type(p)(**p.to_dict()) for p in base.placements],
                             unplaced=list(base.unplaced), elapsed_s=0.1,
                             nodes=0, anchors_generated=0)
    evaluate_candidate(same_layout, seed.packages, seed.profile, vf)
    assert pool.add(same_layout, strategy="hybrid_add_only")["duplicate"] is True
    rows = pool.to_dict()
    ids = [r["candidate_id"] for r in rows["top_k"]]
    assert len(ids) == len(set(ids)), "Top-K must not repeat the same candidate_id"
    assert rows["protected_2d_baseline_id"] in ids
    assert all(r["feasibility_tier"] in ("DELIVERABLE", "LOCALLY_FEASIBLE") for r in rows["top_k"])


def test_pareto_direction_ties_and_p0_gate():
    from experiments.hybrid.pareto import dominates
    from experiments.solver3d.models import CandidateSolution

    def mk(placed, floor, vol, elapsed, *, hard=False, priority=0):
        v = {"passed": not hard, "status": "INFEASIBLE" if hard else "FEASIBLE",
             "hard_error_codes": ["HARD_X"] if hard else [],
             "customer_error_codes": [], "delivery_eligible": not hard}
        c = CandidateSolution(strategy="t", seed=1, order_variant="x",
                              placements=[], unplaced=[], elapsed_s=elapsed,
                              nodes=0, anchors_generated=0,
                              validator=v,
                              metrics={"floor_utilization": floor,
                                       "volume_utilization": vol})
        for i in range(placed):
            c.placements.append(type("P", (), {"cargo_id": f"C{i}", "tier": 0,
                                               "x": i, "y": 0, "z": 0,
                                               "length_mm": 1, "width_mm": 1,
                                               "height_mm": 1, "rotated": False})())
        return c

    legal = mk(10, 0.8, 0.5, 1.0)
    illegal = mk(12, 0.9, 0.6, 0.2, hard=True)
    assert dominates(legal, illegal) is True
    assert dominates(illegal, legal) is False
    better = mk(11, 0.8, 0.5, 1.0)
    worse = mk(10, 0.7, 0.5, 1.0)
    assert dominates(better, worse) is True
    assert dominates(worse, better) is False
    # Equal numeric objectives: neither dominates the other
    a = mk(10, 0.8, 0.5, 1.0)
    b = mk(10, 0.8, 0.5, 1.0)
    assert dominates(a, b) is False and dominates(b, a) is False
    # Trade-off: fewer placed but higher floor utilisation is non-dominated
    trade = mk(10, 0.9, 0.5, 1.0)
    assert dominates(better, trade) is False and dominates(trade, better) is False
    assert dominates(trade, a) is True
    front = pareto_front([a, b, better, trade, illegal])
    assert len(front) == 2 and better in front and trade in front


def test_active_hard_and_soft_rules_affect_2d_seed_and_3d_repair(app_env):
    """HARD + SOFT/PREFERENCE + UNSUPPORTED rules stay honest and actually
    change the 2D initial solution and 3D search config."""
    payload = {
        "name": "V4.7 Final 规则链", "severities": ["HARD", "SOFT", "PREFERENCE"],
        "rules": [
            {"rule_id": "F-HARD", "name": "硬限高2300", "severity": "HARD",
             "priority": 10, "enabled": True,
             "condition": {"logic": "AND", "children": [
                 {"field": "package_type", "op": "equals", "value": "carton"}]},
             "actions": [{"action": "set_hard_height_limit_mm", "value": 2300}]},
            {"rule_id": "F-SOFT", "name": "优选高度2100", "severity": "SOFT",
             "priority": 5, "enabled": True,
             "condition": {"logic": "AND", "children": [
                 {"field": "package_type", "op": "equals", "value": "carton"}]},
             "actions": [{"action": "set_preferred_height_mm", "value": 2100}]},
            {"rule_id": "F-PREF", "name": "偏好高度2050", "severity": "PREFERENCE",
             "priority": 1, "enabled": True,
             "condition": {"logic": "AND", "children": [
                 {"field": "package_type", "op": "equals", "value": "carton"}]},
             "actions": [{"action": "set_preferred_height_mm", "value": 2050}]},
            {"rule_id": "F-UNSUP", "name": "人工确认", "severity": "HARD",
             "priority": 0, "enabled": True,
             "condition": {"logic": "AND", "children": [
                 {"field": "package_type", "op": "equals", "value": "glass"}]},
             "actions": [{"action": "require_manual_confirmation"}]},
        ],
    }
    created = app_env.post("/api/v1/rule-center/rule-sets", json=payload)
    assert created.status_code == 200, created.text
    rid = created.json()["data"]["id"]
    compiled = app_env.get(f"/api/v1/rule-center/rule-sets/{rid}/compiled").json()["data"]["compile"]
    assert set(compiled["active_rule_ids"]) == {"F-HARD", "F-SOFT", "F-PREF"}
    assert compiled["unsupported_rule_ids"] == ["F-UNSUP"]
    assert compiled["validator_constraints"]["hard_height_limit_mm"] == 2300
    assert compiled["validator_constraints"]["preferred_height_mm"] == 2100

    # Append a second version with tighter ACTIVE limits; version selection
    # must be read-only and change the actual 2D seed result.
    v2 = dict(payload)
    v2["rules"] = [dict(r) for r in payload["rules"]]
    v2["rules"][0]["actions"] = [{"action": "set_hard_height_limit_mm", "value": 2100}]
    v2["rules"][1]["actions"] = [{"action": "set_preferred_height_mm", "value": 2000}]
    v2["rules"][2]["actions"] = [{"action": "set_preferred_height_mm", "value": 1950}]
    upd = app_env.post(f"/api/v1/rule-center/rule-sets/{rid}/versions", json=v2)
    assert upd.status_code == 200, upd.text
    assert upd.json()["data"]["current_version"] == 2

    ds = builtin_datasets(("hetero_fragile_mix",))["hetero_fragile_mix"]
    s1 = app_env.post("/api/v1/hybrid-solver/solve", json={
        "packages": ds["packages"], "container_code": "20GP",
        "strategy": "2d_baseline", "ruleset_id": rid, "ruleset_version": 1,
        "budget_s": 2.0, "seed": 1,
    }).json()["data"]
    s2 = app_env.post("/api/v1/hybrid-solver/solve", json={
        "packages": ds["packages"], "container_code": "20GP",
        "strategy": "2d_baseline", "ruleset_id": rid, "ruleset_version": 2,
        "budget_s": 2.0, "seed": 1,
    }).json()["data"]
    assert s1["validator_identity"]["constraints"]["preferred_height_mm"] == 2100
    assert s1["search_config"]["preferred_height_mm"] == 2100
    assert s2["validator_identity"]["constraints"]["hard_height_limit_mm"] == 2100
    assert s2["search_config"]["preferred_height_mm"] == 2000
    assert s1["summary"]["max_height_mm"] != s2["summary"]["max_height_mm"], \
        "ACTIVE HARD/SOFT rules must change the 2D initial solution"
    assert s1["ruleset"]["execution_evidence"]["unsupported_rules_withheld"] == ["F-UNSUP"]


def test_canonical_adapter_mass_and_slots_align_with_v351():
    """G3/G4 adapter-side closure: raw canonical snapshot passes authoritative
    validate_snapshot without MISSING_MASS; server-only fields stay absent."""
    from app.services.loading.container_specs import get_profile
    from experiments.hybrid.orchestrator import solve_hybrid
    from app.services.simple_packing.plan_authority import validate_snapshot
    from experiments.solver3d.adapter import to_canonical_payload

    ds = builtin_datasets(("mixed_light",))["mixed_light"]
    r = solve_hybrid(ds["packages"], container_code="20GP",
                     strategy="2d_baseline", budget_s=1.0, seed=1)
    cand = r["_produced"][0]
    from experiments.hybrid.seed_adapter import to_production_packages
    payload = to_canonical_payload(cand, to_production_packages(ds["packages"]),
                                   get_profile("20GP"), container_code="20GP")
    snap = payload["snapshot"]
    assert snap["container_slots"][0]["code"] == "20GP"
    assert all("mass_kg" in c for b in snap["per_bin"] for c in b["coords"])
    assert "solve_anchor" not in snap and "quality_gate" not in snap and "rule_snapshot" not in snap
    verdict = validate_snapshot(snap)
    assert "MISSING_MASS" not in (verdict.get("evidence_codes") or [])


def test_repair_reinserts_unplaced_box_via_ems_and_extreme_points():
    """Unplaced/removed cargo participates in the same repair path used by
    Add-only and Destroy & Repair; EMS and EP both generate real anchors."""
    from app.services.loading.container_specs import get_profile
    from experiments.hybrid.operators import (
        OperatorStats, _rebuild_state, repair,
    )
    from experiments.hybrid.seed_adapter import to_production_packages
    from experiments.solver3d.constraints import box_from_package

    ds = builtin_datasets(("mixed_light",))["mixed_light"]
    rows = ds["packages"][:2]
    pkgs = to_production_packages(rows)
    boxes = {p.cargo_id: box_from_package(p) for p in pkgs}
    cons = build_shared_constraints(None, {})
    profile = get_profile("20GP")
    for strategy in ("ems", "extreme_points"):
        cfg = build_search_config(cons, strategy=strategy, time_limit_s=2.0, seed=1)
        state = _rebuild_state([], boxes, profile, cfg, "hybrid_add_only")
        first = boxes[rows[0]["cargo_id"]]
        assert _insert_direct(state, first, boxes, profile, cfg) is None
        stats = OperatorStats()
        left = repair(state, boxes, [boxes[rows[1]["cargo_id"]]], profile, cfg,
                      stats, 1e12, seed=1)
        assert left == []
        assert len(state.placements) == 2
        assert stats.anchors_generated > 0 and stats.repair_calls == 1


def _insert_direct(state, box, boxes, profile, cfg):
    import time
    from experiments.hybrid.operators import OperatorStats, _insert_one
    return _insert_one(state, box, boxes, profile, cfg, OperatorStats(), time.perf_counter() + 2.0)

