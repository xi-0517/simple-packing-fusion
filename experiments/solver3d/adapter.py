"""Adapter from independent 3D candidates to production contracts.

The adapter does three things and only these three things:

1. Convert solver candidates into the existing ``Placement`` / ``per_bin`` /
   snapshot shapes (the same shapes the V351 Plan API consumes).
2. Invoke the existing, unmodified production ``validator.validate`` on every
   candidate.
3. Report the validator's verdict honestly; a solver never claims PASS.

It never writes a Plan row, never edits Validator/Canonical Plan code.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import fields as dataclass_fields
from typing import Any, Iterable

from .constraints import box_from_package, height_cap
from .models import Box3D, CandidateSolution, Placement3D, SearchConfig
from .space import EPS as SPACE_EPS

ADAPTER_VERSION = "v4.1-solver3d-adapter-1"

#: Same classification vocabulary as the production candidate layer.
EVIDENCE_CODES = frozenset({
    "STACK_DATA_MISSING", "TOP_LOAD_UNVERIFIED", "STACK_TRIAL_UNVERIFIED",
    "STACK_NOT_CONFIRMED", "MISSING_MASS", "NET_ONLY_WEIGHT",
    "WEIGHT_BASIS_UNVERIFIED", "ESTIMATED_WEIGHT", "DOOR_WIDTH_TIGHT",
    "DOOR_HEIGHT_TIGHT", "DOOR_HEIGHT_EXCEEDED", "SIDE_ROOF_CLEARANCE",
    "SAME_SIZE_ONLY_LEFT_CARGO", "CUSTOMER_RULE_LEFT_CARGO",
    "ENTRY_PATH_UNVERIFIED", "SUPPORT_BRIDGE_UNVERIFIED",
    "SUPPORT_HEIGHT_MISMATCH", "STACKED_PACKAGE_UNKNOWN",
})
CUSTOMER_RULE_CODES = frozenset({
    "CUSTOMER_LAYER_LIMIT_EXCEEDED", "CUSTOMER_EXACT_LAYERS_VIOLATED",
    "P_SALES_LAYER_REQUIREMENT_VIOLATED", "CUSTOMER_MIN_LAYERS_VIOLATED",
    "STACK_INCOMPATIBLE", "SAME_SIZE_ONLY_VIOLATED", "STACK_LAYERS_EXCEEDED",
    "ROTATION_NOT_ALLOWED", "ORIENTATION_MISMATCH",
})
FILL_CODES = frozenset({"UNPLACED", "MISSING_PLACEMENT"})


def _f(value: Any) -> float | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _raw_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    if hasattr(raw, "__dict__"):
        return dict(vars(raw))
    return {}


def package_objects(packages: Iterable[Any]) -> list[Any]:
    """Build genuine ``CargoPackage`` instances without fabricating values."""
    from app.services.loading.manifest import CargoPackage

    allowed = {f.name for f in dataclass_fields(CargoPackage)}
    out: list[Any] = []
    for index, raw in enumerate(packages):
        if isinstance(raw, CargoPackage):
            out.append(raw)
            continue
        if not isinstance(raw, dict):
            data = vars(raw) if hasattr(raw, "__dict__") else {}
        else:
            data = raw
        row = {k: deepcopy(v) for k, v in data.items() if k in allowed}
        cid = (row.get("cargo_id") or row.get("package_id") or
               row.get("physical_package_id") or f"UNKNOWN-{index + 1}")
        row["cargo_id"] = str(cid)
        row.setdefault("description", row.get("cargo_name"))
        row.setdefault("package_type", row.get("package_type"))
        row.setdefault("quantity", row.get("quantity"))
        row.setdefault("package_count", row.get("package_count") or 1)
        row.setdefault("length_mm", row.get("length_mm"))
        row.setdefault("width_mm", row.get("width_mm"))
        row.setdefault("height_mm", row.get("height_mm"))
        row.setdefault("gross_weight_kg", row.get("gross_weight_kg"))
        row.setdefault("net_weight_kg", row.get("net_weight_kg"))
        out.append(CargoPackage(**row))
    return out


def placement_objects(placements: Iterable[Placement3D]) -> list[Any]:
    from app.services.loading.solver import Placement

    allowed = {f.name for f in dataclass_fields(Placement)}
    out: list[Any] = []
    for p in placements:
        row: dict[str, Any] = {
            "cargo_id": p.cargo_id,
            "x": p.x, "y": p.y, "z": p.z,
            "length_mm": p.length_mm, "width_mm": p.width_mm, "height_mm": p.height_mm,
            "rotated": bool(p.rotated), "tier": int(p.tier),
            "mass_basis": p.mass_basis,
            "gross_weight_kg": p.gross_weight_kg,
            "planning_mass_kg": p.planning_mass_kg,
            "support_below": list(p.support_below),
            "warnings": [],
            "source_line_id": p.source_line_id,
        }
        out.append(Placement(**{k: v for k, v in row.items() if k in allowed}))
    return out


def candidate_metrics(candidate: CandidateSolution, packages: list[Any],
                      profile: Any, config: SearchConfig) -> dict[str, Any]:
    boxes = {b.cargo_id: b for b in (box_from_package(p) for p in packages)}
    L = float(profile.internal_length_mm)
    W = float(profile.internal_width_mm)
    cap_h = height_cap(profile, config)
    usable_h = min(float(profile.internal_height_mm),
                   float(getattr(profile, "door_height_mm", profile.internal_height_mm) or profile.internal_height_mm))
    floor_area = L * W
    container_volume = L * W * cap_h
    usable_volume = L * W * usable_h
    placed = candidate.placements
    placed_volume = sum(p.length_mm * p.width_mm * p.height_mm for p in placed)
    floor_used = sum(p.length_mm * p.width_mm for p in placed if abs(p.z) <= SPACE_EPS)
    masses: list[float | None] = []
    basis_classes: list[str] = []
    cog_x = cog_y = cog_z = 0.0
    known_mass = 0.0
    for p in placed:
        box = boxes.get(p.cargo_id)
        mass = p.planning_mass_kg if p.planning_mass_kg is not None else p.gross_weight_kg
        if mass is not None and mass > 0:
            masses.append(float(mass))
            known_mass += float(mass)
            cog_x += (p.x + p.length_mm / 2.0) * float(mass)
            cog_y += (p.y + p.width_mm / 2.0) * float(mass)
            cog_z += (p.z + p.height_mm / 2.0) * float(mass)
        else:
            masses.append(None)
        basis_classes.append((box.mass_basis if box else p.mass_basis) or "missing")
    weight_complete = len(placed) > 0 and all(m is not None for m in masses)
    from app.services.loading.weight_semantics import VERIFIED_GROSS
    gross_basis_complete = bool(weight_complete) and all(
        str(c) in VERIFIED_GROSS for c in basis_classes)
    cog = None
    if weight_complete and known_mass > 0:
        cog = {
            "x_mm": round(cog_x / known_mass, 2),
            "y_mm": round(cog_y / known_mass, 2),
            "z_mm": round(cog_z / known_mass, 2),
        }
    # Only claim a COG verdict when mass data is complete AND verified gross.
    limits = {
        "max_cg_offset_x_mm": getattr(profile, "max_cg_offset_x_mm", None),
        "max_cg_offset_y_mm": getattr(profile, "max_cg_offset_y_mm", None),
        "max_cg_height_mm": getattr(profile, "max_cg_height_mm", None),
    }
    cog_assessment = {
        "cog": cog,
        "weight_complete": weight_complete,
        "gross_basis_complete": gross_basis_complete,
        "mass_basis_classes": sorted(set(basis_classes)),
        "weight_basis_claim": "VERIFIED_GROSS" if gross_basis_complete else "UNVERIFIED_OR_INCOMPLETE",
        "limits": limits,
        "within_limits": None,
        "note": ("重心数值按规划质量计算；只有全部质量均为已核实毛重且柜型配置限值时，"
                 "才对重心限值宣称生效。"),
    }
    if cog is not None and gross_basis_complete and any(v is not None for v in limits.values()):
        violation = False
        if limits["max_cg_offset_x_mm"] is not None:
            violation |= abs(cog["x_mm"] - L / 2.0) > float(limits["max_cg_offset_x_mm"])
        if limits["max_cg_offset_y_mm"] is not None:
            violation |= abs(cog["y_mm"] - W / 2.0) > float(limits["max_cg_offset_y_mm"])
        if limits["max_cg_height_mm"] is not None:
            violation |= cog["z_mm"] > float(limits["max_cg_height_mm"])
        cog_assessment["within_limits"] = not violation
    total_mass = sum(float(m) for m in masses if m is not None)
    payload_limit = float(getattr(profile, "max_payload_kg", 0) or 0)
    return {
        "placed_count": len(placed),
        "unplaced_count": len(candidate.unplaced),
        "completeness": round(len(placed) / max(1, len(packages)), 4),
        "placed_volume_m3": round(placed_volume / 1e9, 4),
        "volume_utilization": round(placed_volume / usable_volume, 6) if usable_volume > 0 else 0.0,
        "volume_utilization_internal": round(placed_volume / container_volume, 6) if container_volume > 0 else 0.0,
        "floor_utilization": round(floor_used / floor_area, 6) if floor_area > 0 else 0.0,
        "total_mass_kg": round(total_mass, 3),
        "payload_limit_kg": payload_limit,
        "payload_ratio": round(total_mass / payload_limit, 6) if payload_limit > 0 else None,
        "payload_within_limit": total_mass <= payload_limit + SPACE_EPS if payload_limit > 0 else None,
        "weight_distribution": cog_assessment,
        "max_height_mm": round(max((p.top_z for p in placed), default=0.0), 2),
        "limit_height_mm": round(cap_h, 2),
        "stack_layers": _max_layers(placed),
    }


def _max_layers(placements: list[Placement3D]) -> int:
    children: dict[str, list[str]] = {p.cargo_id: [] for p in placements}
    for p in placements:
        for sid in p.support_below:
            if sid in children:
                children[sid].append(p.cargo_id)

    def depth(pid: str, seen: set[str]) -> int:
        if pid in seen:
            return 0
        seen.add(pid)
        return 1 + max((depth(c, seen) for c in children.get(pid, [])), default=0)

    return max((depth(pid, set()) for pid in children), default=0)


def validate_candidate(
    candidate: CandidateSolution,
    packages: list[Any],
    profile: Any,
    *,
    constraints: dict[str, Any] | None = None,
    validator_fn: Any | None = None,
) -> dict[str, Any]:
    """Run the real production Validator on one candidate (read-only)."""
    pkgs = package_objects(packages)
    placements = placement_objects(candidate.placements)
    unplaced = [dict(u) for u in candidate.unplaced]
    if validator_fn is None:
        from app.services.loading.validator import validate as validator_fn
    try:
        result = validator_fn(pkgs, placements, unplaced, profile,
                              constraints=dict(constraints or {}))
        payload = result.to_dict() if hasattr(result, "to_dict") else dict(result)
    except Exception as exc:
        return {
            "adapter_version": ADAPTER_VERSION,
            "raw_status": "UNVERIFIED",
            "status": "UNVERIFIED",
            "passed": False,
            "delivery_eligible": False,
            "fill_complete": False,
            "hard_error_codes": [],
            "customer_error_codes": [],
            "evidence_codes": [],
            "fill_codes": [],
            "error": f"{type(exc).__name__}: {exc}",
            "findings": [],
            "constraints_passed": dict(constraints or {}),
        }
    findings = list(payload.get("findings") or [])
    errors = {str(f.get("code")) for f in findings if str(f.get("severity")) == "error"}
    warnings = {str(f.get("code")) for f in findings if str(f.get("severity")) == "warning"}
    fill = errors & FILL_CODES
    blocking = errors - EVIDENCE_CODES - CUSTOMER_RULE_CODES - FILL_CODES
    customer = errors & CUSTOMER_RULE_CODES
    evidence = (errors & EVIDENCE_CODES) | (warnings & EVIDENCE_CODES)
    raw_status = str(payload.get("status") or "UNVERIFIED")
    if blocking:
        status = "INFEASIBLE"
    elif customer:
        status = "INFEASIBLE"
    elif evidence:
        status = "CONDITIONAL"
    elif fill:
        status = "PARTIAL"
    elif raw_status == "NOT_ENOUGH_DATA":
        status = "NOT_ENOUGH_DATA"
    else:
        status = "FEASIBLE"
    fill_complete = not fill
    delivery = (
        not blocking and not customer and not evidence and fill_complete
        and raw_status == "FEASIBLE"
    )
    passed = (not blocking and not customer and raw_status != "NOT_ENOUGH_DATA"
              and status in ("FEASIBLE", "CONDITIONAL", "PARTIAL"))
    return {
        "adapter_version": ADAPTER_VERSION,
        "raw_status": raw_status,
        "status": status,
        "passed": passed,
        "delivery_eligible": bool(delivery),
        "fill_complete": fill_complete,
        "hard_error_codes": sorted(blocking),
        "customer_error_codes": sorted(customer),
        "evidence_codes": sorted(evidence),
        "fill_codes": sorted(fill),
        "all_error_codes": sorted(errors),
        "all_warning_codes": sorted(warnings),
        "findings": findings,
        "balance": payload.get("balance"),
        "constraints_passed": dict(constraints or {}),
        "validator_authority": "app.services.loading.validator.validate",
    }


def attach_validation(
    candidate: CandidateSolution,
    packages: list[Any],
    profile: Any,
    config: SearchConfig,
    *,
    constraints: dict[str, Any] | None = None,
    validator_fn: Any | None = None,
) -> CandidateSolution:
    candidate.validator = validate_candidate(
        candidate, packages, profile, constraints=constraints, validator_fn=validator_fn)
    candidate.metrics = candidate_metrics(candidate, packages, profile, config)
    return candidate


def to_canonical_payload(
    candidate: CandidateSolution,
    packages: list[Any],
    profile: Any,
    *,
    result_id: str | None = None,
    container_code: str | None = None,
) -> dict[str, Any]:
    """Return a snapshot-shaped dict aligned with the V351 Plan snapshot.

    ``per_bin[].coords`` uses the exact fields the existing V351 endpoints read;
    placing the candidates into a Plan still goes through the ordinary Plan
    lifecycle and its server-side Validator.
    """
    # V351 plan_authority._placement reads coord["mass_kg"]; emit it at the
    # canonical adapter boundary so Placement3D round-trips stay unchanged.
    coords = []
    for p in candidate.placements:
        c = p.to_dict()
        c["mass_kg"] = (p.gross_weight_kg if p.gross_weight_kg is not None
                        else p.planning_mass_kg)
        coords.append(c)
    placed_ids = {p.cargo_id for p in candidate.placements}
    detail = [dict(u) for u in candidate.unplaced]
    per_bin = [{
        "slot": 0,
        "code": container_code or getattr(profile, "code", "UNKNOWN"),
        "placed": candidate.placed_count,
        "count": candidate.placed_count + len(detail),
        "volume_m3": candidate.metrics.get("placed_volume_m3", 0.0),
        "unplaced": [str(u.get("cargo_id")) for u in detail
                     if str(u.get("cargo_id")) not in placed_ids],
        "unplaced_detail": detail,
        "hard_errors": list(candidate.validator.get("hard_error_codes") or []),
        "customer_errors": list(candidate.validator.get("customer_error_codes") or []),
        "coords": coords,
    }]
    derived = {
        "module": "simple_packing_solver3d",
        "result_id": result_id or f"SOLVER3D-{candidate.strategy}-{candidate.seed}",
        "strategy": candidate.strategy,
        "solver3d_version": candidate.solver3d_version,
        "elapsed_s": candidate.elapsed_s,
        "result": {
            "placed": candidate.placed_count,
            "total": candidate.placed_count + len(detail),
            "per_bin": per_bin,
            "unplaced": [str(u.get("cargo_id")) for u in detail],
            "hard_error_codes": list(candidate.validator.get("hard_error_codes") or []),
            "customer_error_codes": list(candidate.validator.get("customer_error_codes") or []),
            "evidence_codes": list(candidate.validator.get("evidence_codes") or []),
            "delivery_eligible": candidate.delivery_eligible,
        },
        "delivery_eligible": candidate.delivery_eligible,
        "metrics": dict(candidate.metrics),
        "validator": dict(candidate.validator),
        "constraint_checks": dict(candidate.constraint_checks),
        "search_meta": dict(candidate.search_meta),
        "config": candidate.search_meta.get("config"),
        "snapshot": {
            "algorithm": f"SOLVER3D_{candidate.strategy.upper()}",
            "container_code": container_code or getattr(profile, "code", "UNKNOWN"),
            # Authoritative geometry from container_specs; solve_anchor,
            # quality_gate and rule_snapshot remain server-authoritative and
            # are deliberately NOT fabricated here (see G1/G2/G4 review).
            "container_slots": [{
                "slot": 0,
                "code": container_code or getattr(profile, "code", "UNKNOWN"),
                "internal_length_mm": int(getattr(profile, "internal_length_mm", 0)),
                "internal_width_mm": int(getattr(profile, "internal_width_mm", 0)),
                "internal_height_mm": int(getattr(profile, "internal_height_mm", 0)),
                "door_width_mm": int(getattr(profile, "door_width_mm", 0)),
                "door_height_mm": int(getattr(profile, "door_height_mm", 0)),
            }],
            "per_bin": per_bin,
            "cargo_packages": [_raw_dict(p) | {"cargo_id": box.cargo_id}
                               for p, box in zip(packages,
                                                 (box_from_package(x) for x in packages))],
            "solver3d": {
                "version": candidate.solver3d_version,
                "strategy": candidate.strategy,
                "seed": candidate.seed,
            },
            "validation": dict(candidate.validator),
        },
        "is_authoritative_plan": False,
    }
    return derived
