"""V3.2.1 Phase 2 — order feature extraction and evidence-backed failure taxonomy.

Every feature is computed from actual cargo fields.  Every failure category is
backed by a concrete cargo_id / container label and a Validator, Solver or
space-analysis record.  No subjective guess is allowed to become a feature.

Heuristic thresholds used for classification are declared in HEURISTICS and
are reported as RESEARCH thresholds, never as confirmed business tolerances.
"""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field
from typing import Any, Iterable

from ..manifest import CargoPackage
from ..v32.core import Candidate

FAILURE_CATEGORIES: dict[str, str] = {
    "A": "底层空间不足",
    "B": "连续空间被切碎",
    "C": "不可堆叠货物无法落位",
    "D": "搜索顺序不合理",
    "E": "客户叠放规则限制",
    "F": "重量或承压限制",
    "G": "多柜分配不合理",
    "H": "搜索预算耗尽",
    "I": "源数据或证据不足",
}

# RESEARCH thresholds only — documented, configurable, never a business rule.
HEURISTICS: dict[str, float] = {
    "fragmentation_high": 0.55,
    "fill_imbalance_high": 0.20,
    "order_sensitive_min_pieces": 1,
    "large_footprint_ratio": 0.30,   # cargo footprint / container floor area
}

_WEIGHT_CODES = frozenset({
    "TOP_LOAD_EXCEEDED", "PAYLOAD_EXCEEDED", "FLOOR_LOAD_EXCEEDED",
    "LOCAL_FLOOR_LOAD_EXCEEDED", "STACK_HEIGHT_LIMIT_EXCEEDED",
    "MASS_INVERSION", "MISSING_MASS", "NET_ONLY_WEIGHT",
    "WEIGHT_BASIS_UNVERIFIED", "ESTIMATED_WEIGHT",
})


def _stats(values: Iterable[float]) -> dict[str, float | None]:
    vals = [float(v) for v in values if v is not None]
    if not vals:
        return {"min": None, "max": None, "mean": None, "pstdev": 0.0}
    return {
        "min": round(min(vals), 2),
        "max": round(max(vals), 2),
        "mean": round(statistics.fmean(vals), 2),
        "pstdev": round(statistics.pstdev(vals), 2) if len(vals) > 1 else 0.0,
    }


def _container_dims(profile: Any) -> dict[str, float]:
    if isinstance(profile, dict):
        get = lambda k: float(profile.get(k) or 0)
    else:
        get = lambda k: float(getattr(profile, k, 0) or 0)
    return {
        "L": get("internal_length_mm"),
        "W": get("internal_width_mm"),
        "H": get("internal_height_mm"),
        "door_w": get("door_width_mm"),
        "door_h": get("door_height_mm"),
    }


@dataclass
class OrderFeatures:
    """Measured order characteristics, all derived from real cargo fields."""

    package_count: int
    total_volume_m3: float
    total_mass_kg: float
    container_count: int
    dimension_mm: dict[str, dict[str, float | None]] = field(default_factory=dict)
    footprint_mm2: dict[str, float | None] = field(default_factory=dict)
    mass_kg: dict[str, float | None] = field(default_factory=dict)
    non_stackable_count: int = 0
    fragile_count: int = 0
    no_rotation_count: int = 0
    special_cargo_count: int = 0
    rule_constraint_count: int = 0
    rule_complexity: int = 0
    container_fit: dict[str, Any] = field(default_factory=dict)
    similar_history: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "package_count": self.package_count,
            "total_volume_m3": self.total_volume_m3,
            "total_mass_kg": self.total_mass_kg,
            "container_count": self.container_count,
            "dimension_mm": self.dimension_mm,
            "footprint_mm2": self.footprint_mm2,
            "mass_kg": self.mass_kg,
            "non_stackable_count": self.non_stackable_count,
            "fragile_count": self.fragile_count,
            "no_rotation_count": self.no_rotation_count,
            "special_cargo_count": self.special_cargo_count,
            "rule_constraint_count": self.rule_constraint_count,
            "rule_complexity": self.rule_complexity,
            "container_fit": self.container_fit,
            "similar_history": self.similar_history,
        }


def analyze_order(
    packages: list[CargoPackage],
    *,
    container_codes: list[str],
    profile: Any,
    history: list[dict[str, Any]] | None = None,
) -> OrderFeatures:
    """Extract measurable order features.  ``history`` is read-only context."""
    dims = _container_dims(profile)
    lengths = [p.length_mm or 0 for p in packages]
    widths = [p.width_mm or 0 for p in packages]
    heights = [p.height_mm or 0 for p in packages]
    footprints = [(p.length_mm or 0) * (p.width_mm or 0) for p in packages]
    masses = [(p.planning_mass_kg or p.gross_weight_kg or 0) for p in packages]
    volumes = [(p.length_mm or 0) * (p.width_mm or 0) * (p.height_mm or 0)
               for p in packages]

    rule_count = sum(len(getattr(p, "rule_constraints", None) or {}) for p in packages)
    special = sum(1 for p in packages if (
        getattr(p, "exact_stack_layers", None) or
        getattr(p, "p_sales_exact_two_layers", False) or
        getattr(p, "fragile", False) or
        getattr(p, "max_top_load_kg", None) is not None
    ))
    floor_area = max(1.0, dims["L"] * dims["W"])
    max_side = max(lengths + widths + [0])
    min_side = min((v for v in lengths + widths if v > 0), default=0)

    features = OrderFeatures(
        package_count=len(packages),
        total_volume_m3=round(sum(volumes) / 1e9, 4),
        total_mass_kg=round(sum(masses), 3),
        container_count=len(container_codes),
        dimension_mm={
            "length": _stats(lengths), "width": _stats(widths),
            "height": _stats(heights), "max_side": _stats([max_side]),
            "min_side": _stats([min_side]),
        },
        footprint_mm2=_stats(footprints),
        mass_kg=_stats(masses),
        non_stackable_count=sum(1 for p in packages if not p.stackable),
        fragile_count=sum(1 for p in packages if p.fragile),
        no_rotation_count=sum(1 for p in packages if not p.can_rotate_90),
        special_cargo_count=special,
        rule_constraint_count=rule_count,
        rule_complexity=rule_count + special,
        container_fit={
            "container_dims_mm": dims,
            "oversize_length_count": sum(1 for v in lengths if v > dims["L"]),
            "oversize_width_count": sum(1 for v in widths if v > dims["W"]),
            "oversize_height_count": sum(1 for v in heights if v > dims["H"]),
            "door_width_tight_count": sum(1 for v in lengths + widths
                                          if dims["door_w"] and v > dims["door_w"]),
            "largest_footprint_ratio": round(max(footprints, default=0) / floor_area, 4),
        },
    )
    if history:
        features.similar_history = _similar_history(features, history)
    return features


def _similar_history(features: OrderFeatures,
                     history: list[dict[str, Any]], top_n: int = 3) -> list[dict[str, Any]]:
    """Nearest historical orders by measured feature vector (no hardcoding)."""
    def vector(f: OrderFeatures) -> tuple[float, ...]:
        return (
            f.package_count,
            f.total_volume_m3,
            f.special_cargo_count / max(1, f.package_count),
            f.non_stackable_count / max(1, f.package_count),
            f.rule_complexity / max(1, f.package_count),
            f.container_count,
        )

    target = vector(features)
    scored: list[tuple[float, dict[str, Any]]] = []
    for rec in history:
        f = rec.get("features")
        if not f:
            continue
        cand = vector(OrderFeatures(
            package_count=int(f.get("package_count") or 0),
            total_volume_m3=float(f.get("total_volume_m3") or 0),
            total_mass_kg=float(f.get("total_mass_kg") or 0),
            container_count=int(f.get("container_count") or 0),
            special_cargo_count=int(f.get("special_cargo_count") or 0),
            non_stackable_count=int(f.get("non_stackable_count") or 0),
            rule_complexity=int(f.get("rule_complexity") or 0),
        ))
        distance = math.sqrt(sum((a - b) ** 2 for a, b in zip(target, cand)))
        scored.append((distance, rec))
    scored.sort(key=lambda t: t[0])
    return [{"case_id": r.get("case_id"), "distance": round(d, 4),
             "observed": r.get("observed")} for d, r in scored[:top_n]]


@dataclass
class Failure:
    category: str
    label: str
    evidence: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {"category": self.category, "label": self.label,
                "evidence": self.evidence}


def classify_failure(
    candidate: Candidate,
    features: OrderFeatures,
    *,
    phase_reports: dict[str, Any] | None = None,
    space_reports: list[dict[str, Any]] | None = None,
    alternative_best: Candidate | None = None,
    expected_container_count: int | None = None,
    heur: dict[str, float] | None = None,
) -> list[Failure]:
    """Classify observed failures A–I with traceable evidence.

    Nothing is inferred when there is no evidence: e.g. category A needs an
    actual unplaced cargo AND a measured space constraint, otherwise it is not
    reported.
    """
    h = {**HEURISTICS, **(heur or {})}
    phase_reports = phase_reports or {}
    space_reports = space_reports or []
    v = candidate.verification
    if v is None:
        raise RuntimeError("candidate must be verified before failure classification")
    found: list[Failure] = []

    unplaced = candidate.unplaced_ids
    by_id = {p.cargo_id: p for p in candidate.packages}
    unplaced_pkgs = [by_id[cid] for cid in unplaced if cid in by_id]
    containers = [c.get("label") for c in candidate.containers]

    # F — weight / top-load limits (validator evidence)
    weight_codes = sorted(set(v.hard_error_codes) & _WEIGHT_CODES)
    if weight_codes:
        found.append(Failure("F", FAILURE_CATEGORIES["F"], [{
            "source": "validator", "code": code, "container": containers[0] if containers else None,
        } for code in weight_codes]))

    # E — customer stacking rules
    if v.customer_error_codes:
        rule_ids = [p.cargo_id for p in unplaced_pkgs
                    if p.exact_stack_layers or p.p_sales_exact_two_layers
                    or p.rule_constraints]
        found.append(Failure("E", FAILURE_CATEGORIES["E"], [
            {"source": "validator", "code": c, "container": containers[0] if containers else None}
            for c in v.customer_error_codes
        ] + [{"source": "solver", "cargo_id": cid,
              "reason": "customer_stack_rule_on_unplaced_cargo"} for cid in rule_ids[:8]]))

    # I — evidence / source-data insufficiency (stop retrying algorithms)
    if v.evidence_codes or not v.evidence_sufficient:
        found.append(Failure("I", FAILURE_CATEGORIES["I"], [
            {"source": "validator", "code": c,
             "container": containers[0] if containers else None}
            for c in v.evidence_codes
        ] or [{"source": "validator", "reason": "evidence_sufficient=false"}]))

    # H — search budget exhausted
    exhausted = [{"source": "controller", "phase": name,
                  "budget": rep.get("budget")}
                 for name, rep in phase_reports.items()
                 if rep.get("budget_exhausted")]
    if exhausted:
        found.append(Failure("H", FAILURE_CATEGORIES["H"], exhausted))

    if unplaced_pkgs:
        # C — non-stackable / fragile cargo cannot find a slot
        nonstack = [p for p in unplaced_pkgs if not p.stackable or p.fragile]
        if nonstack:
            found.append(Failure("C", FAILURE_CATEGORIES["C"], [
                {"source": "solver", "cargo_id": p.cargo_id,
                 "reason": "stackable=" + str(bool(p.stackable))
                           + ",fragile=" + str(bool(p.fragile)),
                 "container": containers[0] if containers else None}
                for p in nonstack[:8]]))

        # B — fragmented continuous space (measured, not assumed)
        frag = [{"source": "space", "container": sr.get("label"),
                 "fragmentation_index": sr.get("fragmentation_3d", {}).get(
                     "fragmentation_index")}
                for sr in space_reports
                if (sr.get("fragmentation_3d", {}).get("fragmentation_index") or 0)
                >= h["fragmentation_high"]]
        if frag:
            found.append(Failure("B", FAILURE_CATEGORIES["B"], frag))

        # A — insufficient contiguous floor for a large-footprint cargo.
        # Uses measured floor probe; never claims geometry infeasibility.
        probe = [sr for sr in space_reports
                 if sr.get("floor_900x900", {}).get("slots_found") == 0]
        big = [p for p in unplaced_pkgs
               if (p.length_mm or 0) * (p.width_mm or 0)
               >= h["large_footprint_ratio"] * _container_dims(
                   candidate.containers[0]["profile"])["L"]
               * _container_dims(candidate.containers[0]["profile"])["W"]] \
            if candidate.containers else []
        if probe and big:
            found.append(Failure("A", FAILURE_CATEGORIES["A"], [
                {"source": "space", "container": sr.get("label"),
                 "reason": "no_900x900_floor_slot", "slots_found": 0}
                for sr in probe
            ] + [{"source": "solver", "cargo_id": p.cargo_id,
                  "footprint_mm2": (p.length_mm or 0) * (p.width_mm or 0)}
                 for p in big[:8]]))

        # G — unbalanced multi-container allocation
        fills = [pc.get("fill_ratio") for pc in
                 (_container_fill(c) for c in candidate.containers)
                 if pc and pc.get("fill_ratio") is not None]
        if len(candidate.containers) > 1 and fills:
            spread = max(fills) - min(fills)
            if spread >= h["fill_imbalance_high"]:
                found.append(Failure("G", FAILURE_CATEGORIES["G"], [
                    {"source": "solver", "container": c.get("label"),
                     "fill_ratio": pc["fill_ratio"]}
                    for c, pc in zip(candidate.containers,
                                     (_container_fill(c) for c in candidate.containers))
                    if pc and pc.get("fill_ratio") is not None
                ] + [{"source": "solver", "reason": "fill_spread",
                      "value": round(spread, 4)}]))

    # D — order sensitivity requires an actual better alternative
    if alternative_best and alternative_best.placed_count - candidate.placed_count \
            >= int(h["order_sensitive_min_pieces"]):
        found.append(Failure("D", FAILURE_CATEGORIES["D"], [
            {"source": "solver", "cargo_id": cid,
             "reason": "placed_by_alternative_but_not_by_this_candidate",
             "alternative": alternative_best.name}
            for cid in alternative_best.placed_ids
            if cid not in set(candidate.placed_ids)
        ][:8] + [{"source": "solver", "candidate": alternative_best.name,
                  "placed_count": alternative_best.placed_count,
                  "baseline_count": candidate.placed_count}]))

    # Business hard requirement: container count overrun (reported, not hidden)
    if expected_container_count is not None and len(candidate.containers) \
            > expected_container_count:
        found.append(Failure("G", FAILURE_CATEGORIES["G"], [{
            "source": "business", "reason": "container_count_exceeded",
            "used": len(candidate.containers),
            "allowed": expected_container_count,
            "containers": containers,
        }]))

    return found


def _container_fill(container_report: dict[str, Any]) -> dict[str, Any] | None:
    profile = container_report.get("profile")
    dims = _container_dims(profile)
    vol = dims["L"] * dims["W"] * dims["H"] / 1e9
    used = sum(p.length_mm * p.width_mm * p.height_mm
               for p in container_report.get("placements") or []) / 1e9
    if vol <= 0:
        return None
    return {"label": container_report.get("label"),
            "fill_ratio": round(used / vol, 4)}
