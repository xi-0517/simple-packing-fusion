"""V1.0 算法融合与突破专项 · additive tests (no protected-core changes)."""
from __future__ import annotations

import random
import time

from app.services.loading.container_specs import get_profile
from experiments.hybrid.candidate_pool import CandidatePool, candidate_id
from experiments.hybrid.datasets import build_dataset
from experiments.hybrid.lns import (
    FUSION_VERSION, _add_lns_stat_fields, _box_for, build_seed_pool,
    cargo_rows_fingerprint, exact_blocker_destroy, layout_fingerprint,
    two_d_local_repair,
)
from experiments.hybrid.operators import OperatorStats, _rebuild_state
from experiments.hybrid.orchestrator import STRATEGIES, solve_hybrid
from experiments.hybrid.pareto import hard_legality, layered_rank, pareto_front
from experiments.hybrid.shared_validation import (
    build_shared_constraints, constraints_fingerprint, evaluate_candidate,
    make_shared_validator,
)
from experiments.solver3d.models import CandidateSolution


def _pose_map(cand):
    return {p.cargo_id: (round(p.x, 1), round(p.y, 1), round(p.z, 1), p.rotated)
            for p in cand.placements}


def test_fusion_strategy_registered_and_candidate_contract():
    assert "hybrid_lns" in STRATEGIES
    ds = build_dataset("mixed_light")
    res = solve_hybrid(ds["packages"], container_code=ds["container_code"],
                       strategy="hybrid_lns", budget_s=1.0, seed=1, top_k=5)
    assert res["is_authoritative_plan"] is False
    meta = res["fusion_meta"] or {}
    assert meta["fusion_version"] == FUSION_VERSION
    assert len(meta["input_rows_fingerprint"]) == 16
    assert meta["constraints_fingerprint"] == res["validator_identity"]["constraints_fingerprint"]
    assert meta["budget_s"] == 1.0
    pool = res["candidate_pool"]
    assert pool["protected_2d_baseline_id"] is not None
    assert len({c["candidate_id"] for c in pool["top_k"]}) == len(pool["top_k"])
    for row in pool["top_k"]:
        prov = row["candidate_provenance"]
        assert prov["input_rows_fingerprint"] == meta["input_rows_fingerprint"]
        assert prov["constraints_fingerprint"] == meta["constraints_fingerprint"]
        assert prov["budget_s"] == 1.0
        assert isinstance(prov["unplaced_reason_distribution"], dict)
        assert row["feasibility_tier"] in ("DELIVERABLE", "LOCALLY_FEASIBLE", "ILLEGAL")


def test_exact_blocker_and_2d_repair_change_real_layout_without_identity_loss():
    ds = build_dataset("floor_tight")
    rows = ds["packages"]
    cons = build_shared_constraints(None, {})
    vf = make_shared_validator(cons)
    profile = get_profile(ds["container_code"])
    states, cands = build_seed_pool(rows, profile, ds["container_code"], cons, vf,
                                    budget_s=1.0, variants=1, seed=1)
    st = states[0]
    cfg_arg = dict(strategy="ems", seed=1, time_limit_s=3.0, max_nodes=0)
    from experiments.hybrid.shared_validation import build_search_config
    cfg = build_search_config(cons, **cfg_arg)
    state = _rebuild_state(st.placements, st.boxes, profile, cfg, "hybrid_destroy_repair")
    stats = OperatorStats()
    _add_lns_stat_fields(stats)
    kept, removed = exact_blocker_destroy(
        state.placements, list(st.unplaced), st.boxes, profile, cfg,
        "hybrid_destroy_repair", random.Random(1), 10, stats, deterministic=True)
    assert removed, "a challenge dataset must expose exact blockers"
    from experiments.hybrid.lns import _release_movers, select_move_neighbours
    moved_pls = select_move_neighbours(
        kept, st.boxes, profile,
        [p for p in state.placements if p.cargo_id in {b.cargo_id for b in removed}])
    from experiments.hybrid.operators import _apply_removal
    kept, _ = _apply_removal(kept, {p.cargo_id for p in moved_pls})
    rebuilt = _rebuild_state(kept, st.boxes, profile, cfg, "hybrid_destroy_repair")
    to_insert = ([_box_for(p, st.boxes) for p in removed]
                 + [_box_for(p, st.boxes) for p in moved_pls]
                 + [st.boxes[str(u["cargo_id"])] for u in st.unplaced])
    unplaced, used_2d = two_d_local_repair(
        rebuilt, st.boxes, to_insert, profile, cfg, stats, time.perf_counter() + 3.0, seed=1)
    assert used_2d is True, "2D MaxRects re-layout must be actually applied"
    before = _pose_map(st.baseline_candidate)
    after = _pose_map(rebuilt)
    moved = [cid for cid, pose in before.items()
             if cid in after and after[cid] != pose]
    assert moved, f"Destroy & Repair must move existing seeded cargo; moved={moved}"
    allowed = set(before) | {str(u["cargo_id"]) for u in st.unplaced}
    assert set(after) <= allowed, "no synthetic cargo identities may appear"
    assert stats.two_d_proposals > 0 and stats.two_d_accepted > 0
    cand = CandidateSolution("hybrid_destroy_repair", 1, "v50", list(rebuilt.placements),
                             unplaced, 0.0, stats.nodes, stats.anchors_generated)
    evaluate_candidate(cand, st.packages, profile, vf)
    assert hard_legality(cand)[0] == 0, "authoritative Validator must accept the repaired layout"
    assert "ORIENTATION_MISMATCH" not in (cand.validator.get("hard_error_codes") or [])
    assert "OVERLAP" not in (cand.validator.get("hard_error_codes") or [])


def test_pareto_and_topk_protect_baseline_with_real_candidates():
    ds = build_dataset("mixed_light")
    res = solve_hybrid(ds["packages"], container_code=ds["container_code"],
                       strategy="hybrid_lns", budget_s=1.5, seed=2, top_k=4)
    pool = res["candidate_pool"]
    ranked = pool["top_k"]
    assert len({r["candidate_id"] for r in ranked}) == len(ranked)
    assert pool["protected_2d_baseline_id"] in {r["candidate_id"] for r in ranked}
    assert all(r["feasibility_tier"] != "ILLEGAL" for r in ranked)
    front = pool["pareto_front"]
    assert front and all(r["feasibility_tier"] != "ILLEGAL" for r in front)


def test_fairness_fingerprints_identical_for_all_strategies():
    ds = build_dataset("floor_tight")
    cons = build_shared_constraints(None, {})
    fp = constraints_fingerprint(cons)
    rows_fp = cargo_rows_fingerprint(ds["packages"])
    seen = {}
    for st in STRATEGIES:
        res = solve_hybrid(ds["packages"], container_code=ds["container_code"],
                           strategy=st, budget_s=0.8, seed=1)
        top = (res["candidate_pool"].get("top_k") or [{}])[0]
        seen[st] = (res["validator_identity"]["constraints_fingerprint"],
                    (top.get("candidate_provenance") or {}).get("input_rows_fingerprint"),
                    res["package_count"])
    assert all(v[0] == fp for v in seen.values())
    assert all(v[1] == rows_fp or v[1] is None for v in seen.values())
    assert all(v[2] == len(ds["packages"]) for v in seen.values())
