"""Public data contracts for Gate 2A residual-space accounting.

The contracts are deliberately separate from ``Placement``.  A residual
partition is empty space, not cargo; a candidate envelope is a *possible*
search region for a later gate, not a placement and not a promise that any
cargo fits.  Keeping the three concepts apart is what prevents accidental
double counting when envelopes overlap.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(frozen=True)
class ResidualBudget:
    """Deterministic limits for coordinate compression and merge work.

    The defaults are intentionally conservative.  Exceeding a hard limit is
    reported as an explicit degraded result; the analyser never silently
    truncates geometry and then returns a complete-looking volume number.
    """

    max_placements: int = 5_000
    max_overlap_checks: int = 1_000_000
    max_boundary_points_per_axis: int = 2_048
    max_compressed_cells: int = 2_000_000
    max_merge_cells: int = 2_000_000
    max_partitions: int = 50_000
    max_candidate_envelopes: int = 5_000
    max_candidate_scan_cells: int = 2_000_000
    max_candidate_pairs: int = 250_000
    max_adjacency_pairs: int = 250_000

    def to_dict(self) -> dict[str, int]:
        return asdict(self)


@dataclass(frozen=True)
class EnvelopeSearchBudget:
    """Independent limits for the Gate 2B-1 maximal-empty-box search.

    These limits are deliberately separate from :class:`ResidualBudget`.
    Exhausting one of them must never change ``residual_volume_m3`` or any
    Partition; it only narrows the candidate search and is reported honestly.
    """

    max_search_nodes: int = 2_000_000
    max_candidate_envelopes: int = 20_000
    max_containment_checks: int = 2_000_000
    max_candidate_scan_cells: int = 5_000_000

    def to_dict(self) -> dict[str, int]:
        return asdict(self)


@dataclass(frozen=True)
class PlacementBox:
    """A placement reduced to the only facts residual geometry needs."""

    cargo_id: str
    x_mm: float
    y_mm: float
    z_mm: float
    length_mm: float
    width_mm: float
    height_mm: float
    container_index: int | None = None
    source_ref: str | None = None

    @property
    def x1_mm(self) -> float:
        return self.x_mm + self.length_mm

    @property
    def y1_mm(self) -> float:
        return self.y_mm + self.width_mm

    @property
    def z1_mm(self) -> float:
        return self.z_mm + self.height_mm


@dataclass(frozen=True)
class FreePartition:
    """A maximal axis-aligned empty cuboid in the disjoint partition.

    Partition boxes never overlap and never contain each other.  Their volume
    is the only volume admitted into ``residual_volume_m3``.
    """

    partition_id: str
    container_id: str
    x_mm: float
    y_mm: float
    z_mm: float
    length_mm: float
    width_mm: float
    height_mm: float
    volume_m3: float
    adjacent_cargo_ids: tuple[str, ...] = field(default_factory=tuple)
    boundary_faces: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["adjacent_cargo_ids"] = list(self.adjacent_cargo_ids)
        payload["boundary_faces"] = list(self.boundary_faces)
        return payload


@dataclass(frozen=True)
class CandidateEnvelope:
    """Reserved search region spanning one or more empty partitions.

    Envelopes MAY overlap partially.  They are never summed into residual
    volume, never counted as placed cargo, and never emitted as placements.
    Fully contained envelopes are deduplicated; partial overlaps are kept.
    """

    envelope_id: str
    container_id: str
    source_partition_ids: tuple[str, ...]
    x_mm: float
    y_mm: float
    z_mm: float
    length_mm: float
    width_mm: float
    height_mm: float
    volume_m3: float
    generation_rule: str
    counts_toward_residual_volume: bool = False
    overlap_policy: str = "PARTIAL_OVERLAP_ALLOWED"
    source_cell_bounds: tuple[int, int, int, int, int, int] | None = None
    source_cell_count: int = 0

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["source_partition_ids"] = list(self.source_partition_ids)
        if self.source_cell_bounds is not None:
            payload["source_cell_bounds"] = list(self.source_cell_bounds)
        return payload


@dataclass(frozen=True)
class ResidualAnalysisResult:
    """Machine-readable Gate 2A analysis result."""

    status: str
    container_id: str
    coordinate_system: dict[str, Any]
    boundaries: dict[str, Any]
    input_summary: dict[str, Any]
    budget: dict[str, Any]
    metrics: dict[str, Any] | None
    partitions: tuple[FreePartition, ...]
    candidate_envelopes: tuple[CandidateEnvelope, ...]
    errors: tuple[dict[str, Any], ...] = field(default_factory=tuple)
    warnings: tuple[dict[str, Any], ...] = field(default_factory=tuple)
    completeness: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        payload = {
            "status": self.status,
            "container_id": self.container_id,
            "coordinate_system": self.coordinate_system,
            "boundaries": self.boundaries,
            "input_summary": self.input_summary,
            "budget": self.budget,
            "metrics": self.metrics,
            "partitions": [p.to_dict() for p in self.partitions],
            "candidate_envelopes": [c.to_dict() for c in self.candidate_envelopes],
            "errors": list(self.errors),
            "warnings": list(self.warnings),
            "completeness": self.completeness,
        }
        if self.metrics is not None:
            payload["top_partitions"] = [
                p.to_dict() for p in sorted(
                    self.partitions,
                    key=lambda item: (-item.volume_m3, item.x_mm, item.y_mm, item.z_mm, item.partition_id),
                )[:10]
            ]
            payload["largest_partition"] = payload["top_partitions"][0] if payload["top_partitions"] else None
        else:
            payload["top_partitions"] = []
            payload["largest_partition"] = None
        return payload
