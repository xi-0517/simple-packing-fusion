"""V4.7 · Single authoritative Validator configuration for all strategies.

Fairness rule: 2D baseline, pure 3D EMS/EP, 2D+3D Add-only and 2D+3D
Destroy & Repair must all be judged by the exact same ``validator_fn``,
``constraints`` dict and ``stack_trial`` flag.  This factory is the only place
that constructs that configuration; nothing relaxes ``validator.py``.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any

from experiments.solver3d.adapter import candidate_metrics, validate_candidate
from experiments.solver3d.models import CandidateSolution

_CONSTRAINT_KEYS = (
    "hard_height_limit_mm", "preferred_height_mm", "stack_compatibility",
    "group_prefixes", "enforce_exact_layers", "same_size",
    "support_ratio_threshold", "max_stack_layers", "allow_exceptions",
)


def build_shared_constraints(profile_dict: dict[str, Any] | None,
                             compiled: dict[str, Any] | None = None) -> dict[str, Any]:
    """Merge the production profile constraints with the compiled rule inputs."""
    from app.services.loading.v32.adapter import constraints_from_profile

    merged = dict(constraints_from_profile(profile_dict))
    comp = compiled or {}
    for key in _CONSTRAINT_KEYS:
        val = comp.get("validator_constraints", {}).get(key)
        if val is None:
            val = comp.get("solver_options", {}).get(key)
        if val is not None:
            merged[key] = val
    return dict(sorted(merged.items(), key=lambda kv: kv[0]))


def derived_profile_from_constraints(constraints: dict[str, Any]) -> dict[str, Any] | None:
    """In-memory rule profile for the Hybrid 2D seed, never written to DB.

    ``solve_full_load`` reads ``profile.defaults`` (via ``load_profile``), so a
    read-only derived profile is the only way to make ACTIVE Rule Center
    compiled inputs affect the 2D initial solution without touching
    ``n_layer.py``, ``engine.py`` or any persisted customer profile.  Returns
    ``None`` when no ACTIVE constraint is present, preserving generic 2D seed
    behaviour byte-for-byte.
    """
    from app.services.loading.v32.adapter import constraints_from_profile

    base = constraints_from_profile(None)
    merged = dict(base)
    keys = ("hard_height_limit_mm", "preferred_height_mm", "stack_compatibility",
            "group_prefixes", "enforce_exact_layers", "same_size", "max_stack_layers")
    changed = False
    for key in keys:
        if key in constraints and constraints[key] is not None and constraints[key] != base.get(key):
            merged[key] = constraints[key]
            changed = True
    if not changed:
        return None
    return {
        "profile_id": "hybrid-active-rules",
        "name": "Hybrid ACTIVE 编译输入（只读派生，不落库）",
        "version": constraints_fingerprint(constraints),
        "enabled": True,
        "defaults": merged,
        "rules": [],
    }


def constraints_fingerprint(constraints: dict[str, Any]) -> str:
    raw = json.dumps(constraints, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def make_shared_validator(constraints: dict[str, Any], *, stack_trial: bool = True):
    """Callable with the exact signature ``solver3d.adapter.validate_candidate`` uses."""
    frozen = dict(constraints)

    def _validate(pkgs, placements, unplaced, container_profile,
                  constraints: dict[str, Any] | None = None, **kwargs):
        from app.services.loading.validator import validate

        # Never trust a caller-supplied constraints override: all strategies
        # must use the one frozen configuration.
        return validate(
            pkgs, placements, unplaced, container_profile,
            stack_trial=stack_trial,
            constraints=frozen,
        )

    _validate.shared_constraints = frozen  # type: ignore[attr-defined]
    _validate.stack_trial = stack_trial  # type: ignore[attr-defined]
    _validate.fingerprint = constraints_fingerprint(frozen)  # type: ignore[attr-defined]
    return _validate


def build_search_config(constraints: dict[str, Any], *,
                        stack_policy: str | None = None,
                        **overrides: Any) -> Any:
    """SearchConfig derived from the same shared constraint dict."""
    from dataclasses import replace
    from experiments.solver3d.models import SearchConfig
    from .stack_semantics import get_policy

    policy = get_policy(stack_policy)
    cfg = SearchConfig(require_verified_stack_data=policy.require_verified_stack_data)
    if constraints.get("hard_height_limit_mm") is not None:
        cfg = replace(cfg, hard_height_limit_mm=float(constraints["hard_height_limit_mm"]))
    if constraints.get("preferred_height_mm") is not None:
        cfg = replace(cfg, preferred_height_mm=float(constraints["preferred_height_mm"]))
    if constraints.get("support_ratio_threshold") is not None:
        cfg = replace(cfg, support_ratio_threshold=float(constraints["support_ratio_threshold"]))
    if constraints.get("stack_compatibility"):
        cfg = replace(cfg, stack_compatibility=dict(constraints["stack_compatibility"]))
    if constraints.get("group_prefixes"):
        cfg = replace(cfg, group_prefixes=tuple(str(x) for x in constraints["group_prefixes"]))
    if constraints.get("same_size"):
        cfg = replace(cfg, same_size=dict(constraints["same_size"]))
    if "enforce_exact_layers" in constraints:
        cfg = replace(cfg, enforce_exact_layers=bool(constraints["enforce_exact_layers"]))
    return replace(cfg, **overrides) if overrides else cfg


def evaluate_candidate(candidate: CandidateSolution,
                       packages: list[Any],
                       profile: Any,
                       validator_fn: Any) -> CandidateSolution:
    """Attach production Validator verdict + shared metrics to one candidate."""
    cons = getattr(validator_fn, "shared_constraints", {})
    candidate.validator = validate_candidate(
        candidate, packages, profile,
        constraints=cons,
        validator_fn=validator_fn,
    )
    candidate.metrics = candidate_metrics(candidate, packages, profile, build_search_config(cons))
    return candidate


def shared_validator_identity(validator_fn: Any) -> dict[str, Any]:
    return {
        "validator_authority": "app.services.loading.validator.validate",
        "constraints": dict(getattr(validator_fn, "shared_constraints", {})),
        "constraints_fingerprint": getattr(validator_fn, "fingerprint", ""),
        "stack_trial": bool(getattr(validator_fn, "stack_trial", True)),
    }
