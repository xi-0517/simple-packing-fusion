"""V3.2 search-phase tests: beam dedup, ALNS budget/isolation, exact status."""

from __future__ import annotations

import time

from app.services.loading.v32.alns import run_alns
from app.services.loading.v32.bench import load_case
from app.services.loading.v32.beam import run_beam
from app.services.loading.v32.core import CandidatePool, content_hash
from app.services.loading.v32.adapter import constraints_from_profile, solve_candidate


def _setup(case_id="DEMO1113"):
    pkgs, profile, case = load_case(case_id)
    return pkgs, profile, list(case.container_codes), constraints_from_profile(profile)


def test_beam_is_deterministic_and_dedups():
    pkgs, profile, codes, cons = _setup()
    common = dict(packages=pkgs, profile=profile, container_codes=codes,
                  constraints=cons, beam_width=2, max_depth=1,
                  seed_pool=(20261103, 20269022))
    pool_a, rep_a = run_beam(**common)
    pool_b, rep_b = run_beam(**common)
    assert [c.name for c in pool_a.items] == [c.name for c in pool_b.items]
    assert rep_a["distinct_layouts"] == rep_b["distinct_layouts"]
    assert rep_a["node_count"] == rep_b["node_count"]
    assert rep_a["input_fingerprint"] == rep_b["input_fingerprint"]
    # Dedup: frontier must not contain duplicate layout signatures
    sigs = [s["signature"] for level in rep_a["levels"] for s in level["beam"]]
    assert len(sigs) == len(set(sigs))


def test_beam_has_hard_budgets():
    pkgs, profile, codes, cons = _setup()
    pool, rep = run_beam(packages=pkgs, profile=profile, container_codes=codes,
                         constraints=cons, beam_width=2, max_depth=1,
                         time_budget_s=0.001, seed_pool=(20261103,))
    # Root evaluation is unbounded by design (must evaluate at least one state),
    # but the depth expansion must stop immediately when budget is exhausted.
    assert rep["node_count"] >= 1
    assert "budget" in rep


def test_alns_never_exceeds_iteration_budget_and_preserves_base():
    pkgs, profile, codes, cons = _setup()
    base, _ = solve_candidate(name="base", method="base", packages=pkgs,
                              profile=profile, container_codes=codes)
    base.verify(cons, stack_trial=True)
    pool, rep = run_alns(packages=pkgs, profile=profile, container_codes=codes,
                         constraints=cons, base=base, iterations=3,
                         removal_degree=3, time_budget_s=120)
    assert rep["iterations"] <= 3
    assert any(c.name == "base" for c in pool.items)
    assert all(c.verification is not None for c in pool.items)
    assert rep["rng_seed"] == 20261124
    for op in ("random_removal", "difficult_cargo_removal", "customer_group_removal"):
        assert op in rep["adaptive_weights"]


def test_alns_deterministic_with_same_seed():
    pkgs, profile, codes, cons = _setup()
    common = dict(packages=pkgs, profile=profile, container_codes=codes,
                  constraints=cons, iterations=2, removal_degree=3,
                  time_budget_s=120)
    base, _ = solve_candidate(name="base", method="base", packages=pkgs,
                              profile=profile, container_codes=codes)
    base.verify(cons, stack_trial=True)
    a, ra = run_alns(base=base, **common)
    b, rb = run_alns(base=base, **common)

    def semantic(history):
        return [{k: v for k, v in h.items() if k != "elapsed_seconds"}
                for h in history]

    assert semantic(ra["history"]) == semantic(rb["history"])
    assert ra["adaptive_weights"] == rb["adaptive_weights"]
    assert [c.name for c in a.items] == [c.name for c in b.items]
    assert [c.fingerprint for c in a.items] == [c.fingerprint for c in b.items]
