"""V4 Phase C — Simple Block Generation + Generic Block Generation.

A *block* is a temporary search object grouping several physical packages that
share a footprint (simple block) or a compatible footprint (generic block).  A
block is NEVER a new package_id: each member keeps its own identity, mass,
orientation and piece count, and is expanded to its own placement at output.

Design rules (from the V4 task book):
  * simple block: identical length×width (+ same orientation class), stacked
    vertically into a cuboid.  Each member stays individually traceable.
  * generic block: near-compatible footprints (论文 E 98% volume threshold is a
    reference experiment parameter, NOT a production rule), stacked into a
    cuboid; group-level constraints (layer, support, mass) are checked and any
    block that would change piece count / customer rule / authorised splitting
    semantics is rejected.
  * Block height = sum of member heights; footprint = member footprint.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class Block:
    """A search-only group of physical packages treated as one cuboid."""
    members: list[Any]                 # CargoPackage objects, input order
    length_mm: float
    width_mm: float
    height_mm: float                   # stacked height
    kind: str                          # 'simple' | 'generic' | 'single'
    layer_count: int = 1
    meta: dict[str, Any] = field(default_factory=dict)

    @property
    def size_key(self) -> tuple[float, float]:
        return (round(self.length_mm, 1), round(self.width_mm, 1))

    @property
    def volume_mm3(self) -> float:
        return self.length_mm * self.width_mm * self.height_mm

    def ids(self) -> list[str]:
        return [str(getattr(m, "cargo_id", "")) for m in self.members]


def _dims(p: Any) -> tuple[float | None, float | None, float | None]:
    return (getattr(p, "length_mm", None), getattr(p, "width_mm", None),
            getattr(p, "height_mm", None))


def _valid(p: Any) -> bool:
    l, w, h = _dims(p)
    return bool(l and w and h and min(l, w, h) > 0)


def _footprint(p: Any) -> tuple[float, float]:
    """Canonical (min, max) footprint so 90°-equivalent boxes group together."""
    l, w, _ = _dims(p)
    return (min(l, w), max(l, w))


def simple_blocks(packages: list[Any], *, max_block_layers: int = 4,
                  min_block_size: int = 2) -> list[Block]:
    """Group packages with identical (orientation-canonical) footprint.

    Members stack vertically; one block occupies one floor cell.  A singleton
    is emitted as a ``single`` block so the placer has a uniform input type.
    Only packages whose stacking is not explicitly refused are grouped.
    """
    buckets: dict[tuple[float, float], list[Any]] = {}
    singles: list[Any] = []
    for p in packages:
        if not _valid(p):
            singles.append(p)            # invalid dims -> leave for unplaced
            continue
        if getattr(p, "stackable", False) is False and getattr(p, "stackable_known", False):
            singles.append(p)            # explicitly non-stackable
            continue
        buckets.setdefault(_footprint(p), []).append(p)

    out: list[Block] = []
    for fp, members in buckets.items():
        # stable order = input order (deterministic)
        for i in range(0, len(members), max_block_layers):
            chunk = members[i:i + max_block_layers]
            if len(chunk) < min_block_size:
                for p in chunk:
                    out.append(Block([p], fp[0], fp[1],
                                     _dims(p)[2] or 0, "single"))
                continue
            heights = [_dims(p)[2] for p in chunk]
            # Canonical footprint (min,max) is used for grouping, but the actual
            # placed footprint must match at least one member's real orientation;
            # the placer tries both orientations and validates against each
            # member's CargoPackage.  Store the raw first member dims.
            l0, w0, _ = _dims(chunk[0])
            out.append(Block(
                chunk, l0, w0, float(sum(heights)), "simple",
                layer_count=len(chunk),
                meta={"footprint_canonical": fp, "heights_mm": heights},
            ))
    for p in singles:
        if _valid(p):
            l, w, h = _dims(p)
            out.append(Block([p], l, w, h, "single"))
        else:
            out.append(Block([p], 0, 0, 0, "single",
                             meta={"invalid_dimensions": True}))
    return out


def generic_blocks(packages: list[Any], *, volume_ratio: float = 0.98,
                   max_block_layers: int = 4,
                   min_block_size: int = 2) -> list[Block]:
    """Group near-compatible footprints (论文 E reference threshold).

    ``volume_ratio`` is a SEARCH parameter only.  A candidate merge is refused
    if it would change piece count, alter a declared layer requirement, or
    require unauthorised splitting.  Per-member identity is always preserved.
    """
    def compatible(fp_a: tuple[float, float], fp_b: tuple[float, float]) -> bool:
        area_a = fp_a[0] * fp_a[1]
        area_b = fp_b[0] * fp_b[1]
        if area_a <= 0 or area_b <= 0:
            return False
        sm, lg = (area_a, area_b) if area_a <= area_b else (area_b, area_a)
        return sm / lg >= volume_ratio

    remaining = [p for p in packages if _valid(p)]
    invalid = [p for p in packages if not _valid(p)]
    # Sort by descending floor area for a deterministic greedy grouping.
    remaining.sort(key=lambda p: -(_footprint(p)[0] * _footprint(p)[1]))
    used: set[int] = set()
    out: list[Block] = []

    for i, seed in enumerate(remaining):
        if i in used:
            continue
        fp = _footprint(seed)
        group = [seed]
        used.add(i)
        for j in range(i + 1, len(remaining)):
            if j in used or len(group) >= max_block_layers:
                continue
            cand = remaining[j]
            # Refuse merges that would violate a declared layer requirement or
            # touch an unauthorised split.  These are conservative guardrails.
            if getattr(cand, "exact_stack_layers", None) or getattr(
                    cand, "min_stack_layers", None) or getattr(
                    cand, "p_sales_exact_two_layers", False):
                continue
            if compatible(fp, _footprint(cand)):
                group.append(cand)
                used.add(j)
        l0, w0, _ = _dims(group[0])
        heights = [_dims(p)[2] for p in group]
        if len(group) >= min_block_size:
            out.append(Block(
                group, l0, w0, float(sum(heights)), "generic",
                layer_count=len(group),
                meta={"volume_ratio": volume_ratio, "heights_mm": heights},
            ))
        else:
            for p in group:
                l, w, h = _dims(p)
                out.append(Block([p], l, w, h, "single"))
    for p in invalid:
        out.append(Block([p], 0, 0, 0, "single",
                         meta={"invalid_dimensions": True}))
    return out
