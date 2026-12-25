"""V5.1.1 TD1 — single isolated adapter for 2D MaxRects local repair.

All direct dependencies on the protected ``app.services.loading.n_layer``
private helpers (``_split_free``, ``_prune``, ``_placement_score``) are
concentrated in THIS module and nowhere else in ``hybrid/``.  No copy of the
MaxRects implementation is introduced: the adapter delegates to the mature
production helpers and validates their input/output contract.

Dependency declaration (MITIGATED / PARTIAL, not eliminated):
    upstream: app.services.loading.n_layer._split_free / _prune / _placement_score
    status:   protected core is read-only; if its private signatures change,
              this adapter is the single place to update.
"""
from __future__ import annotations

from typing import Any, Iterable

# The ONLY import of n_layer private helpers in the Hybrid package.
from app.services.loading.n_layer import _placement_score, _prune, _split_free
from experiments.solver3d.constraints import EPS
from experiments.solver3d.models import Box3D, Placement3D, SearchConfig

ADAPTER_VERSION = "v5.1.1-2d-local-repair-adapter-1"
PROTECTED_UPSTREAM = (
    "app.services.loading.n_layer._split_free",
    "app.services.loading.n_layer._prune",
    "app.services.loading.n_layer._placement_score",
)
HEURISTICS = ("bssf", "baf", "bl", "bssf_long")
DEFAULT_HEURISTICS = ("bssf", "baf", "bl")
EPS_2D = 1.0


def validate_free_rects(rects: Iterable[tuple[float, float, float, float]],
                        length_mm: float, width_mm: float) -> list[tuple[float, float, float, float]]:
    """Validate x, y, w, h free rectangles against container bounds."""
    out: list[tuple[float, float, float, float]] = []
    for r in rects:
        x, y, w, h = (float(v) for v in r)
        if w <= EPS or h <= EPS or x < -EPS or y < -EPS:
            raise ValueError(f"invalid free rectangle: {r}")
        if x + w > length_mm + EPS_2D or y + h > width_mm + EPS_2D:
            raise ValueError(f"free rectangle outside container: {r}")
        out.append((x, y, w, h))
    return out


def split_and_prune(free: list[tuple[float, float, float, float]],
                    rect: tuple[float, float, float, float],
                    *, length_mm: float, width_mm: float
                    ) -> list[tuple[float, float, float, float]]:
    """Split one placed footprint out of the free list and prune dominated ones."""
    validate_free_rects(free, length_mm, width_mm)
    x, y, w, h = (float(v) for v in rect)
    if w <= EPS or h <= EPS:
        raise ValueError(f"invalid placed footprint: {rect}")
    if x < -EPS or y < -EPS or x + w > length_mm + EPS_2D or y + h > width_mm + EPS_2D:
        raise ValueError(f"placed footprint outside container: {rect}")
    return validate_free_rects(_prune(_split_free(free, (x, y, w, h))), length_mm, width_mm)


def score_placement(heuristic: str, fw: float, fh: float,
                    bw: float, bh: float, fx: float, fy: float) -> tuple:
    """MaxRects comparison key (lower is better) from the protected helper."""
    if heuristic not in HEURISTICS:
        raise ValueError(f"unsupported 2D heuristic: {heuristic}")
    return tuple(_placement_score(heuristic, fw, fh, bw, bh, fx, fy))


def free_floor_rects(placements: Iterable[Placement3D], profile: Any
                     ) -> list[tuple[float, float, float, float]]:
    """Free floor rectangles after subtracting all ground-level footprints."""
    L = float(profile.internal_length_mm)
    W = float(profile.internal_width_mm)
    free = [(0.0, 0.0, L, W)]
    ground = sorted(
        ((p.x, p.y, p.length_mm, p.width_mm) for p in placements if p.z <= EPS),
        key=lambda r: (r[1], r[0]),
    )
    for rect in ground:
        free = split_and_prune(free, rect, length_mm=L, width_mm=W)
    return free


def validate_proposal(proposal: list[tuple[Box3D, float, float, float, bool]],
                      boxes: dict[str, Box3D], profile: Any, config: SearchConfig
                      ) -> None:
    """Contract check: identity, rotation, footprint and container bounds."""
    L, W = float(profile.internal_length_mm), float(profile.internal_width_mm)
    H = config.hard_height_limit_mm or float(profile.internal_height_mm)
    seen: set[str] = set()
    for box, x, y, rotated in proposal:
        if box.cargo_id not in boxes or boxes[box.cargo_id] is not box:
            raise ValueError(f"proposal identity mismatch: {box.cargo_id}")
        if box.cargo_id in seen:
            raise ValueError(f"duplicate cargo in 2D proposal: {box.cargo_id}")
        seen.add(box.cargo_id)
        if rotated and not box.can_rotate_90:
            raise ValueError(f"rotation not allowed: {box.cargo_id}")
        o = box.orientation(rotated)
        if o.height_mm > H + EPS_2D:
            raise ValueError(f"height exceeds limit: {box.cargo_id}")
        if x < -EPS or y < -EPS or x + o.length_mm > L + EPS_2D or y + o.width_mm > W + EPS_2D:
            raise ValueError(f"2D proposal outside container: {box.cargo_id}")
    if seen - set(boxes):
        raise ValueError("proposal introduced unknown cargo ids")


def floor_proposals(boxes: list[Box3D], free: list[tuple[float, float, float, float]],
                    profile: Any, config: SearchConfig,
                    *, orders: tuple[Any, ...] | None = None,
                    heuristics: tuple[str, ...] = DEFAULT_HEURISTICS,
                    ) -> list[list[tuple[Box3D, float, float, float, bool]]]:
    """Generate 2D MaxRects floor proposals and validate every returned contract."""
    L, W = float(profile.internal_length_mm), float(profile.internal_width_mm)
    H = config.hard_height_limit_mm or float(profile.internal_height_mm)
    box_map = {b.cargo_id: b for b in boxes}
    validate_free_rects(free, L, W)
    if any(h not in HEURISTICS for h in heuristics):
        raise ValueError(f"unsupported heuristics: {heuristics}")
    order_funcs = orders or (
        lambda b: (-b.volume_mm3, -b.base_area_mm2, b.cargo_id),
        lambda b: (-b.base_area_mm2, -b.height_mm, b.cargo_id),
        lambda b: (-b.height_mm, -b.volume_mm3, b.cargo_id),
    )
    out: list[list[tuple[Box3D, float, float, float, bool]]] = []
    for key in order_funcs:
        ordered = sorted(boxes, key=key)
        for heuristic in heuristics:
            cur_free = list(free)
            proposal: list[tuple[Box3D, float, float, float, bool]] = []
            for box in ordered:
                if box.invalid_dims:
                    continue
                from .operators import _feasible_orientations

                best = None
                for o in _feasible_orientations(box, profile, config):
                    if o.height_mm > H + EPS_2D:
                        continue
                    for fx, fy, fw, fh in cur_free:
                        if o.length_mm > fw + EPS_2D or o.width_mm > fh + EPS_2D:
                            continue
                        score = score_placement(heuristic, fw, fh, o.length_mm, o.width_mm, fx, fy)
                        if best is None or score < best[0]:
                            best = (score, fx, fy, o.rotated, o.length_mm, o.width_mm)
                if best is None:
                    continue
                _, x, y, rotated, l, w = best
                cur_free = split_and_prune(cur_free, (x, y, l, w), length_mm=L, width_mm=W)
                proposal.append((box, x, y, rotated))
            if proposal:
                validate_proposal(proposal, box_map, profile, config)
                out.append(proposal)
    return out


def adapter_contract() -> dict[str, Any]:
    return {
        "adapter_version": ADAPTER_VERSION,
        "protected_upstream": list(PROTECTED_UPSTREAM),
        "dependency_status": "MITIGATED_PARTIAL",
        "eliminated": False,
        "note": "私有方法依赖已集中到本适配层并加契约校验；因 n_layer.py 受保护，未复制或重写 MaxRects 实现。",
    }
