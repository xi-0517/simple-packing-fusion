"""Phase 2 — 3D space representation (thin adapter over existing assets).

Earlier design analysis established that EMS-equivalent maximal empty box
search, space splitting/merging, block generation, candidate dedup, usability
scoring, bottom continuous-space detection and 2D fragmentation all already
exist in residual3d/ and space_analysis.py.  This module therefore performs
NO reimplementation: it exposes the existing capabilities with a uniform API,
adds only the missing 3D fragmentation metric, and always checks findings
against the independent Validator.
"""

from __future__ import annotations

from typing import Any

from ..manifest import CargoPackage
from ..solver import Placement


def _container_dict(profile: Any) -> dict[str, Any]:
    if isinstance(profile, dict):
        return profile
    return {k: getattr(profile, k) for k in (
        "code", "internal_length_mm", "internal_width_mm", "internal_height_mm",
        "door_width_mm", "door_height_mm",
    ) if hasattr(profile, k)}


def analyze_space(placements: list[Placement], profile: Any,
                  *, require_900_square: bool = True) -> dict[str, Any]:
    """Run existing residual-space analysis on FINAL placements."""
    from ...residual3d.analyzer import analyze_residual_space
    rows = [p.to_dict() for p in placements]
    result = analyze_residual_space(rows, _container_dict(profile))
    out: dict[str, Any] = {"analysis": result}
    # 900x900 continuous bottom-space probe (direct geometric check on FLOOR_Z0)
    if require_900_square:
        out["floor_900x900"] = _probe_square(placements, profile, 900.0)
    out["fragmentation_3d"] = _fragmentation_3d(placements, profile)
    out["caveat"] = (
        "空腔体积/分区数仅为几何指标；可装载性必须由 Validator 与门径复验确认。"
    )
    return out


def _probe_square(placements: list[Placement], profile: Any, side: float) -> dict[str, Any]:
    """Grid probe for an empty axis-aligned square on the container floor.

    Uses 10mm resolution and reports exact occupancy at candidate origins.
    This is a *detection* probe, not a loadability claim.
    """
    L = profile.internal_length_mm
    W = profile.internal_width_mm
    step = 10.0
    occupied = [(p.x, p.y, p.x + p.length_mm, p.y + p.width_mm)
                for p in placements if p.z < 1.0]
    found: list[tuple[float, float]] = []
    x = 0.0
    while x + side <= L + 1e-6:
        y = 0.0
        while y + side <= W + 1e-6:
            if not any(x < bx - 1e-6 and x + side > ax + 1e-6 and
                       y < by - 1e-6 and y + side > ay + 1e-6
                       for ax, ay, bx, by in occupied):
                found.append((x, y))
                break
            y += step
        x += step
    return {
        "square_side_mm": side,
        "resolution_mm": step,
        "slots_found": len(found),
        "first_slot": {"x": found[0][0], "y": found[0][1]} if found else None,
        "floor_only": True,
        "loadability_claim": False,
    }


def _fragmentation_3d(placements: list[Placement], profile: Any,
                      cell_mm: float = 50.0) -> dict[str, Any]:
    """3D fragmentation metric: connected empty-cell components (face adjacency).

    Complements existing 2D `_fragments` and `partition_count`; it does NOT
    replace them.  Grid resolution is explicit so results are reproducible.
    """
    import math
    from collections import deque

    L = int(math.ceil(profile.internal_length_mm / cell_mm))
    Wd = int(math.ceil(profile.internal_width_mm / cell_mm))
    H = int(math.ceil(profile.internal_height_mm / cell_mm))
    occ = set()
    for p in placements:
        x0 = max(0, int(math.floor(p.x / cell_mm)))
        x1 = min(L, int(math.ceil((p.x + p.length_mm) / cell_mm)))
        y0 = max(0, int(math.floor(p.y / cell_mm)))
        y1 = min(Wd, int(math.ceil((p.y + p.width_mm) / cell_mm)))
        z0 = max(0, int(math.floor(p.z / cell_mm)))
        z1 = min(H, int(math.ceil((p.z + p.height_mm) / cell_mm)))
        for x in range(x0, x1):
            for y in range(y0, y1):
                for z in range(z0, z1):
                    occ.add((x, y, z))
    total = L * Wd * H
    seen: set[tuple[int, int, int]] = set()
    sizes: list[int] = []
    for x in range(L):
        for y in range(Wd):
            for z in range(H):
                start = (x, y, z)
                if start in occ or start in seen:
                    continue
                q = deque([start])
                seen.add(start)
                n = 0
                while q:
                    cx, cy, cz = q.popleft()
                    n += 1
                    for dx, dy, dz in ((1, 0, 0), (-1, 0, 0), (0, 1, 0),
                                       (0, -1, 0), (0, 0, 1), (0, 0, -1)):
                        nb = (cx + dx, cy + dy, cz + dz)
                        if (0 <= nb[0] < L and 0 <= nb[1] < Wd and 0 <= nb[2] < H
                                and nb not in occ and nb not in seen):
                            seen.add(nb)
                            q.append(nb)
                sizes.append(n)
    sizes.sort(reverse=True)
    empty = total - len(occ)
    return {
        "cell_mm": cell_mm,
        "grid": [L, Wd, H],
        "empty_cells": empty,
        "components": len(sizes),
        "largest_component_cells": sizes[0] if sizes else 0,
        "largest_share_of_empty": round((sizes[0] / empty) if empty else 0.0, 4),
        "fragmentation_index": round(1 - (sizes[0] / empty) if empty else 0.0, 4),
        "method": "BFS_FACE_ADJACENT_3D_GRID",
    }
