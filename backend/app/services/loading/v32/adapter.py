"""Shared production-solver adapter for all V3.2 search phases.

Every phase solves through this single function so that input packages,
customer rules, container codes, profile and the independent Validator are
byte-identical across algorithms.  Only *search controls* (seed, restarts,
package order used by the constructive heuristic) differ between phases.
"""

from __future__ import annotations

import time
from dataclasses import replace
from typing import Any, Callable

from ..manifest import CargoPackage
from ..multi_container import plan_multi_container
from .core import Candidate


def constraints_from_profile(profile: dict[str, Any] | None) -> dict[str, Any]:
    """Same口径 as dual_plan_service._constraints / plan_service.build_plan."""
    defaults = (profile or {}).get("defaults") or {}
    same = defaults.get("same_size") or {
        "mode": "off", "tolerance_mm": 0, "compare_orientation": True,
    }
    return {
        "hard_height_limit_mm": defaults.get("hard_height_limit_mm"),
        "preferred_height_mm": defaults.get("preferred_height_mm"),
        "stack_compatibility": defaults.get("stack_compatibility") or {},
        "group_prefixes": defaults.get("group_prefixes") or [],
        "enforce_exact_layers": defaults.get("enforce_exact_layers", True),
        "same_size": same,
    }


def strategy_from_profile(profile: dict[str, Any] | None) -> dict[str, Any]:
    """Rebuild the original strategy options without touching the source file."""
    defaults = (profile or {}).get("defaults") or {}
    s = dict((profile or {}).get("strategy") or {})
    s.setdefault("strategy_code", defaults.get("default_strategy",
                                               "N_LAYER_CONSTRAINT_AWARE"))
    keys = (
        "hard_height_limit_mm", "preferred_height_mm", "stack_compatibility",
        "group_prefixes", "enforce_exact_layers", "allow_rotation",
        "max_stack_layers", "same_size", "mass_inversion_tolerance_pct",
        "enforce_volume_monotonic", "oversize_base_area_ratio",
        "stack_fill_strategy", "target_layers", "min_support_ratio",
        "trial_mode", "backtrack_nodes", "merge_singles", "top_off_singles",
        "pairing_mode", "pairing_footprint_ratio",
    )
    for key in keys:
        if key in defaults:
            s.setdefault(key, defaults[key])
    policy = defaults.get("stacking_policy") or {}
    for key in ("mass_inversion_tolerance_pct", "enforce_volume_monotonic",
                "oversize_base_area_ratio", "stack_fill_strategy"):
        if key in policy:
            s.setdefault(key, policy[key])
    return s


def placements_as_objects(rows: list[Any]) -> list[Any]:
    """Normalise placement rows (dict or Placement) to Placement objects."""
    from ..dual_plan_service import placements_from_plan
    if not rows:
        return []
    if isinstance(rows[0], dict):
        return placements_from_plan({"solve": {"placements": rows}})
    return list(rows)


def _profile_object(raw: Any) -> Any:
    """Rebuild the authoritative ContainerProfile from the plan's container dict.

    Uses container_specs.get_profile() so dimensions always come from the single
    authoritative source; slot overrides are layered on without mutating it.
    """
    from ..container_specs import get_profile
    from dataclasses import replace
    if raw is None:
        return get_profile("20GP")
    if not isinstance(raw, dict):
        return raw
    code = raw.get("code") or "20GP"
    base = get_profile(code)
    fields = set(base.__dataclass_fields__)
    merged = {k: v for k, v in raw.items() if k in fields and v is not None}
    return replace(base, **merged)


def _containers_from_multi(result: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for c in result.get("containers") or []:
        plan = c.get("solve") or {}
        out.append({
            "label": c.get("container_label"),
            "profile": _profile_object(c.get("container") or c.get("container_profile")),
            "packages": _packages_of(c),
            "placements": placements_as_objects(plan.get("placements") or []),
            "unplaced": plan.get("unplaced") or [],
            "validation": c.get("validation") or {},
            "strategy_bounds": None,
            "entry": c.get("entry_path"),
            "summary": c.get("summary") or {},
        })
    return out


def _packages_of(container_result: dict[str, Any]) -> list[CargoPackage]:
    """Recover CargoPackage objects from the multi-plan's manifest."""
    from ..dual_plan_service import packages_from_plan
    try:
        return packages_from_plan(container_result)
    except Exception:  # pragma: no cover - defensive for older result shapes
        return list(container_result.get("_packages") or [])


def solve_candidate(
    *,
    name: str,
    method: str,
    packages: list[CargoPackage],
    profile: dict[str, Any],
    container_codes: list[str] | None,
    slots: list | None = None,
    rows: list[dict] | None = None,
    weight_audit: dict | None = None,
    search_seeds: list[int] | None = None,
    search_restarts: int | None = None,
    order_key: Callable[[CargoPackage], tuple] | None = None,
    config: dict[str, Any] | None = None,
    trace: list[dict[str, Any]] | None = None,
) -> tuple[Candidate, dict[str, Any]]:
    """Invoke the production solver once and wrap the result as a Candidate.

    ``order_key`` only changes the sequence fed to the constructive heuristic —
    it is a SEARCH control, not a customer rule.  Provenance is recorded in
    ``config`` so every candidate can be reproduced.
    """
    t0 = time.perf_counter()
    ordered = list(packages)
    if order_key is not None:
        # stable sort keeps deterministic tie-breaking by original position
        ordered = sorted(ordered, key=order_key)
    result = plan_multi_container(
        ordered, container_codes, strategy_from_profile(profile), profile,
        weight_audit=weight_audit, slots=slots, rows=rows,
        search_seeds=search_seeds, search_restarts=search_restarts,
    )
    elapsed = time.perf_counter() - t0
    meta = dict(config or {})
    meta.setdefault("order_strategy", "original")
    meta.setdefault("search_seeds", search_seeds)
    meta.setdefault("search_restarts", search_restarts)
    cand = Candidate(
        name=name,
        method=method,
        config=meta,
        containers=_containers_from_multi(result),
        elapsed_seconds=round(elapsed, 4),
        search_trace=list(trace or []),
    )
    return cand, result
