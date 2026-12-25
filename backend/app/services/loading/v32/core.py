"""V3.2 core engine primitives — isolated research / shadow namespace.

Design contract:
- This package only READS production modules (solver / validator / plan service).
  It never mutates production Base, customer rules, container presets, database
  or formal plans.
- Every candidate is validated with the existing independent Validator and the
  door-path checker.  No algorithm may declare itself feasible on solver output
  alone.
- Candidate ranking is strictly LEXICOGRAPHIC (layered).  A cheap weighted sum
  is deliberately NOT used: hard safety violations can never be traded off by
  loading more pieces.
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

from ..entry_path import ENTRY_PATH_PASS, check_entry_path
from ..manifest import CargoPackage, expand_packages
from ..validator import validate


# ---------------------------------------------------------------------------
# Evidence / hard-code classification (shared vocabulary with dual_plan_service)
# ---------------------------------------------------------------------------
EVIDENCE_CODES = frozenset({
    "STACK_DATA_MISSING", "TOP_LOAD_UNVERIFIED", "STACK_TRIAL_UNVERIFIED",
    "STACK_NOT_CONFIRMED", "MISSING_MASS", "NET_ONLY_WEIGHT",
    "WEIGHT_BASIS_UNVERIFIED", "ESTIMATED_WEIGHT", "DOOR_WIDTH_TIGHT",
    "DOOR_HEIGHT_TIGHT", "SIDE_ROOF_CLEARANCE", "SAME_SIZE_ONLY_LEFT_CARGO",
    "CUSTOMER_RULE_LEFT_CARGO", "ENTRY_PATH_UNVERIFIED",
})
CUSTOMER_RULE_CODES = frozenset({
    "CUSTOMER_LAYER_LIMIT_EXCEEDED", "CUSTOMER_EXACT_LAYERS_VIOLATED",
    "P_SALES_LAYER_REQUIREMENT_VIOLATED", "CUSTOMER_MIN_LAYERS_VIOLATED",
    "STACK_INCOMPATIBLE", "SAME_SIZE_ONLY_VIOLATED", "STACK_LAYERS_EXCEEDED",
    "ROTATION_NOT_ALLOWED", "ORIENTATION_MISMATCH",
})
PHYSICAL_CODES = frozenset({
    "OVERLAP", "NEGATIVE_COORD", "LENGTH_OVERFLOW", "WIDTH_OVERFLOW",
    "HEIGHT_OVERFLOW", "FLOATING_PACKAGE", "SUPPORT_MISSING", "SUPPORT_GAP",
    "INSUFFICIENT_SUPPORT", "DOOR_WIDTH_EXCEEDED", "DOOR_HEIGHT_EXCEEDED",
    "TOP_LOAD_EXCEEDED", "PAYLOAD_EXCEEDED", "FLOOR_LOAD_EXCEEDED",
    "LOCAL_FLOOR_LOAD_EXCEEDED", "STACK_HEIGHT_LIMIT_EXCEEDED",
    "CG_X_LIMIT_EXCEEDED", "CG_Y_LIMIT_EXCEEDED", "CG_HEIGHT_LIMIT_EXCEEDED",
    "DUPLICATE_PLACEMENT", "UNKNOWN_PLACEMENT", "MISSING_PLACEMENT",
})
# Filling shortfall is a quality signal, never a safety violation.
FILL_CODES = frozenset({"UNPLACED", "MISSING_PLACEMENT"})


def canonical_json(payload: Any) -> str:
    """Stable canonical serialisation used for dedup and reproducible hashes."""
    return json.dumps(payload, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), default=str)


def content_hash(payload: Any) -> str:
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


@dataclass
class Verification:
    """Six-dimension verdict for one candidate (one multi-container search)."""

    geometry_valid: bool = False
    physical_safety_ok: bool = False
    customer_rules_ok: bool = False
    evidence_sufficient: bool = False
    delivery_eligible: bool = False
    hard_error_codes: list[str] = field(default_factory=list)
    customer_error_codes: list[str] = field(default_factory=list)
    evidence_codes: list[str] = field(default_factory=list)
    warning_codes: list[str] = field(default_factory=list)
    entry_blocked: list[str] = field(default_factory=list)
    per_container: list[dict[str, Any]] = field(default_factory=list)
    #: True only when every required package is placed somewhere.  Kept apart
    #: from the six safety dimensions on purpose: "not finished" is not "unsafe"
    #: and not "impossible".
    fill_complete: bool = False
    fill_codes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "geometry_valid": self.geometry_valid,
            "physical_safety_ok": self.physical_safety_ok,
            "customer_rules_ok": self.customer_rules_ok,
            "evidence_sufficient": self.evidence_sufficient,
            "delivery_eligible": self.delivery_eligible,
            "hard_error_codes": self.hard_error_codes,
            "customer_error_codes": self.customer_error_codes,
            "evidence_codes": self.evidence_codes,
            "warning_codes": self.warning_codes,
            "entry_blocked": self.entry_blocked,
            "per_container": self.per_container,
            "fill_complete": self.fill_complete,
            "fill_codes": self.fill_codes,
        }


@dataclass
class Candidate:
    """One search result.  Immutable payload + lazily computed verification."""

    name: str
    method: str
    config: dict[str, Any]
    containers: list[dict[str, Any]]          # each: {label, profile, packages, placements, unplaced, validation, entry}
    elapsed_seconds: float = 0.0
    search_trace: list[dict[str, Any]] = field(default_factory=list)
    verification: Verification | None = None
    fingerprint: str = ""
    #: Layer-5 space-quality metric (0..1); populated by the space module when
    #: a residual analysis is available.  Never influences hard-gate layers.
    space_quality: float = 0.0

    # -- payload helpers ----------------------------------------------------
    @property
    def packages(self) -> list[CargoPackage]:
        out: list[CargoPackage] = []
        for c in self.containers:
            out.extend(c["packages"])
        return out

    @property
    def placed_ids(self) -> list[str]:
        return [p.cargo_id for c in self.containers for p in c["placements"]]

    @property
    def unplaced_ids(self) -> list[str]:
        return [u.get("cargo_id") for c in self.containers for u in (c.get("unplaced") or [])]

    @property
    def placed_count(self) -> int:
        return len(self.placed_ids)

    @property
    def total_count(self) -> int:
        return len(self.packages)

    @property
    def completeness(self) -> float:
        return round(self.placed_count / max(1, self.total_count), 4)

    @property
    def placed_volume_m3(self) -> float:
        return round(sum(p.length_mm * p.width_mm * p.height_mm
                         for c in self.containers for p in c["placements"]) / 1e9, 4)

    @property
    def total_volume_m3(self) -> float:
        return round(sum((p.length_mm or 0) * (p.width_mm or 0) * (p.height_mm or 0)
                         for p in self.packages) / 1e9, 4)

    @property
    def total_mass_kg(self) -> float:
        return round(sum((p.planning_mass_kg or p.gross_weight_kg or 0)
                         for p in self.packages), 3)

    def layout_signature(self) -> str:
        """Order-independent coordinate+orientation signature used for dedup."""
        coords = []
        for c in self.containers:
            for p in c["placements"]:
                coords.append((c.get("label", ""), p.cargo_id,
                               round(p.x, 3), round(p.y, 3), round(p.z, 3),
                               round(p.length_mm, 3), round(p.width_mm, 3),
                               round(p.height_mm, 3), bool(p.rotated)))
        return content_hash(sorted(coords, key=lambda t: (t[0], t[1])))

    def verify(self, constraints: dict[str, Any] | None = None,
               stack_trial: bool = False) -> Verification:
        """Independent re-verification on FINAL placements (never solver output)."""
        hard: set[str] = set()
        customer: set[str] = set()
        evidence: set[str] = set()
        warnings: set[str] = set()
        blocked: list[str] = []
        fill_all: set[str] = set()
        per_container: list[dict[str, Any]] = []
        for c in self.containers:
            pkgs = c["packages"]
            pls = c["placements"]
            container = c["profile"]
            v = validate(pkgs, pls, c.get("unplaced") or [], container,
                         strategy_bounds=c.get("strategy_bounds"),
                         stack_trial=stack_trial, constraints=constraints)
            entry = c.get("entry")
            if entry is None:
                entry = check_entry_path(pls, container)
                c["entry"] = entry
            errors = {f.code for f in v.findings if f.severity == "error"}
            warns = {f.code for f in v.findings if f.severity == "warning"}
            fill = errors & FILL_CODES
            blocking = errors - EVIDENCE_CODES - CUSTOMER_RULE_CODES - FILL_CODES
            hard |= blocking
            fill_all |= fill
            customer |= (errors & CUSTOMER_RULE_CODES)
            evidence |= (errors & EVIDENCE_CODES) | (warns & EVIDENCE_CODES)
            warnings |= warns
            cb = [it["cargo_id"] for it in entry.get("items", [])
                  if it.get("state") != ENTRY_PATH_PASS]
            blocked.extend(cb)
            # The container-level status must use the same vocabulary — and the
            # same priority — as the plan-level one.  ``validator`` marks an
            # unplaced carton as an ``error`` because an unfinished plan is a
            # failed *solve*; that is not evidence the cartons already inside
            # are unsafe.  Copying ``v.status`` verbatim made a manual draft with
            # 2 of 30 cartons read "slot-0 INFEASIBLE" next to a plan-level
            # CONDITIONAL — the screen literally said the box could not fit.
            # Shortfall now has its own state (PARTIAL = not finished yet) and is
            # never INFEASIBLE.  Rule/evidence findings still outrank it: they
            # are statements about the cargo that IS placed.
            if blocking:
                status = "INFEASIBLE"
            elif (errors & CUSTOMER_RULE_CODES) or (errors & EVIDENCE_CODES) \
                    or (warns & EVIDENCE_CODES):
                status = "CONDITIONAL"
            elif fill:
                status = "PARTIAL"
            elif v.status == "NOT_ENOUGH_DATA":
                status = "NOT_ENOUGH_DATA"
            else:
                status = "FEASIBLE"
            per_container.append({
                "label": c.get("label"),
                "validation_status": status,
                "error_codes": sorted(errors),
                "warning_codes": sorted(warns),
                # Shortfall is reported separately so "not finished" can never
                # be read as "does not fit".
                "fill_complete": not fill,
                "fill_codes": sorted(fill),
                "placed_count": len(pls),
                "unplaced_count": len(c.get("unplaced") or []),
                "entry_state": entry.get("status"),
                "entry_blocked": cb,
            })
        physical_ok = not hard and not blocked
        customer_ok = not customer
        evidence_ok = not evidence
        fill_complete = all(pc["fill_complete"] for pc in per_container) if per_container else False
        # Delivery requires a COMPLETE plan: an unfinished container is never
        # "eligible" even when everything already inside is safe.
        delivery = (physical_ok and customer_ok and evidence_ok and not blocked
                    and fill_complete
                    and all(pc["validation_status"] == "FEASIBLE" for pc in per_container))
        self.verification = Verification(
            geometry_valid=physical_ok,
            physical_safety_ok=physical_ok,
            customer_rules_ok=customer_ok,
            evidence_sufficient=evidence_ok,
            delivery_eligible=delivery,
            hard_error_codes=sorted(hard),
            customer_error_codes=sorted(customer),
            evidence_codes=sorted(evidence),
            warning_codes=sorted(warnings),
            entry_blocked=blocked,
            per_container=per_container,
            fill_complete=fill_complete,
            fill_codes=sorted(fill_all),
        )
        return self.verification

    def rank_key(self) -> tuple:
        """Layered lexicographic ordering.  Lower is better.

        Layer 1 physical safety hard constraints (incl. door blockage)
        Layer 2 customer original rules
        Layer 3 evidence sufficiency (data insufficiency is NOT a geometry pass)
        Layer 4 completeness (placed volume, then count)
        Layer 5 balance / space quality
        Layer 6 deterministic layout fingerprint, then deterministic config hash.
        Wall-clock time is REPORTED but deliberately excluded from the ordering
        key: two runs with identical input and config must rank identically
        regardless of CPU scheduling.  Search cost remains a documented
        comparison metric (see controller leaderboard), not a tiebreaker.
        """
        v = self.verification
        if v is None:
            raise RuntimeError("candidate must be verified before ranking")
        return (
            len(v.hard_error_codes) + len(v.entry_blocked),
            len(v.customer_error_codes),
            len(v.evidence_codes),
            -self.placed_volume_m3,
            -self.placed_count,
            -self.space_quality,
            self.layout_signature(),
            content_hash(self.config),
        )

    def to_dict(self, include_placements: bool = True) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "name": self.name,
            "method": self.method,
            "config": self.config,
            "elapsed_seconds": round(self.elapsed_seconds, 4),
            "placed_count": self.placed_count,
            "total_count": self.total_count,
            "completeness": self.completeness,
            "placed_volume_m3": self.placed_volume_m3,
            "total_volume_m3": self.total_volume_m3,
            "total_mass_kg": self.total_mass_kg,
            "unplaced_ids": self.unplaced_ids,
            "verification": self.verification.to_dict() if self.verification else None,
            "fingerprint": self.fingerprint or self.layout_signature(),
            "search_trace": self.search_trace,
        }
        if include_placements:
            payload["containers"] = [{
                "label": c.get("label"),
                "container_code": getattr(c["profile"], "code", None),
                "placements": [p.to_dict() for p in c["placements"]],
                "unplaced": c.get("unplaced") or [],
            } for c in self.containers]
        return payload


# ---------------------------------------------------------------------------
# Ordered / layered candidate pool
# ---------------------------------------------------------------------------
class CandidatePool:
    """Deterministic, layered-ranked candidate store.

    Dedup is by layout signature AND method: two methods that converge to the
    same layout are both recorded (so contribution can be measured) but only
    the best-ranked copy is eligible to win.
    """

    def __init__(self) -> None:
        self.items: list[Candidate] = []

    def add(self, candidate: Candidate, constraints: dict[str, Any] | None = None,
            stack_trial: bool = False) -> Candidate:
        if candidate.verification is None:
            candidate.verify(constraints=constraints, stack_trial=stack_trial)
        candidate.fingerprint = candidate.layout_signature()
        self.items.append(candidate)
        return candidate

    def ranked(self) -> list[Candidate]:
        return sorted(self.items, key=lambda c: c.rank_key())

    def best(self) -> Candidate | None:
        ranked = self.ranked()
        return ranked[0] if ranked else None

    def eligible(self) -> list[Candidate]:
        """Candidates that pass every hard gate (safety + customer rules)."""
        return [c for c in self.items
                if c.verification is not None
                and c.verification.physical_safety_ok
                and c.verification.customer_rules_ok]

    def best_eligible(self) -> Candidate | None:
        elig = self.eligible()
        return sorted(elig, key=lambda c: c.rank_key())[0] if elig else None

    def summary(self) -> dict[str, Any]:
        return {
            "total": len(self.items),
            "eligible": len(self.eligible()),
            "deliverable": sum(1 for c in self.items
                               if c.verification and c.verification.delivery_eligible),
            "distinct_layouts": len({c.fingerprint for c in self.items}),
            "best": (self.best().name if self.items else None),
            "best_eligible": (self.best_eligible().name if self.eligible() else None),
        }
