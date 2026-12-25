"""V3.2.1 adaptive orchestration tests — gates, isolation, determinism, budgets."""

from __future__ import annotations

import copy
import hashlib
import json

from app.services.loading.v32.adapter import constraints_from_profile, solve_candidate
from app.services.loading.v32.bench import REGISTRY, load_case
from app.services.loading.v32.core import content_hash
from app.services.loading.v321.alns_plus import run_alns_plus
from app.services.loading.v321.analyzer import (
    OrderFeatures,
    analyze_order,
    classify_failure,
)
from app.services.loading.v321.controller import (
    EVIDENCE_STOP,
    SearchBudget,
    _choose_next,
    run_adaptive_search,
)
from app.services.loading.v32.core import CandidatePool
from app.services.loading.v321.objectives import (
    OBJECTIVES,
    ObjectiveSpec,
    evaluate_candidate,
    gate_ok,
    pareto_layers,
    rank_metrics,
)
from app.services.loading.v321.space_plus import analyze_space_plus


def _small():
    return load_case("DEMO_BOOKING_C")


def _base():
    pkgs, profile, case = load_case("DEMO_BOOKING_C")
    cand, _ = solve_candidate(name="BASE", method="production_base", packages=pkgs,
                              profile=profile,
                              container_codes=list(case.container_codes))
    cand.verify(constraints_from_profile(profile), stack_trial=True)
    return pkgs, profile, case, cand


def test_objective_specs_are_explicit_and_validated():
    assert set(OBJECTIVES) == {"count_first", "volume_first",
                               "ticket_complete", "balanced"}
    assert ObjectiveSpec("volume_first").label == "体积优先"
    try:
        ObjectiveSpec("random_score")
    except ValueError:
        pass
    else:
        raise AssertionError("unknown objective must be rejected")


def test_four_leaderboards_use_same_verified_candidates():
    pkgs, profile, case, base = _base()
    metric = evaluate_candidate(base, objective="count_first",
                                expected_container_count=len(case.container_codes))
    for obj in OBJECTIVES:
        m = dict(metric, objective=obj)
        ranked = rank_metrics([m], objective=obj)
        assert ranked[0]["objective"] == obj
        assert ranked[0]["placed_count"] == base.placed_count
        assert "validator_status" in ranked[0]
        assert "evidence_gap" in ranked[0]


def test_hard_gate_eliminates_candidate_even_with_more_pieces():
    good = {"name": "safe", "objective": "count_first", "placed_count": 5,
            "placed_volume_m3": 1.0, "complete_groups": 1, "split_groups": 0,
            "fill_balance": 0.8, "containers_used": 1, "space_quality": 0.1,
            "fingerprint": "a", "eligible": True,
            "evidence_gap": True,
            "validator_status": {"hard_error_codes": [], "entry_blocked": [],
                                 "customer_error_codes": [], "evidence_codes": []}}
    bad = dict(good, name="unsafe", placed_count=9, placed_volume_m3=9.0,
               fingerprint="b", eligible=False,
               validator_status=dict(good["validator_status"],
                                     hard_error_codes=["OVERLAP"]))
    ranked = rank_metrics([bad, good], objective="count_first", eligible_only=False)
    assert ranked[0]["name"] == "safe", "hard gate must beat higher piece count"
    assert gate_ok(bad) is False


def test_pareto_front_excludes_hard_violations():
    good = {"name": "g", "objective": "balanced", "placed_count": 5,
            "placed_volume_m3": 1.0, "complete_groups": 1, "fill_balance": 0.7,
            "containers_used": 1, "space_quality": 0.1, "fingerprint": "g",
            "eligible": True, "evidence_gap": False,
            "validator_status": {"hard_error_codes": [], "entry_blocked": [],
                                 "customer_error_codes": [], "evidence_codes": []}}
    bad = dict(good, name="b", placed_count=20, placed_volume_m3=20,
               fingerprint="b", eligible=False)
    pareto_layers([good, bad])
    assert good.get("pareto_layer") == 0
    assert bad.get("pareto_layer") is None


def test_order_features_are_data_derived():
    pkgs, profile, case = _small()
    f = analyze_order(pkgs, container_codes=list(case.container_codes), profile=profile)
    assert f.package_count == len(pkgs) == 9
    assert f.total_volume_m3 > 0
    assert f.dimension_mm["length"]["max"] is not None
    assert f.container_count == 1
    assert 0 <= f.non_stackable_count <= len(pkgs)


def test_failures_carry_traceable_evidence():
    pkgs, profile, case, base = _base()
    f = analyze_order(pkgs, container_codes=list(case.container_codes), profile=profile)
    failures = classify_failure(base, f, expected_container_count=1)
    assert failures, "DEMO_BOOKING_C base has a documented evidence gap"
    for failure in failures:
        assert failure.evidence, failure.category
        for ev in failure.evidence:
            assert any(k in ev for k in ("source", "code", "cargo_id"))
    assert "I" in {x.category for x in failures}


def test_controller_base_is_unchanged_and_deterministic():
    pkgs, profile, case = _small()
    kw = dict(packages=pkgs, profile=profile,
              container_codes=list(case.container_codes),
              objective="count_first", phases=["base"],
              budget=SearchBudget(max_candidates=4, max_restarts=0,
                                  portfolio_attempts=0, alns_iterations=0,
                                  beam_enabled=False))
    a = run_adaptive_search(**kw)
    b = run_adaptive_search(**kw)
    assert a["base"]["placed_count"] == b["base"]["placed_count"] == 7
    assert a["input_fingerprint"] == b["input_fingerprint"]
    assert a["best_valid"]["fingerprint"] == b["best_valid"]["fingerprint"]


def test_sole_evidence_gap_stops_algorithmic_retries():
    pkgs, profile, case, base = _base()
    pool = CandidatePool()
    pool.items.append(base)
    features = OrderFeatures(package_count=len(pkgs), total_volume_m3=1.0,
                             total_mass_kg=1.0,
                             container_count=len(case.container_codes))
    decision = _choose_next(
        features=features, failures=[{"category": "I"}], pool=pool,
        budget=SearchBudget(), objective="count_first")
    assert decision["action"] == "stop"
    assert decision["reason"] == EVIDENCE_STOP


def test_co_occurring_evidence_gap_does_not_hide_geometric_failure():
    pkgs, profile, case, base = _base()
    pool = CandidatePool()
    pool.items.append(base)
    features = OrderFeatures(package_count=len(pkgs), total_volume_m3=1.0,
                             total_mass_kg=1.0,
                             container_count=len(case.container_codes))
    decision = _choose_next(
        features=features,
        failures=[{"category": "I"}, {"category": "C"}], pool=pool,
        budget=SearchBudget(), objective="count_first")
    assert decision["action"] == "alns_plus"


def test_timeout_never_discards_valid_result():
    pkgs, profile, case = _small()
    result = run_adaptive_search(
        packages=pkgs, profile=profile,
        container_codes=list(case.container_codes),
        objective="count_first", phases=["base"],
        budget=SearchBudget(max_candidates=1, max_restarts=0,
                            portfolio_attempts=0, beam_enabled=False),
    )
    assert result["best_valid"] is not None
    assert result["best_valid"]["eligible"] is True
    assert result["base"]["placed_count"] == result["best_valid"]["placed_count"]


def test_objective_switch_does_not_mutate_rules_or_specs():
    pkgs, profile, case = _small()
    before = content_hash(profile)
    for obj in OBJECTIVES:
        run_adaptive_search(packages=pkgs, profile=profile,
                            container_codes=list(case.container_codes),
                            objective=obj, phases=["base"],
                            budget=SearchBudget(max_restarts=0, beam_enabled=False))
    assert content_hash(profile) == before


def test_alns_failure_preserves_best_and_records_operator_metrics():
    pkgs, profile, case, base = _base()
    f = analyze_order(pkgs, container_codes=list(case.container_codes), profile=profile)
    failures = [x.to_dict() for x in classify_failure(base, f, expected_container_count=1)]
    pool, report = run_alns_plus(
        packages=pkgs, profile=profile,
        container_codes=list(case.container_codes),
        constraints=constraints_from_profile(profile), base=base,
        failures=failures, objective="count_first",
        iterations=3, time_budget_s=60,
    )
    assert any(c.name == "BASE" for c in pool.items)
    assert report["best_preserved_count"] >= base.placed_count
    assert all(c.verification is not None for c in pool.items)
    assert report["operator_metrics"]
    # DEMO_BOOKING_C has both I and C: geometric failure justifies search while the
    # evidence gap stays visible in every verdict.
    assert report["evidence_gap_short_circuit"] is False


def test_space_analysis_reports_detection_not_claim():
    pkgs, profile, case, base = _base()
    cont = base.containers[0]
    res = analyze_space_plus(cont["placements"], cont["profile"],
                             cargo_for_fit=pkgs[:2])
    assert res["module_version"] == "V3.2.1-SHADOW"
    assert res["max_continuous_empty_box_m3"] is not None
    assert res["fragment_count"]["partitions"] >= 1
    assert all(not x["loadability_claim"] for x in res["cargo_fit_candidates"])
    assert len(res["cargo_fit_candidates"]) == 2
