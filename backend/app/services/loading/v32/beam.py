"""Phase 3 — Beam Search over constructive search configurations.

State = (package priority ordering stack, seed allocation).  The transition
applies the existing production constructive solver to a state; scoring uses
the independent Validator through CandidatePool.  This is deliberately a BEAM
over search configurations, NOT a new geometric placement engine — the
production solver remains the only coordinate producer.

Beam Width / depth / budget are explicit.  Duplicate layouts are deduped by
fingerprint at every level.  Best-so-far is preserved across all levels.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Callable

from ..manifest import CargoPackage
from .adapter import solve_candidate
from .core import Candidate, CandidatePool, content_hash
from .portfolio import ORDER_STRATEGIES, RANDOM_STRATEGY, _randomized_key


@dataclass(frozen=True)
class BeamState:
    depth: int
    strategies: tuple[str, ...]       # ordered preference stack
    seed: int
    signature: str = ""

    def describe(self) -> dict[str, Any]:
        return {"depth": self.depth, "strategies": list(self.strategies),
                "seed": self.seed, "signature": self.signature}


def _compose_key(strategies: tuple[str, ...], seed: int) -> Callable | None:
    """Compose multiple ordering keys lexicographically (priority stack)."""
    keys = []
    for s in strategies:
        if s == RANDOM_STRATEGY:
            keys.append(_randomized_key(seed))
        elif s in ORDER_STRATEGIES:
            keys.append(ORDER_STRATEGIES[s])
    if not keys:
        return None

    def composed(p: CargoPackage) -> tuple:
        out: list[Any] = []
        for k in keys:
            v = k(p)
            out.extend(v if isinstance(v, tuple) else (v,))
        return tuple(out)

    return composed


def _evaluate_state(
    state: BeamState,
    *,
    packages: list[CargoPackage],
    profile: dict[str, Any],
    container_codes: list[str],
    constraints: dict[str, Any],
    pool: CandidatePool,
    rows: list[dict] | None,
    slots: list | None,
    weight_audit: dict | None,
) -> Candidate | None:
    order_key = _compose_key(state.strategies, state.seed)
    slot_seeds = [state.seed + i for i in range(len(container_codes))]
    cand, _ = solve_candidate(
        name=f"P3::beam/d{state.depth}/{'+'.join(state.strategies) or 'base'}/{state.seed}",
        method="beam_search",
        packages=packages, profile=profile,
        container_codes=container_codes, slots=slots, rows=rows,
        weight_audit=weight_audit,
        search_seeds=slot_seeds, order_key=order_key,
        config={"depth": state.depth, "strategies": list(state.strategies),
                "seed": state.seed, "beam_width": None},
        trace=[{"type": "beam_node", "state": state.describe()}],
    )
    pool.add(cand, constraints=constraints, stack_trial=True)
    return cand


def run_beam(
    *,
    packages: list[CargoPackage],
    profile: dict[str, Any],
    container_codes: list[str],
    constraints: dict[str, Any],
    beam_width: int = 3,
    max_depth: int = 2,
    time_budget_s: float = 240.0,
    seed_pool: tuple[int, ...] = (20261103, 20269022),
    rows: list[dict] | None = None,
    slots: list | None = None,
    weight_audit: dict | None = None,
) -> tuple[CandidatePool, dict[str, Any]]:
    """Bounded beam over ordering-priority stacks, deduped at every level."""
    pool = CandidatePool()
    started = time.perf_counter()
    frontier = [BeamState(0, (), s) for s in seed_pool[:beam_width]]
    levels: list[dict[str, Any]] = []
    seen_signatures: set[str] = set()
    node_count = 0
    expansion_strategies = tuple(list(ORDER_STRATEGIES) + [RANDOM_STRATEGY])

    # Evaluate depth-0 roots (base ordering, seed only) — identical to a plain
    # Multi-Start attempt, so the comparison against P1 is apples-to-apples.
    scored_roots: list[tuple[tuple, BeamState]] = []
    for root in frontier:
        cand = _evaluate_state(root, packages=packages, profile=profile,
                               container_codes=container_codes,
                               constraints=constraints, pool=pool, rows=rows,
                               slots=slots, weight_audit=weight_audit)
        node_count += 1
        if cand:
            seen_signatures.add(cand.fingerprint)
            scored_roots.append((cand.rank_key(), root))
    scored_roots.sort(key=lambda x: x[0])
    frontier = [st for _, st in scored_roots]

    for depth in range(1, max_depth + 1):
        candidates_for_level: list[tuple[Candidate, BeamState]] = []
        for parent in frontier:
            for strategy in expansion_strategies:
                if (time.perf_counter() - started) >= time_budget_s:
                    break
                if strategy in parent.strategies:
                    continue
                child = BeamState(depth=depth,
                                  strategies=parent.strategies + (strategy,),
                                  seed=parent.seed)
                cand = _evaluate_state(child, packages=packages, profile=profile,
                                       container_codes=container_codes,
                                       constraints=constraints, pool=pool, rows=rows,
                                       slots=slots, weight_audit=weight_audit)
                node_count += 1
                if cand is None:
                    continue
                if cand.fingerprint in seen_signatures:
                    continue
                seen_signatures.add(cand.fingerprint)
                candidates_for_level.append((cand, child))
        if not candidates_for_level:
            break
        candidates_for_level.sort(key=lambda pair: pair[0].rank_key())
        kept = candidates_for_level[:beam_width]
        frontier = [st for _, st in kept]
        levels.append({
            "depth": depth,
            "expanded": len(candidates_for_level),
            "kept": len(kept),
            "beam": [s.describe() for s in frontier],
            "best_placed": kept[0][0].placed_count,
        })
    elapsed = time.perf_counter() - started
    return pool, {
        "phase": "P3_BEAM_SEARCH",
        "beam_width": beam_width,
        "max_depth": max_depth,
        "seed_pool": list(seed_pool),
        "levels": levels,
        "node_count": node_count,
        "distinct_layouts": len(seen_signatures),
        "elapsed_seconds": round(elapsed, 3),
        "budget": {"time_budget_s": time_budget_s},
        "budget_exhausted": elapsed >= time_budget_s,
        "dedup_method": "layout_signature_sha256",
        "pool_summary": pool.summary(),
        "input_fingerprint": content_hash({
            "packages": sorted(p.cargo_id for p in packages),
            "containers": container_codes, "beam_width": beam_width,
            "max_depth": max_depth, "seed_pool": list(seed_pool),
        }),
    }
