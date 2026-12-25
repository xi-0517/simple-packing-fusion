"""V4 Phase B4 — independent supplemental physics audit (NOT the Validator).

LoadZa-style separation of concerns: this audit deliberately does NOT import
the solver's own support/placement judgement functions.  It recomputes load
transfer and centre-of-gravity from the frozen coordinates with its own code,
so a bug shared by the solver and the production Validator cannot hide here as
well.  If this audit and the production Validator disagree, the candidate is
flagged REVIEW_REQUIRED — the Validator still decides, this layer only adds a
second, independent opinion.

It never emits a "passed" verdict.  Missing G.W. stays UNKNOWN (net weight is
never substituted).  A declared top-load limit is compared against the
recursively accumulated mass above a cargo, and violations are reported with
the exact chain, not a boolean.
"""
from __future__ import annotations

from typing import Any

UNKNOWN = "UNKNOWN"
OK = "OK"
REVIEW_REQUIRED = "REVIEW_REQUIRED"
VIOLATION = "VIOLATION"


def _num(value: Any) -> float | None:
    try:
        if value is None or value == "":
            return None
        out = float(value)
        return out if out == out and abs(out) != float("inf") else None  # NaN/inf
    except (TypeError, ValueError):
        return None


def _coord_mass(coord: dict[str, Any]) -> float | None:
    """Planning mass only; a net-like basis is recorded as UNKNOWN for G.W. checks."""
    return _num(coord.get("mass_kg") or coord.get("planning_mass_kg"))


def _basis(coord: dict[str, Any]) -> str:
    return str(coord.get("mass_basis") or coord.get("weight_semantics") or "package_total_unlabelled")


def _verified_gross(basis: str) -> bool:
    return basis in ("gross", "line_total_gross")


def cumulative_above(coords: list[dict[str, Any]]) -> dict[str, float]:
    """Total mass carried by each cargo, following support_below chains upward.

    A cargo carries the sum of the planning masses of everything whose support
    chain passes through it.  Implemented here independently of the solver's
    stack_weight helper.
    """
    by_id: dict[str, dict[str, Any]] = {}
    for c in coords:
        cid = str(c.get("cargo_id") or "")
        if cid:
            by_id[cid] = c
    carried: dict[str, float] = {cid: 0.0 for cid in by_id}
    # Walk each cargo up its support chain; add this cargo's mass to every
    # ancestor it rests (transitively) on.
    for c in coords:
        cid = str(c.get("cargo_id") or "")
        mass = _coord_mass(c) or 0.0
        seen: set[str] = {cid}
        frontier = [str(x) for x in (c.get("support_below") or [])]
        while frontier:
            parent = frontier.pop()
            if parent in seen or parent not in by_id:
                continue
            seen.add(parent)
            carried[parent] = carried.get(parent, 0.0) + mass
            frontier.extend(str(x) for x in (by_id[parent].get("support_below") or []))
    return carried


def audit(coords: list[dict[str, Any]], *,
          profile: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return an independent physical audit of one container's coordinates.

    Keys:
      status        OK / REVIEW_REQUIRED / VIOLATION / UNKNOWN
      top_load:     per-cargo declared-limit check with the exact chain
      centre_of_gravity: x/y mm, or UNKNOWN when too little mass is known
      payload:      total planning mass vs profile limit (when provided)
      unknown_mass: cargos without a usable planning mass
    """
    coords_by_id: dict[str, dict[str, Any]] = {
        str(c.get("cargo_id")): c for c in coords if c.get("cargo_id")
    }
    carried = cumulative_above(coords)
    top_load: list[dict[str, Any]] = []
    unknown_mass: list[str] = []
    known_total = 0.0
    sx = sy = 0.0
    for c in coords:
        cid = str(c.get("cargo_id") or "")
        mass = _coord_mass(c)
        basis = _basis(c)
        if mass is None or mass <= 0:
            unknown_mass.append(cid)
        else:
            known_total += mass
            sx += (_num(c.get("x")) or 0.0) * mass
            sy += (_num(c.get("y")) or 0.0) * mass
        declared = _num(c.get("max_top_load_kg") or c.get("declared_top_load_kg"))
        if declared is not None:
            above = round(carried.get(cid, 0.0), 3)
            # A declared limit can only be judged against verified gross mass.
            # Collect this cargo and every cargo in its support subtree; if any
            # of them lacks a confirmed G.W., the comparison stays UNKNOWN
            # (a net-like mass must never be substituted for a G.W. verdict).
            # This cargo + every cargo that rests on it (transitively).  Those
            # are the masses contributing to `above`, so all of them need a
            # verified G.W. before we may call the comparison a violation.
            chain: set[str] = {cid}
            for other in coords:
                oid = str(other.get("cargo_id") or "")
                seen: set[str] = set()
                frontier = [str(x) for x in (other.get("support_below") or [])]
                while frontier:
                    parent = frontier.pop()
                    if parent in seen:
                        continue
                    seen.add(parent)
                    if parent == cid:
                        chain.add(oid)
                        break
                    frontier.extend(str(x) for x in (coords_by_id.get(parent, {}).get("support_below") or []))
            all_verified = bool(chain) and all(
                _verified_gross(_basis(coords_by_id.get(node, {}))) for node in chain
            )
            over = above > declared + 1e-6
            top_load.append({
                "cargo_id": cid,
                "declared_top_load_kg": declared,
                "cumulative_above_kg": above,
                "status": VIOLATION if (over and all_verified) else (OK if all_verified else UNKNOWN),
                "gross_verified": all_verified,
                "over_limit": over,
            })

    cg: dict[str, Any] = {"status": OK, "x_mm": None, "y_mm": None}
    if known_total > 0 and len(unknown_mass) == 0:
        cg["x_mm"] = round(sx / known_total, 3)
        cg["y_mm"] = round(sy / known_total, 3)
    else:
        cg["status"] = UNKNOWN
        cg["reason"] = "部分或全部货物缺质量，重心不可判定（未用 N.W. 代替）"

    payload: dict[str, Any] = {"status": UNKNOWN, "planning_mass_kg": round(known_total, 3)}
    if profile and profile.get("max_payload_kg") is not None:
        limit = _num(profile.get("max_payload_kg"))
        if limit is not None and not unknown_mass:
            payload["limit_kg"] = limit
            payload["status"] = VIOLATION if known_total > limit + 1e-6 else OK

    statuses = [t["status"] for t in top_load] + [payload["status"]]
    if VIOLATION in statuses:
        overall = VIOLATION
    elif REVIEW_REQUIRED in statuses:
        overall = REVIEW_REQUIRED
    elif UNKNOWN in statuses or cg["status"] == UNKNOWN:
        overall = UNKNOWN
    else:
        overall = OK

    return {
        "status": overall,
        "note": "独立补充检查，不替代生产 Validator；不一致时标记 REVIEW_REQUIRED。",
        "top_load": top_load,
        "centre_of_gravity": cg,
        "payload": payload,
        "unknown_mass_cargo_ids": unknown_mass,
    }
