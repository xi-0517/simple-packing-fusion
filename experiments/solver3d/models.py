"""Core data models for the independent 3D packing prototype.

This package is additive.  It never edits ``n_layer.py``, ``validator.py`` or
the Canonical Plan lifecycle.  Its output is always a *candidate*; legality is
decided by the existing production Validator through ``adapter.py``.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping


@dataclass(frozen=True)
class Box3D:
    """One physical cargo package normalised for 3D search."""

    cargo_id: str
    length_mm: float
    width_mm: float
    height_mm: float
    can_rotate_90: bool = True
    gross_weight_kg: float | None = None
    net_weight_kg: float | None = None
    planning_mass_kg: float | None = None
    mass_basis: str = "missing"
    stackable: bool = False
    stackable_known: bool = False
    fragile: bool = False
    max_top_load_kg: float | None = None
    max_stack_layers: int | None = None
    min_stack_layers: int | None = None
    exact_stack_layers: int | None = None
    source_line_id: str | None = None
    raw: Mapping[str, Any] = field(default_factory=dict)
    invalid_dims: bool = False

    @property
    def volume_mm3(self) -> float:
        return max(0.0, self.length_mm) * max(0.0, self.width_mm) * max(0.0, self.height_mm)

    @property
    def base_area_mm2(self) -> float:
        return max(0.0, self.length_mm) * max(0.0, self.width_mm)

    def orientation(self, rotated: bool) -> "Orientation":
        if rotated:
            return Orientation(self.width_mm, self.length_mm, self.height_mm, True)
        return Orientation(self.length_mm, self.width_mm, self.height_mm, False)

    def orientations(self) -> tuple["Orientation", ...]:
        """Allowed non-inverted orientations.

        The production contract only stores horizontal yaw (``rotated``) and
        the Validator rejects any other dimension tuple.  Vertical tipping is
        therefore not offered here rather than faked; this is an explicit
        capability limit, not an omission.
        """
        base = self.orientation(False)
        if not self.can_rotate_90 or abs(self.length_mm - self.width_mm) < 0.5:
            return (base,)
        return (base, self.orientation(True))

    @property
    def mass_for_planning(self) -> float | None:
        if self.planning_mass_kg is not None:
            return self.planning_mass_kg
        if self.gross_weight_kg is not None:
            return self.gross_weight_kg
        return self.net_weight_kg


@dataclass(frozen=True)
class Orientation:
    length_mm: float
    width_mm: float
    height_mm: float
    rotated: bool


@dataclass(frozen=True)
class Space3D:
    """Axis-aligned free or occupied box [x0,x1) × [y0,y1) × [z0,z1)."""

    x0: float
    y0: float
    z0: float
    x1: float
    y1: float
    z1: float

    @property
    def dx(self) -> float:
        return max(0.0, self.x1 - self.x0)

    @property
    def dy(self) -> float:
        return max(0.0, self.y1 - self.y0)

    @property
    def dz(self) -> float:
        return max(0.0, self.z1 - self.z0)

    @property
    def volume(self) -> float:
        return self.dx * self.dy * self.dz

    @property
    def key(self) -> tuple[float, float, float, float, float, float]:
        return (round(self.x0, 4), round(self.y0, 4), round(self.z0, 4),
                round(self.x1, 4), round(self.y1, 4), round(self.z1, 4))

    def overlaps(self, other: "Space3D", eps: float = 0.5) -> bool:
        return (
            self.x0 < other.x1 - eps and self.x1 > other.x0 + eps
            and self.y0 < other.y1 - eps and self.y1 > other.y0 + eps
            and self.z0 < other.z1 - eps and self.z1 > other.z0 + eps
        )

    def contains(self, other: "Space3D", eps: float = 0.5) -> bool:
        return (
            other.x0 >= self.x0 - eps and other.y0 >= self.y0 - eps
            and other.z0 >= self.z0 - eps
            and other.x1 <= self.x1 + eps and other.y1 <= self.y1 + eps
            and other.z1 <= self.z1 + eps
        )

    def can_fit(self, l: float, w: float, h: float, eps: float = 0.5) -> bool:
        return self.dx + eps >= l and self.dy + eps >= w and self.dz + eps >= h


@dataclass
class Placement3D:
    cargo_id: str
    x: float
    y: float
    z: float
    length_mm: float
    width_mm: float
    height_mm: float
    rotated: bool
    tier: int = 0
    support_below: list[str] = field(default_factory=list)
    mass_basis: str = "missing"
    gross_weight_kg: float | None = None
    planning_mass_kg: float | None = None
    block_id: str = ""
    source_line_id: str | None = None

    @property
    def top_z(self) -> float:
        return self.z + self.height_mm

    @property
    def space(self) -> Space3D:
        return Space3D(self.x, self.y, self.z,
                       self.x + self.length_mm, self.y + self.width_mm,
                       self.z + self.height_mm)

    def to_dict(self) -> dict[str, Any]:
        return {
            "cargo_id": self.cargo_id,
            "x": round(self.x, 3), "y": round(self.y, 3), "z": round(self.z, 3),
            "length_mm": round(self.length_mm, 3),
            "width_mm": round(self.width_mm, 3),
            "height_mm": round(self.height_mm, 3),
            "rotated": bool(self.rotated),
            "tier": int(self.tier),
            "support_below": list(self.support_below),
            "mass_basis": self.mass_basis,
            "gross_weight_kg": self.gross_weight_kg,
            "planning_mass_kg": self.planning_mass_kg,
            "block_id": self.block_id,
            "source_line_id": self.source_line_id,
        }


@dataclass(frozen=True)
class SearchConfig:
    """Bounded search settings.  No Beam Search or DRL is enabled by default."""

    strategy: str = "ems"          # ems | extreme_points | compare
    time_limit_s: float = 5.0
    max_nodes: int = 4000
    max_attempts: int = 8
    top_k: int = 5
    seed: int = 1
    order_variants: tuple[str, ...] = (
        "volume_desc", "base_desc", "height_desc", "original",
    )
    include_priority: bool = True
    allow_rotate: bool = True
    hard_height_limit_mm: float | None = None
    preferred_height_mm: float | None = None
    support_ratio_threshold: float = 1.0
    require_verified_stack_data: bool = True
    stack_compatibility: Mapping[str, Any] = field(default_factory=dict)
    group_prefixes: tuple[str, ...] = ()
    same_size: Mapping[str, Any] = field(default_factory=dict)
    enforce_exact_layers: bool = True

    def public_dict(self) -> dict[str, Any]:
        return {
            "strategy": self.strategy,
            "time_limit_s": self.time_limit_s,
            "max_nodes": self.max_nodes,
            "max_attempts": self.max_attempts,
            "top_k": self.top_k,
            "seed": self.seed,
            "order_variants": list(self.order_variants),
            "allow_rotate": self.allow_rotate,
            "hard_height_limit_mm": self.hard_height_limit_mm,
            "preferred_height_mm": self.preferred_height_mm,
            "support_ratio_threshold": self.support_ratio_threshold,
            "require_verified_stack_data": self.require_verified_stack_data,
            "enforce_exact_layers": self.enforce_exact_layers,
            "search_type": "bounded_multi_start_constructive",
        }


@dataclass
class CandidateSolution:
    """One legal-for-review 3D candidate.  NOT an authoritative plan."""

    strategy: str
    seed: int
    order_variant: str
    placements: list[Placement3D]
    unplaced: list[dict[str, Any]]
    elapsed_s: float
    nodes: int
    anchors_generated: int
    search_meta: dict[str, Any] = field(default_factory=dict)
    constraint_checks: dict[str, Any] = field(default_factory=dict)
    metrics: dict[str, Any] = field(default_factory=dict)
    validator: dict[str, Any] = field(default_factory=dict)
    solver3d_version: str = "v4.1-solver3d-1"
    is_authoritative_plan: bool = False

    @property
    def placed_count(self) -> int:
        return len(self.placements)

    def layout_signature(self) -> tuple[Any, ...]:
        return tuple(sorted(
            (p.cargo_id, round(p.x, 1), round(p.y, 1), round(p.z, 1),
             round(p.length_mm, 1), round(p.width_mm, 1), round(p.height_mm, 1),
             bool(p.rotated))
            for p in self.placements))

    @property
    def validator_passed(self) -> bool:
        return bool(self.validator.get("passed"))

    @property
    def delivery_eligible(self) -> bool:
        return bool(self.validator.get("delivery_eligible"))

    def to_dict(self, *, include_placements: bool = True) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "strategy": self.strategy,
            "seed": self.seed,
            "order_variant": self.order_variant,
            "placed_count": self.placed_count,
            "unplaced": list(self.unplaced),
            "elapsed_s": round(self.elapsed_s, 4),
            "nodes": self.nodes,
            "anchors_generated": self.anchors_generated,
            "search_meta": dict(self.search_meta),
            "constraint_checks": dict(self.constraint_checks),
            "metrics": dict(self.metrics),
            "validator": dict(self.validator),
            "validator_passed": self.validator_passed,
            "delivery_eligible": self.delivery_eligible,
            "is_authoritative_plan": False,
            "solver3d_version": self.solver3d_version,
        }
        if include_placements:
            payload["placements"] = [p.to_dict() for p in self.placements]
        return payload
