"""V4.7 H4 · Unified candidate pool with dedupe, Top-K and Pareto export."""
from __future__ import annotations

import hashlib
import json
from collections import Counter
from typing import Any

from experiments.solver3d.models import CandidateSolution
from .pareto import hard_legality, layered_rank, pareto_front
from app.services.rule_center.preferences import preference_cost

CANDIDATE_POOL_VERSION = "v5.2-candidate-pool-preference-1"


def candidate_id(candidate: CandidateSolution) -> str:
    raw = json.dumps(list(candidate.layout_signature()), ensure_ascii=False, default=str)
    return "HYB-" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]


class CandidatePool:
    """Collects candidates from all strategies without ever editing protected cores.

    Illegal candidates are quarantined, deduplicated layouts are collapsed, the
    original 2D best is protected from eviction, and Top-K / Pareto views are
    computed from the layered lexicographic ranking.
    """

    def __init__(self, *, top_k: int = 5,
                 priority_by_id: dict[str, int] | None = None,
                 preference_rules: list[dict[str, Any]] | None = None,
                 rows_by_id: dict[str, Any] | None = None,
                 profile: Any = None) -> None:
        self.top_k = max(1, int(top_k))
        self.priority_by_id = priority_by_id or {}
        self.preference_rules = list(preference_rules or [])
        self.rows_by_id = rows_by_id or {}
        self.profile = profile
        self._by_signature: dict[tuple[Any, ...], CandidateSolution] = {}
        self._protected: CandidateSolution | None = None
        self._protected_signature: tuple[Any, ...] | None = None
        self.rejected: list[dict[str, Any]] = []
        self.strategy_candidate_counts: dict[str, int] = {}

    @property
    def all(self) -> list[CandidateSolution]:
        return list(self._by_signature.values())

    def _rank(self, candidate: CandidateSolution) -> tuple[Any, ...]:
        return layered_rank(
            candidate, self.priority_by_id,
            preference_rules=self.preference_rules,
            rows_by_id=self.rows_by_id, profile=self.profile,
        )

    def add(self, candidate: CandidateSolution, *, strategy: str = "",
            protected: bool = False) -> dict[str, Any]:
        strategy = strategy or candidate.strategy
        self.strategy_candidate_counts[strategy] = self.strategy_candidate_counts.get(strategy, 0) + 1
        if hard_legality(candidate)[0] != 0:
            self.rejected.append({
                "candidate_id": candidate_id(candidate),
                "strategy": strategy,
                "hard_error_codes": list((candidate.validator or {}).get("hard_error_codes") or []),
                "customer_error_codes": list((candidate.validator or {}).get("customer_error_codes") or []),
                "placed_count": candidate.placed_count,
                "display_status": "VALIDATOR_REJECTED",
            })
            return {"accepted": False, "quarantined": True, "duplicate": False}
        sig = candidate.layout_signature()
        duplicate = sig in self._by_signature
        if duplicate:
            existing = self._by_signature[sig]
            if self._rank(candidate) < self._rank(existing):
                self._by_signature[sig] = candidate
            # Keep the protected baseline pointing at a live pool member even
            # when an identical layout is replaced by a better-ranked verdict.
            if protected or sig == self._protected_signature:
                self._protected_signature = sig
                self._protected = self._by_signature[sig]
            return {"accepted": True, "quarantined": False, "duplicate": True}
        self._by_signature[sig] = candidate
        if protected:
            self._protected_signature = sig
            self._protected = candidate
        return {"accepted": True, "quarantined": False, "duplicate": False}

    def ranked(self) -> list[CandidateSolution]:
        return sorted(self.all, key=self._rank)

    def top_k_candidates(self) -> list[CandidateSolution]:
        ranked = self.ranked()
        out = ranked[:self.top_k]
        if self._protected_signature is not None:
            live = self._by_signature.get(self._protected_signature)
            if live is not None:
                self._protected = live
                if live not in out:
                    out = out[:max(0, self.top_k - 1)] + [live]
        # Never emit the same layout twice in Top-K.
        seen: set[tuple[Any, ...]] = set()
        unique: list[CandidateSolution] = []
        for c in out:
            sig = c.layout_signature()
            if sig not in seen:
                seen.add(sig)
                unique.append(c)
        return unique

    def pareto(self) -> list[CandidateSolution]:
        return pareto_front(
            self.all, priority_by_id=self.priority_by_id,
            preference_rules=self.preference_rules,
            rows_by_id=self.rows_by_id, profile=self.profile,
        )

    def to_dict(self, *, include_placements: bool = False) -> dict[str, Any]:
        def row(c: CandidateSolution) -> dict[str, Any]:
            d = c.to_dict(include_placements=include_placements)
            d["candidate_id"] = candidate_id(c)
            d["rank"] = list(map(list, self._rank(c)[:4]))
            d["protected_2d_baseline"] = (c is self._protected)
            if self.preference_rules:
                p_cost, p_details = preference_cost(
                    c, self.preference_rules, self.rows_by_id, self.profile)
                d["preference_cost"] = p_cost
                d["preference_details"] = p_details
            v = c.validator or {}
            meta = c.search_meta or {}
            d["feasibility_tier"] = (
                "DELIVERABLE" if v.get("delivery_eligible") is True
                else "LOCALLY_FEASIBLE" if hard_legality(c)[0] == 0
                else "ILLEGAL"
            )
            # Candidate contract: provenance, input/evidence fingerprints,
            # algorithm parameters, seed, budget and layout fingerprint.
            d["candidate_provenance"] = {
                "algorithm": c.strategy,
                "order_variant": c.order_variant,
                "seed": c.seed,
                "input_rows_fingerprint": meta.get("input_rows_fingerprint"),
                "constraints_fingerprint": meta.get("constraints_fingerprint"),
                "algorithm_params": meta.get("algorithm_params"),
                "budget_s": meta.get("budget_s"),
                "layout_fingerprint": meta.get("layout_fingerprint") or candidate_id(c),
                "unplaced_reason_distribution": dict(Counter(
                    str(u.get("code") or u.get("reason") or "UNPLACED")
                    for u in (c.unplaced or []))),
                "validator_status": v.get("status"),
                "delivery_eligible": v.get("delivery_eligible"),
                "business_evidence_status": meta.get("business_evidence_status"),
                "stack_policy": meta.get("stack_policy"),
            }
            return d

        return {
            "pool_version": CANDIDATE_POOL_VERSION,
            "legal_unique_count": len(self.all),
            "rejected_count": len(self.rejected),
            "strategy_candidate_counts": dict(self.strategy_candidate_counts),
            "protected_2d_baseline_id": candidate_id(self._protected) if self._protected else None,
            "top_k": [row(c) for c in self.top_k_candidates()],
            "pareto_front": [row(c) for c in self.pareto()],
            "rejected": list(self.rejected),
        }
