"""Gate 2B-1: bounded maximal empty-box search over compressed empty cells.

This module searches *empty space only*.  It neither reads nor writes cargo
placements, and it never contributes to residual volume accounting.  A returned
candidate is a possible search region for a later gate, not a placement.

Algorithm (layered histogram + monotone stack)
-----------------------------------------------
For every z start plane ``k0`` we precompute, for each compressed column
``(i, j)``, the number ``up[i][j][k0]`` of consecutive empty cells starting at
``k0``.  For every y start plane ``j0`` we grow the y end plane ``j1`` and keep
``min_h[i] = min(up[i][j0..j1-1][k0])``.  A monotone stack over x then emits
every x-maximal rectangle whose height is ``min_h``.  The resulting box
``[i0,i1) x [j0,j1) x [k0,k0+min_h)`` is guaranteed empty in every cell because
its height is the minimum over its whole footprint.  That is the essential
anti-"bounding box over an obstacle" property: no candidate can hide an
occupied cell in its interior.

The search is bounded by four independent budgets and reports whether it was
complete, exhausted, or truncated.  It is intentionally not an exhaustive
enumeration of all empty boxes; it enumerates maximal candidates only.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from .models import CandidateEnvelope, EnvelopeSearchBudget

MODULE_VERSION = "residual3d-gate2b1"
MICRONS_PER_MM = 1_000
MICRONS_PER_M = 1_000_000
VOLUME_MICRONS3_PER_M3 = MICRONS_PER_M**3


def _mm(value: int) -> float:
    return round(value / MICRONS_PER_MM, 3)


def _m3(value: int) -> float:
    return round(value / VOLUME_MICRONS3_PER_M3, 9)


def _resolve_budget(
    budget: EnvelopeSearchBudget | Mapping[str, int] | None,
) -> EnvelopeSearchBudget:
    if budget is None:
        return EnvelopeSearchBudget()
    if isinstance(budget, EnvelopeSearchBudget):
        return budget
    return EnvelopeSearchBudget(**dict(budget))


@dataclass(frozen=True)
class EnvelopeSearchStats:
    """Observed work and honest completeness state of one search."""

    nodes_visited: int
    candidates_generated: int
    candidates_kept: int
    containment_checks: int
    scan_cells: int
    budget_hit_codes: tuple[str, ...]
    search_complete: bool
    budget_exhausted: bool
    candidates_truncated: bool
    status: str
    search_scope: str = "BOUNDED_MAXIMAL_ENVELOPES"

    def to_dict(self) -> dict[str, Any]:
        return {
            "nodes_visited": self.nodes_visited,
            "candidates_generated": self.candidates_generated,
            "candidates_kept": self.candidates_kept,
            "containment_checks": self.containment_checks,
            "scan_cells": self.scan_cells,
            "budget_hit_codes": list(self.budget_hit_codes),
            "search_complete": self.search_complete,
            "budget_exhausted": self.budget_exhausted,
            "candidates_truncated": self.candidates_truncated,
            "status": self.status,
            "search_scope": self.search_scope,
        }


@dataclass(frozen=True)
class _RawBox:
    i0: int
    i1: int
    j0: int
    j1: int
    k0: int
    k1: int
    x0: int
    x1: int
    y0: int
    y1: int
    z0: int
    z1: int
    volume_microns3: int
    cell_count: int
    partition_ids: tuple[str, ...]

    @property
    def bounds(self) -> tuple[int, int, int, int, int, int]:
        return (self.i0, self.i1, self.j0, self.j1, self.k0, self.k1)


def _box_contains(first: _RawBox, second: _RawBox) -> bool:
    """True when ``first`` fully contains ``second`` (identical boxes count)."""

    return (
        first.i0 <= second.i0 and first.i1 >= second.i1
        and first.j0 <= second.j0 and first.j1 >= second.j1
        and first.k0 <= second.k0 and first.k1 >= second.k1
    )


def _build_up_map(
    empty_cells: set[tuple[int, int, int]], nx: int, ny: int, nz: int
) -> list[list[list[int]]]:
    up = [[[0 for _ in range(nz)] for _ in range(ny)] for _ in range(nx)]
    for k in range(nz - 1, -1, -1):
        for i in range(nx):
            for j in range(ny):
                if (i, j, k) not in empty_cells:
                    continue
                above = up[i][j][k + 1] if k + 1 < nz else 0
                up[i][j][k] = above + 1
    return up


def _partition_ids_for_box(
    box: _RawBox, partition_cells: Mapping[tuple[int, int, int], str] | None
) -> tuple[str, ...]:
    if not partition_cells:
        return ()
    found: set[str] = set()
    for i in range(box.i0, box.i1):
        for j in range(box.j0, box.j1):
            for k in range(box.k0, box.k1):
                partition_id = partition_cells.get((i, j, k))
                if partition_id is not None:
                    found.add(partition_id)
    return tuple(sorted(found))


def search_maximal_empty_boxes(
    *,
    xs: Sequence[int],
    ys: Sequence[int],
    zs: Sequence[int],
    empty_cells: set[tuple[int, int, int]],
    container_id: str = "C1",
    partition_cells: Mapping[tuple[int, int, int], str] | None = None,
    budget: EnvelopeSearchBudget | Mapping[str, int] | None = None,
) -> dict[str, Any]:
    """Search maximal empty boxes from the final compressed empty-cell set.

    Parameters
    ----------
    xs, ys, zs:
        Compressed coordinate planes in microns.  Every candidate face comes
        from these arrays; no fixed grid and no synthetic intermediate plane.
    empty_cells:
        Compressed cells proven empty from the final placements.
    partition_cells:
        Optional cell -> partition id map, used only to tag which original
        empty partitions a candidate spans.  It never affects geometry.
    budget:
        Independent search limits.  Never shared with volume-accounting
        budgets.

    Returns
    -------
    dict with ``envelopes`` (CandidateEnvelope list), ``stats``, ``budget``
    and ``completeness``.  No volume metric is returned by this function.
    """

    resolved = _resolve_budget(budget)
    nx, ny, nz = len(xs) - 1, len(ys) - 1, len(zs) - 1
    up = _build_up_map(empty_cells, nx, ny, nz)

    raw: list[_RawBox] = []
    nodes = 0
    scan_cells = 0
    budget_hit: set[str] = set()
    stopped = False

    for k0 in range(nz):
        if stopped:
            break
        for j0 in range(ny):
            if stopped:
                break
            min_h = [up[i][j0][k0] for i in range(nx)]
            for j1 in range(j0 + 1, ny + 1):
                if j1 > j0 + 1:
                    column = j1 - 1
                    for i in range(nx):
                        value = up[i][column][k0]
                        if value < min_h[i]:
                            min_h[i] = value

                stack: list[tuple[int, int]] = []
                for i in range(nx + 1):
                    nodes += 1
                    if nodes > resolved.max_search_nodes:
                        budget_hit.add("BUDGET_SEARCH_NODES_EXCEEDED")
                        stopped = True
                        break

                    current = min_h[i] if i < nx else 0
                    start = i
                    while stack and stack[-1][1] > current:
                        si, height = stack.pop()
                        if height > 0:
                            cell_count = (i - si) * (j1 - j0) * height
                            scan_cells += cell_count
                            if scan_cells > resolved.max_candidate_scan_cells:
                                budget_hit.add("BUDGET_CANDIDATE_SCAN_CELLS_EXCEEDED")
                                stopped = True
                                break
                            if len(raw) >= max(resolved.max_candidate_envelopes, 0):
                                budget_hit.add("BUDGET_CANDIDATE_ENVELOPES_EXCEEDED")
                                stopped = True
                                break

                            k1 = k0 + height
                            box = _RawBox(
                                i0=si, i1=i, j0=j0, j1=j1, k0=k0, k1=k1,
                                x0=xs[si], x1=xs[i],
                                y0=ys[j0], y1=ys[j1],
                                z0=zs[k0], z1=zs[k1],
                                volume_microns3=(
                                    (xs[i] - xs[si]) * (ys[j1] - ys[j0])
                                    * (zs[k1] - zs[k0])
                                ),
                                cell_count=cell_count,
                                partition_ids=(),
                            )
                            raw.append(box)
                        start = si
                    if stopped:
                        break
                    if not stack or stack[-1][1] < current:
                        stack.append((start, current))
                if stopped:
                    break
            if stopped:
                break
        if stopped:
            break

    raw.sort(
        key=lambda item: (
            -item.volume_microns3, item.i0, item.j0, item.k0,
            item.i1, item.j1, item.k1,
        )
    )

    kept: list[_RawBox] = []
    containment_checks = 0
    containment_truncated = False
    for box in raw:
        if containment_truncated:
            kept.append(box)
            continue
        contained = False
        for other in kept:
            containment_checks += 1
            if containment_checks > resolved.max_containment_checks:
                budget_hit.add("BUDGET_CONTAINMENT_CHECKS_EXCEEDED")
                containment_truncated = True
                break
            if _box_contains(other, box):
                contained = True
                break
        if containment_truncated:
            kept.append(box)
            continue
        if not contained:
            kept.append(box)

    # Partition tagging happens only for returned candidates, never for raw
    # boxes, so budget-limited searches do not pay for discarded geometry.
    envelopes: list[CandidateEnvelope] = []
    for index, box in enumerate(kept, start=1):
        envelopes.append(CandidateEnvelope(
            envelope_id=f"CE{index:03d}",
            container_id=container_id,
            source_partition_ids=_partition_ids_for_box(box, partition_cells),
            x_mm=_mm(box.x0), y_mm=_mm(box.y0), z_mm=_mm(box.z0),
            length_mm=_mm(box.x1 - box.x0),
            width_mm=_mm(box.y1 - box.y0),
            height_mm=_mm(box.z1 - box.z0),
            volume_m3=_m3(box.volume_microns3),
            generation_rule="MAXIMAL_BOX_LAYERED_HISTOGRAM",
            source_cell_bounds=box.bounds,
            source_cell_count=box.cell_count,
        ))

    candidates_truncated = any(
        code in budget_hit for code in (
            "BUDGET_CANDIDATE_ENVELOPES_EXCEEDED",
            "BUDGET_CONTAINMENT_CHECKS_EXCEEDED",
        )
    )
    budget_exhausted = bool(budget_hit)
    search_complete = not stopped and not containment_truncated
    if candidates_truncated:
        status = "TRUNCATED"
    elif "BUDGET_SEARCH_NODES_EXCEEDED" in budget_hit or (
        "BUDGET_CANDIDATE_SCAN_CELLS_EXCEEDED" in budget_hit
    ):
        status = "BUDGET_EXHAUSTED"
    elif search_complete:
        status = "COMPLETE"
    else:
        status = "BOUNDED"

    stats = EnvelopeSearchStats(
        nodes_visited=nodes,
        candidates_generated=len(raw),
        candidates_kept=len(kept),
        containment_checks=containment_checks,
        scan_cells=scan_cells,
        budget_hit_codes=tuple(sorted(budget_hit)),
        search_complete=search_complete,
        budget_exhausted=budget_exhausted,
        candidates_truncated=candidates_truncated,
        status=status,
    )

    return {
        "module_version": MODULE_VERSION,
        "envelopes": envelopes,
        "stats": stats,
        "budget": {
            "limits": resolved.to_dict(),
            "observed": {
                "search_nodes": nodes,
                "candidates_generated": len(raw),
                "candidates_kept": len(kept),
                "containment_checks": containment_checks,
                "candidate_scan_cells": scan_cells,
            },
        },
        "completeness": {
            "search_complete": search_complete,
            "search_bounded": True,
            "budget_exhausted": budget_exhausted,
            "candidates_truncated": candidates_truncated,
            "status": status,
            "search_scope": "BOUNDED_MAXIMAL_ENVELOPES",
            "exhaustive_all_empty_boxes": False,
        },
    }
