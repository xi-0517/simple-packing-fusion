"""Adapter from a compiled rule-set to the REAL Solver and REAL Validator.

The adapter is intentionally not a verdict engine.  It calls
``solve_full_load`` with the compiler's authority inputs, then calls the
independent ``validator.validate`` on the produced placements.  A compiler
never says PASS: only the validator's status is reported, and any shape or
provenance gap is reported as UNVERIFIED.
"""

from __future__ import annotations

import copy
import importlib
from collections.abc import Mapping as MappingLike
from dataclasses import fields as dataclass_fields
from typing import Any, Callable

from .compiler import (
    compiled_solver_options,
    compiled_validator_constraints,
    compiled_diagnostics,
    summary_of,
)

ADAPTER_VERSION = "v3-stageD-adapter-1"

_STATUS_RANK = {
    "FEASIBLE": 0,
    "CONDITIONAL": 1,
    "NOT_ENOUGH_DATA": 2,
    "INFEASIBLE": 3,
}


def _real_solve_fn() -> Callable[..., dict]:
    module = importlib.import_module("app.services.simple_packing.full_load")
    return module.solve_full_load


def _real_validator_fn() -> Callable[..., Any]:
    module = importlib.import_module("app.services.loading.validator")
    return module.validate


def _package_objects(packages: list[Any]) -> list[Any]:
    """Return CargoPackage-like objects; the Validator decides data sufficiency."""
    module = importlib.import_module("app.services.loading.manifest")
    cls = module.CargoPackage
    allowed = {f.name for f in dataclass_fields(cls)}
    out: list[Any] = []
    for raw in packages:
        if isinstance(raw, cls):
            out.append(raw)
            continue
        if not isinstance(raw, dict):
            # Unsupported shape: hand an empty record to the validator so it
            # returns NOT_ENOUGH_DATA rather than a fabricated pass.
            out.append(cls(cargo_id=f"UNKNOWN-{len(out) + 1}", description=None,
                           package_type=None, quantity=None, package_count=0,
                           length_mm=None, width_mm=None, height_mm=None,
                           gross_weight_kg=None, net_weight_kg=None))
            continue
        data = {k: copy.deepcopy(v) for k, v in raw.items() if k in allowed}
        data.setdefault("cargo_id", f"UNKNOWN-{len(out) + 1}")
        data.setdefault("description", None)
        data.setdefault("package_type", None)
        data.setdefault("quantity", None)
        data.setdefault("package_count", 1)
        data.setdefault("length_mm", None)
        data.setdefault("width_mm", None)
        data.setdefault("height_mm", None)
        data.setdefault("gross_weight_kg", None)
        data.setdefault("net_weight_kg", None)
        out.append(cls(**data))
    return out


def _placement_objects(coords: list[dict[str, Any]], package_index: dict[str, Any]
                       ) -> list[Any]:
    module = importlib.import_module("app.services.loading.solver")
    cls = module.Placement
    allowed = {f.name for f in dataclass_fields(cls)}
    out: list[Any] = []
    for raw in coords:
        if not isinstance(raw, dict) or not raw.get("cargo_id"):
            raise ValueError("coords row has no cargo_id")
        cid = str(raw["cargo_id"])
        pkg = package_index.get(cid)
        gross = getattr(pkg, "gross_weight_kg", None) if pkg is not None else None
        row: dict[str, Any] = {
            "cargo_id": cid,
            "x": raw.get("x"), "y": raw.get("y"), "z": raw.get("z"),
            "length_mm": raw.get("length_mm"), "width_mm": raw.get("width_mm"),
            "height_mm": raw.get("height_mm"),
            "rotated": bool(raw.get("rotated", False)),
            "tier": int(raw.get("tier") or 0),
            # Honest basis: the solver's mass provenance is not re-certified here.
            "mass_basis": "compiler_unverified",
            "gross_weight_kg": gross,
            "planning_mass_kg": raw.get("mass_kg"),
            "support_below": list(raw.get("support_below") or []),
            "warnings": list(raw.get("warnings") or []),
            "source_line_id": getattr(pkg, "source_line_id", None) if pkg else None,
        }
        row = {k: v for k, v in row.items() if k in allowed}
        numeric = ("x", "y", "z", "length_mm", "width_mm", "height_mm")
        if any(row.get(key) is None for key in numeric):
            raise ValueError(f"coords row for {cid} is missing numeric geometry")
        out.append(cls(**row))
    return out


def _unplaced_rows(per_bin: list[dict[str, Any]], placed_ids: set[str]
                   ) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for bucket in per_bin:
        for raw in bucket.get("unplaced_detail") or []:
            cid = str(raw.get("cargo_id") or "")
            if not cid or cid in placed_ids or cid in seen:
                continue
            seen.add(cid)
            rows.append({"cargo_id": cid,
                         "code": raw.get("code"),
                         "reason": raw.get("reason")})
        for cid in bucket.get("unplaced") or []:
            cid = str(cid)
            if not cid or cid in placed_ids or cid in seen:
                continue
            seen.add(cid)
            rows.append({"cargo_id": cid, "code": None,
                         "reason": "UNPLACED_WITHOUT_DETAIL"})
    return rows


def _container_profile(code: Any, explicit: Any):
    if explicit is not None:
        return explicit
    module = importlib.import_module("app.services.loading.container_specs")
    return module.get_profile(str(code or "20GP"))


def _worst(statuses: list[str]) -> str:
    if not statuses:
        return "UNVERIFIED"
    if any(s == "UNVERIFIED" for s in statuses):
        return "UNVERIFIED"
    return max(statuses, key=lambda s: _STATUS_RANK.get(s, -1))


def solve_with_compiled_rules(
    packages: list[Any],
    compiled: Any,
    *,
    solve_fn: Callable[..., dict] | None = None,
    validator_fn: Callable[..., Any] | None = None,
    container_profile: Any | None = None,
    container_profiles: list[Any] | None = None,
    solve_kwargs: dict[str, Any] | None = None,
    validate_result: bool = True,
) -> dict[str, Any]:
    """Solve through the production entry and validate through the real validator.

    ``solve_fn`` / ``validator_fn`` are injection points for tests only.  The
    defaults are the real ``solve_full_load`` and ``validator.validate``.
    """
    kwargs = copy.deepcopy(solve_kwargs or {})
    base_options = dict(kwargs.pop("options", {}) or {})
    compiled_options = compiled_solver_options(compiled)
    options = dict(base_options)
    options.update(compiled_options)  # compiler-owned keys win; no exception keys invented
    kwargs["options"] = options
    validator_constraints = compiled_validator_constraints(compiled)

    result: dict[str, Any] = {
        "adapter_version": ADAPTER_VERSION,
        "compiled_output_hash": getattr(compiled, "output_hash", ""),
        "compiled_contract_mode": summary_of(compiled).get("contract_mode", "unknown"),
        "solver_status": "NOT_RUN",
        "solver_raw": None,
        "options_passed": dict(options),
        "validator_constraints_passed": dict(validator_constraints),
        "validation": {},
        "validation_status": "NOT_RUN",
        "validation_scope": None,
        "compiler_claims_pass": False,
        "authority": "validator",
        "capability_diagnostics": [
            *[dict(item) for item in compiled_diagnostics(compiled)],
            {"code": "UNSUPPORTED_EFFECTS", "severity": "warning",
             "rule_id": "", "message": "未表达的规则效果，Compiler 不声称满足",
             "details": {"effects": ",".join(getattr(compiled, "unsupported", ()))}},
        ],
        "notes": [],
    }
    try:
        solver = solve_fn or _real_solve_fn()
        shadow = solver(copy.deepcopy(packages), **kwargs)
    except Exception as exc:
        result["solver_status"] = "ERROR"
        result["validation_status"] = "UNVERIFIED"
        result["notes"].append(f"SOLVER_CALL_FAILED: {type(exc).__name__}: {exc}")
        return result
    result["solver_raw"] = shadow
    if not isinstance(shadow, dict):
        result["solver_status"] = "ERROR"
        result["validation_status"] = "UNVERIFIED"
        result["notes"].append("SOLVER_RETURN_SHAPE_UNRECOGNISED")
        return result
    result["solver_status"] = "STOPPED" if shadow.get("stopped") else "OK"
    if not validate_result:
        result["validation_status"] = "NOT_RUN"
        result["notes"].append("VALIDATION_NOT_REQUESTED")
        return result

    final = shadow.get("result") or {}
    per_bin = list(final.get("per_bin") or [])
    if not per_bin:
        result["validation_status"] = "UNVERIFIED"
        result["notes"].append("NO_FINAL_BIN_PLAN_TO_VALIDATE")
        return result

    try:
        package_objects = _package_objects(packages)
        package_index = {str(getattr(p, "cargo_id", "")): p for p in package_objects}
        bins_meta = list((shadow.get("allocation") or {}).get("bins") or [])
        codes = list(kwargs.get("container_codes") or [])
        validator = validator_fn or _real_validator_fn()
    except Exception as exc:
        result["validation_status"] = "UNVERIFIED"
        result["notes"].append(f"VALIDATOR_SETUP_FAILED: {type(exc).__name__}: {exc}")
        return result

    statuses: list[str] = []
    for index, bucket in enumerate(per_bin):
        slot = str(index)
        if index < len(bins_meta) and isinstance(bins_meta[index], MappingLike):
            slot = str(bins_meta[index].get("slot", index))
        code = None
        if index < len(codes):
            code = codes[index]
        if index < len(bins_meta) and isinstance(bins_meta[index], MappingLike):
            code = bins_meta[index].get("container_code") or code
        explicit = (container_profiles[index] if container_profiles is not None
                    and index < len(container_profiles) else container_profile)
        try:
            container = _container_profile(code, explicit)
            placements = _placement_objects(list(bucket.get("coords") or []), package_index)
            placed_ids = {p.cargo_id for p in placements}
            unplaced = _unplaced_rows(per_bin, placed_ids)
            validation = validator(
                package_objects, placements, unplaced, container,
                constraints=dict(validator_constraints))
            payload = validation.to_dict() if hasattr(validation, "to_dict") else dict(validation)
            status = str(payload.get("status") or "UNVERIFIED")
            result["validation"][slot] = {
                "container_code": str(code or getattr(container, "code", "UNKNOWN")),
                "status": status,
                "result": payload,
                "placed_count": len(placements),
                "unplaced_count": len(unplaced),
            }
            statuses.append(status)
        except Exception as exc:
            result["validation"][slot] = {
                "status": "UNVERIFIED",
                "reason": f"{type(exc).__name__}: {exc}",
            }
            statuses.append("UNVERIFIED")
    result["validation_scope"] = (
        "all_solver_bins" if len(statuses) == len(per_bin) else "partial_bins")
    result["validation_status"] = _worst(statuses)
    if result["validation_status"] == "UNVERIFIED":
        result["notes"].append(
            "VALIDATOR_INVOCATION_FAILED_UNVERIFIED: Validator could not be invoked "
            "for at least one bin; no compliance claim is made.")
    return result

