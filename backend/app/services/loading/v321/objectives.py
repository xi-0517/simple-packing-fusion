"""V3.2.1 Phase 1 — unified multi-objective candidate evaluation.

Contract (task book section 4):
- Four business objectives are supported explicitly.  The system NEVER picks
  one on behalf of the caller.
- Constraint priority is strictly layered: physical safety > customer rules >
  business hard requirements > objective function > space quality/efficiency.
  Evidence gaps (CONDITIONAL / STACK_DATA_MISSING) are reported verbatim and
  are never traded away by a scoring function.
- No weighted total score is used.  ``balanced`` uses Pareto non-domination;
  the other objectives use lexicographic layer keys.

This module only reads V3.2 Candidate objects.  It does not solve, verify or
mutate anything.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass
from typing import Any, Iterable

from ..v32.core import Candidate

OBJECTIVES: tuple[str, ...] = (
    "count_first",
    "volume_first",
    "ticket_complete",
    "balanced",
)

OBJECTIVE_SPECS: dict[str, dict[str, str]] = {
    "count_first": {
        "label": "件数优先",
        "applicable": "客户要求尽可能保证每件货物装入",
        "primary": "最大化装入件数",
        "secondary": "件数相同时优化空间利用率",
        "regression_case": "DEMO2026001",
    },
    "volume_first": {
        "label": "体积优先",
        "applicable": "以提高实际装载体积为主要业务目标",
        "primary": "最大化成功装入货物的总体积",
        "secondary": "同时显示件数并明确列出未装货物",
        "regression_case": "DEMO1113",
    },
    "ticket_complete": {
        "label": "整票完整优先",
        "applicable": "客户要求尽可能避免同一票货物被拆分出运",
        "primary": "最大化完整装入的货物组数量",
        "secondary": "最小化被拆分的票数；不得增加未经授权柜位",
        "regression_case": "DEMO_ORDER_C",
    },
    "balanced": {
        "label": "多目标均衡",
        "applicable": "需要兼顾件数/体积/完整性/空间质量",
        "primary": "Pareto 非支配分层，不使用加权总分",
        "secondary": "同层用确定性指纹打破平局",
        "regression_case": "D1119",
    },
}


@dataclass(frozen=True)
class ObjectiveSpec:
    """Validated business objective selection."""

    name: str

    def __post_init__(self) -> None:
        if self.name not in OBJECTIVES:
            raise ValueError(
                f"unknown objective {self.name!r}; allowed={list(OBJECTIVES)}"
            )

    @property
    def label(self) -> str:
        return OBJECTIVE_SPECS[self.name]["label"]

    def describe(self) -> dict[str, str]:
        return {"objective": self.name, **OBJECTIVE_SPECS[self.name]}


# ---------------------------------------------------------------------------
# Group identity — "ticket" completeness is data-derived, never guessed
# ---------------------------------------------------------------------------
def group_of(package: Any) -> str:
    """Ticket / group identity for one cargo line.

    Priority: explicit case_id -> source_refs ticket prefix -> cargo_id prefix.
    Falls back to the full cargo_id (each line is then its own group), which is
    conservative: it never claims completeness without a data basis.
    """
    case_id = getattr(package, "case_id", None)
    if case_id:
        return f"case:{case_id}"
    refs = getattr(package, "source_refs", None) or []
    for ref in refs:
        if isinstance(ref, dict):
            ticket = ref.get("case_id") or ref.get("ticket") or ref.get("bill_no")
            if ticket:
                return f"ticket:{ticket}"
        elif isinstance(ref, str) and ref.strip():
            return f"ref:{ref.strip()}"
    cid = str(getattr(package, "cargo_id", "") or "")
    prefix = cid.split("-")[0] if "-" in cid else cid
    return f"prefix:{prefix}" if prefix else "unknown"


def _container_volume(profile: Any) -> float:
    if isinstance(profile, dict):
        keys = ("internal_length_mm", "internal_width_mm", "internal_height_mm")
        vals = [profile.get(k) or 0 for k in keys]
    else:
        keys = ("internal_length_mm", "internal_width_mm", "internal_height_mm")
        vals = [getattr(profile, k, 0) or 0 for k in keys]
    return float(vals[0]) * float(vals[1]) * float(vals[2]) / 1e9


# ---------------------------------------------------------------------------
# Candidate metrics — every candidate exposes the same full report
# ---------------------------------------------------------------------------
def evaluate_candidate(
    candidate: Candidate,
    *,
    objective: str,
    expected_container_count: int,
    space_quality: float | None = None,
) -> dict[str, Any]:
    """Produce the complete, objective-labelled metric report for one candidate.

    Hard gates are reported, not hidden: a candidate that violates them stays
    in the leaderboard with ``eligible=False`` and the exact failing codes.
    """
    ObjectiveSpec(objective)
    v = candidate.verification
    if v is None:
        raise RuntimeError("candidate must be verified before evaluation")

    used = len(candidate.containers)
    per_container: list[dict[str, Any]] = []
    for c in candidate.containers:
        vol = _container_volume(c.get("profile"))
        used_vol = round(sum(p.length_mm * p.width_mm * p.height_mm
                             for p in c.get("placements") or []) / 1e9, 4)
        per_container.append({
            "label": c.get("label"),
            "placed_count": len(c.get("placements") or []),
            "unplaced_count": len(c.get("unplaced") or []),
            "placed_volume_m3": used_vol,
            "fill_ratio": round(used_vol / vol, 4) if vol > 0 else None,
        })
    fills = [pc["fill_ratio"] for pc in per_container if pc["fill_ratio"] is not None]

    placed_ids = set(candidate.placed_ids)
    groups: dict[str, dict[str, int]] = {}
    for pkg in candidate.packages:
        g = group_of(pkg)
        rec = groups.setdefault(g, {"total": 0, "placed": 0})
        rec["total"] += 1
        if pkg.cargo_id in placed_ids:
            rec["placed"] += 1
    complete_groups = sum(1 for r in groups.values() if r["total"] > 0
                          and r["placed"] == r["total"])
    split_groups = sum(1 for r in groups.values() if 0 < r["placed"] < r["total"])

    violations: list[str] = []
    if v.hard_error_codes or v.entry_blocked:
        violations.append("PHYSICAL_HARD_FAILED")
    if v.customer_error_codes:
        violations.append("CUSTOMER_RULE_FAILED")
    if used > expected_container_count:
        violations.append("CONTAINER_COUNT_EXCEEDED")

    metric = {
        "name": candidate.name,
        "method": candidate.method,
        "objective": objective,
        "objective_label": OBJECTIVE_SPECS[objective]["label"],
        "placed_count": candidate.placed_count,
        "unplaced_count": candidate.total_count - candidate.placed_count,
        "placed_volume_m3": candidate.placed_volume_m3,
        "unplaced_volume_m3": round(candidate.total_volume_m3
                                    - candidate.placed_volume_m3, 4),
        "containers_used": used,
        "containers_allowed": expected_container_count,
        "total_gross_mass_kg": candidate.total_mass_kg,
        "per_container": per_container,
        "fill_balance": round(1.0 - statistics.pstdev(fills), 4) if len(fills) > 1 else 1.0,
        "complete_groups": complete_groups,
        "split_groups": split_groups,
        "group_count": len(groups),
        "space_quality": round(space_quality if space_quality is not None
                               else candidate.space_quality, 4),
        "validator_status": {
            "geometry_valid": v.geometry_valid,
            "physical_safety_ok": v.physical_safety_ok,
            "customer_rules_ok": v.customer_rules_ok,
            "evidence_sufficient": v.evidence_sufficient,
            "delivery_eligible": v.delivery_eligible,
            "hard_error_codes": list(v.hard_error_codes),
            "customer_error_codes": list(v.customer_error_codes),
            "evidence_codes": list(v.evidence_codes),
            "warning_codes": list(v.warning_codes),
            "entry_blocked": list(v.entry_blocked),
        },
        # EVIDENCE_GAP is a separate flag.  It never becomes a hard violation
        # and never turns CONDITIONAL into PASS.
        "evidence_gap": bool(v.evidence_codes) or (not v.evidence_sufficient),
        "eligible": not violations,
        "violations": violations,
        "elapsed_seconds": round(candidate.elapsed_seconds, 4),
        "fingerprint": candidate.fingerprint or candidate.layout_signature(),
        "config": dict(candidate.config),
    }
    return metric


def gate_ok(metric: dict[str, Any]) -> bool:
    """Only physical + customer + business hard gates decide eligibility."""
    return bool(metric["eligible"])


# ---------------------------------------------------------------------------
# Ranking
# ---------------------------------------------------------------------------
def rank_key(metric: dict[str, Any]) -> tuple:
    """Layered key: gates -> evidence -> objective -> space -> determinism.

    Evidence sits above objective layers on purpose: an evidence gap can never
    be compensated by loading more pieces, but it is still reported as a gap
    rather than silently deleting the candidate.
    """
    v = metric["validator_status"]
    return (
        0 if metric["eligible"] else 1,
        len(v["hard_error_codes"]) + len(v["entry_blocked"]),
        len(v["customer_error_codes"]),
        1 if metric["evidence_gap"] else 0,
        len(v["evidence_codes"]),
        _objective_key(metric),
        -metric["space_quality"],
        metric["fingerprint"],
    )


def _objective_key(metric: dict[str, Any]) -> tuple:
    obj = metric["objective"]
    if obj == "count_first":
        return (-metric["placed_count"], -metric["placed_volume_m3"],
                -metric["complete_groups"], metric["containers_used"])
    if obj == "volume_first":
        return (-metric["placed_volume_m3"], -metric["placed_count"],
                metric["unplaced_count"], metric["containers_used"])
    if obj == "ticket_complete":
        return (-metric["complete_groups"], metric["split_groups"],
                -metric["placed_count"], -metric["placed_volume_m3"],
                metric["containers_used"])
    # balanced: Pareto layer first, then deterministic secondary ordering.
    return (metric.get("pareto_layer", 0), -metric["placed_count"],
            -metric["placed_volume_m3"], -metric["complete_groups"],
            -metric["fill_balance"], metric["containers_used"])


def pareto_layers(metrics: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Annotate Pareto layers on ELIGIBLE candidates only.

    Objectives: maximise placed_count, placed_volume, complete_groups,
    fill_balance; minimise containers_used.  No normalisation or weighting is
    applied — a candidate is dominated only if it is no worse on every axis and
    strictly better on at least one.
    """

    def axes(m: dict[str, Any]) -> tuple[float, ...]:
        return (m["placed_count"], m["placed_volume_m3"], m["complete_groups"],
                m["fill_balance"], -m["containers_used"])

    def dominates(a: dict[str, Any], b: dict[str, Any]) -> bool:
        av, bv = axes(a), axes(b)
        return all(x >= y for x, y in zip(av, bv)) and any(x > y for x, y in zip(av, bv))

    eligible = [m for m in metrics if gate_ok(m)]
    remaining = list(eligible)
    layer = 0
    while remaining:
        front = [m for m in remaining
                 if not any(dominates(o, m) for o in remaining
                            if o["fingerprint"] != m["fingerprint"]
                            or o["name"] != m["name"])]
        front_names = {(m["fingerprint"], m["name"]) for m in front}
        for m in front:
            m["pareto_layer"] = layer
        remaining = [m for m in remaining
                     if (m["fingerprint"], m["name"]) not in front_names]
        layer += 1
    for m in metrics:
        if not gate_ok(m):
            m["pareto_layer"] = None
    return metrics


def rank_metrics(
    metrics: Iterable[dict[str, Any]],
    *,
    objective: str,
    eligible_only: bool = True,
) -> list[dict[str, Any]]:
    """Return ranked metric reports.  Pareto layers are attached in-place."""
    ObjectiveSpec(objective)
    items = list(metrics)
    pareto_layers(items)
    pool = [m for m in items if gate_ok(m)] if eligible_only else items
    return sorted(pool, key=rank_key)


def compare_objectives(
    metrics: Iterable[dict[str, Any]],
    expected_container_count: int,
) -> dict[str, Any]:
    """Build all four objective leaderboards from the same verified candidates.

    A candidate that fails a hard gate never appears in any objective ranking.
    """
    items = [dict(m) for m in metrics]
    for m in items:
        m["objective"] = m.get("objective", "balanced")
    boards: dict[str, Any] = {}
    for obj in OBJECTIVES:
        for m in items:
            m["objective"] = obj
        ranked = rank_metrics(items, objective=obj)
        boards[obj] = {
            "spec": ObjectiveSpec(obj).describe(),
            "winner": ranked[0]["name"] if ranked else None,
            "ranking": [m["name"] for m in ranked],
        }
    pareto_metrics = rank_metrics(items, objective="balanced")
    boards["pareto_front"] = {
        "layer_0": [m["name"] for m in pareto_metrics
                    if m.get("pareto_layer") == 0],
        "all_layers": [{"name": m["name"], "layer": m.get("pareto_layer")}
                       for m in pareto_metrics],
    }
    return {"expected_container_count": expected_container_count,
            "candidate_count": len(items), "leaderboards": boards}
