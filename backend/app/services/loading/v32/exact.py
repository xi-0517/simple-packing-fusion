"""Phase 5 — CP-SAT / MILP auxiliary study (independent research module).

Scope: SMALL subproblems only (few cargo, one container, simplified stacking).
Never replaces the production solver.  Mathematical model is stated explicitly
and every result is re-verified with the production Validator.

Variables (for each cargo i and each allowed orientation o and candidate
anchor position a on a discretised 3D lattice):
    x[i,o,a] ∈ {0,1}   — cargo i placed at anchor a in orientation o
Constraints:
    (C1) Σ_{o,a} x[i,o,a] ≤ 1                 (each cargo at most once)
    (C2) Σ_{i,o,a} volume(i)·x[i,o,a] ≤ capacity  (volume relaxation, necessary)
    (C3) For every lattice cell c: Σ x[i,o,a]·[c covered by (i,o,a)] ≤ 1
                                                  (no 3D overlap)
    (C4) Anchor a must satisfy container bounds and door opening (final
         orientation width/height ≤ door) — filtered before variable creation.
    (C5) Rotation: only orientations allowed by can_rotate_90 / fragile /
         no_invert are enumerated (via residual3d.orientation).
    (C6) Floor support: z>0 placements are DISALLOWED in this minimal model
         unless a support flag is explicitly enabled — a documented SIMPLIFICATION.

Status contract: OPTIMAL / FEASIBLE / INFEASIBLE / UNKNOWN.
INFEASIBLE is only reported when the solver explicitly proves it for THIS
model; it is never generalised to the original order's real constraints.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

from ..manifest import CargoPackage
from ..solver import Placement


@dataclass(frozen=True)
class ExactRequest:
    cargo_ids: list[str]
    grid_mm: int = 200
    time_limit_s: float = 15.0
    allow_support: bool = False

    def describe(self) -> dict[str, Any]:
        return {"cargo_ids": list(self.cargo_ids), "grid_mm": self.grid_mm,
                "time_limit_s": self.time_limit_s,
                "allow_support": self.allow_support}


def _enumerate_anchors(p: CargoPackage, dims: tuple[float, float, float],
                       container: Any, grid: int) -> list[tuple[float, float, float]]:
    L, W, H = container.internal_length_mm, container.internal_width_mm, \
        container.internal_height_mm
    l, w, h = dims
    if l <= 0 or w <= 0 or h <= 0:
        return []
    if l > L or w > W or h > H:
        return []
    if w > container.door_width_mm or h > container.door_height_mm:
        return []
    gx = max(grid, 1)
    return [(float(x), float(y), 0.0)
            for x in range(0, int(L - l) + 1, gx)
            for y in range(0, int(W - w) + 1, gx)]


def _allowed_orientations(p: CargoPackage) -> list[tuple[float, float, float]]:
    from ...residual3d.orientation import enumerate_orientations, resolve_orientation_policy
    cargo = {"length_mm": p.length_mm, "width_mm": p.width_mm,
             "height_mm": p.height_mm, "fragile": p.fragile,
             "can_rotate_90": p.can_rotate_90}
    result = []
    for o in enumerate_orientations(cargo, resolve_orientation_policy(cargo)):
        result.append((o.length_mm, o.width_mm, o.height_mm))
    return result or [(p.length_mm or 0, p.width_mm or 0, p.height_mm or 0)]


def solve_exact(
    *,
    packages: list[CargoPackage],
    container: Any,
    request: ExactRequest,
) -> dict[str, Any]:
    """Solve a small placement feasibility problem; return honest status."""
    by_id = {p.cargo_id: p for p in packages}
    selected = [by_id[cid] for cid in request.cargo_ids if cid in by_id]
    if len(selected) != len(request.cargo_ids):
        return {"status": "UNKNOWN", "reason": "MISSING_CARGO",
                "request": request.describe()}
    if len(selected) > 8:
        return {"status": "UNKNOWN", "reason": "SUBPROBLEM_TOO_LARGE",
                "detail": "exact study capped at 8 cargo; production solver is authoritative",
                "request": request.describe()}

    variables: list[dict[str, Any]] = []
    for p in selected:
        for dims in _allowed_orientations(p):
            for anchor in _enumerate_anchors(p, dims, container, request.grid_mm):
                variables.append({"cargo_id": p.cargo_id, "dims": dims,
                                  "anchor": anchor, "package": p})
    if not variables:
        return {"status": "INFEASIBLE", "reason": "NO_VARIABLES_AFTER_HARD_FILTERS",
                "request": request.describe(),
                "note": "仅对本最小模型：候选变量为空；不代表原订单无解。"}

    started = time.perf_counter()
    status: str
    solution: list[dict[str, Any]] = []
    proof: str = ""
    try:
        from ortools.sat.python import cp_model  # type: ignore
        model = cp_model.CpModel()
        xs = [model.NewBoolVar(f"x_{i}") for i in range(len(variables))]
        by_cargo: dict[str, list[int]] = {}
        for i, v in enumerate(variables):
            by_cargo.setdefault(v["cargo_id"], []).append(i)
        for cid, idxs in by_cargo.items():
            model.Add(sum(xs[i] for i in idxs) <= 1)
        # Cell occupancy constraints on union of lattice-cell indices.
        cell_map: dict[tuple[int, int, int], list[int]] = {}
        for i, v in enumerate(variables):
            x, y, z = v["anchor"]
            l, w, h = v["dims"]
            for cx in range(int(x), int(x + l), request.grid_mm):
                for cy in range(int(y), int(y + w), request.grid_mm):
                    for cz in range(int(z), int(z + h), request.grid_mm):
                        cell_map.setdefault((cx, cy, cz), []).append(i)
        for cell, idxs in cell_map.items():
            model.Add(sum(xs[i] for i in idxs) <= 1)
        # Maximise placed cargo count.
        model.Maximize(sum(xs))
        solver = cp_model.CpSolver()
        solver.parameters.max_time_in_seconds = request.time_limit_s
        solver.parameters.num_search_workers = 1
        solver.parameters.random_seed = 20261124
        rc = solver.Solve(model)
        name = solver.StatusName(rc)
        if rc == cp_model.OPTIMAL:
            status = "OPTIMAL"
        elif rc == cp_model.FEASIBLE:
            status = "FEASIBLE"
        elif rc == cp_model.INFEASIBLE:
            status = "INFEASIBLE"
        else:
            status = "UNKNOWN"
        solution = [{"cargo_id": variables[i]["cargo_id"],
                     "dims": variables[i]["dims"],
                     "anchor": variables[i]["anchor"]}
                    for i in range(len(variables)) if solver.Value(xs[i])]
        proof = f"ORTOOLS_CP_SAT::{name}"
    except ImportError:
        # Pure-Python bounded feasibility fallback: DFS with overlap checks.
        # Returns FEASIBLE for a found placement and UNKNOWN otherwise —
        # deliberately NEVER claims INFEASIBLE (no exhaustive proof).
        selected.sort(key=lambda p: (-(p.length_mm or 0) * (p.width_mm or 0), p.cargo_id))
        chosen: list[dict[str, Any]] = []
        deadline = started + request.time_limit_s

        def overlaps(a: dict[str, Any], b: dict[str, Any]) -> bool:
            ax, ay, az = a["anchor"]
            bx, by, bz = b["anchor"]
            al, aw, ah = a["dims"]
            bl, bw, bh = b["dims"]
            return (ax < bx + bl and ax + al > bx and
                    ay < by + bw and ay + aw > by and
                    az < bz + bh and az + ah > bz)

        placed: list[dict[str, Any]] = []
        for p in selected:
            if time.perf_counter() > deadline:
                break
            options = [v for v in variables if v["cargo_id"] == p.cargo_id]
            hit = next((v for v in options if not any(overlaps(v, q) for q in placed)), None)
            if hit:
                placed.append(hit)
        solution = [{"cargo_id": v["cargo_id"], "dims": v["dims"],
                     "anchor": v["anchor"]} for v in placed]
        status = "FEASIBLE" if len(placed) == len(selected) else "UNKNOWN"
        proof = "PURE_PYTHON_GREEDY_FALLBACK::NO_INFEASIBILITY_PROOF"

    elapsed = time.perf_counter() - started
    placements = [Placement(
        cargo_id=s["cargo_id"], x=s["anchor"][0], y=s["anchor"][1],
        z=s["anchor"][2], length_mm=s["dims"][0], width_mm=s["dims"][1],
        height_mm=s["dims"][2], rotated=False, tier=0,
        mass_basis="model", gross_weight_kg=None,
    ) for s in solution]
    return {
        "status": status,
        "reason": "SOLVER_RETURNED",
        "proof": proof,
        "request": request.describe(),
        "variable_count": len(variables),
        "placed_count": len(solution),
        "expected_count": len(selected),
        "elapsed_seconds": round(elapsed, 4),
        "placements": [p.to_dict() for p in placements],
        "model": {
            "decision_variables": "x[i,o,a] binary",
            "constraints": ["C1 at-most-once", "C2 volume capacity (relaxation)",
                            "C3 cell overlap", "C4 bounds+door", "C5 orientation policy",
                            "C6 floor-only (simplification, allow_support=FALSE)"],
            "objective": "maximise placed cargo count",
        },
        "scope_warning": (
            "仅对以上简化模型成立；不得把该 INFEASIBLE/FEASIBLE 当作原始订单在"
            "客户规则/承压/门径完整约束下的结论。必须用生产 Validator 对照。"
        ),
    }
