"""Prove that a load cannot fit, instead of reporting that the solver gave up.

``INFEASIBLE`` and ``SEARCH_INCOMPLETE`` are different statements.  The first says
no arrangement exists; the second says this heuristic did not find one.  A
heuristic that ran out of time is not evidence of impossibility, and labelling it
as such tells the operator to re-book cargo that would in fact fit.

One thing that *is* provable cheaply: floor area.  Every package either stands on
the floor or on top of another package, and the packages that stand on the floor
must not overlap.  So the floor area a load needs is at least the sum of the
footprint areas of the packages at the bottom of each stack -- and which
packages may stand on which is governed by rules the solver already enforces
(mass never increases upward, volume never increases upward, the upper footprint
must be fully supported, the stack must not exceed the height cap).

This module answers "what is the smallest floor area any legal arrangement
needs", exactly, by trying every legal stacking over the cargo.  Comparing that
number with the container floor turns "9 of 10 placed" into either a proof or an
honest admission:

* bound > floor  -> no arrangement exists.  ``INFEASIBLE``, with the stack
  partition that achieves the bound and the size of the deficit.
* bound <= floor -> the search came up short, and this module says so.  It does
  not claim the load fits; it refuses to claim it cannot.

The bound is on area only.  It says nothing about shape, so a bound that fits is
still not a promise -- which is why it is only ever used in the negative
direction.
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass, field

from .weight_semantics import planning_mass

#: A millimetre of slack, so "exactly equal" does not fail on float noise.
_EPS = 1e-6
#: Stacks deeper than this are not worth enumerating; the height cap stops
#: them long before, and the guard keeps a pathological sheet finite.
_MAX_LAYERS = 6


def _footprints(package) -> list[tuple[float, float]]:
    """The two in-plane footprints, rotation allowed."""
    l = float(package.length_mm or 0)
    w = float(package.width_mm or 0)
    if l <= 0 or w <= 0:
        return []
    return [(l, w)] if abs(l - w) < _EPS else [(l, w), (w, l)]


def _holds(base, upper) -> bool:
    """Whether ``upper`` can stand fully supported on ``base``.

    Both boxes are axis-aligned on the same stack, so a footprint fits when each
    side of the upper box is no larger than the matching side of the lower one,
    in one of the four in-plane rotations.
    """
    for bl, bw in _footprints(base):
        for ul, uw in _footprints(upper):
            if ul <= bl + _EPS and uw <= bw + _EPS:
                return True
    return False


def _stack_height_ok(members: list, height_limit: float | None) -> bool:
    if height_limit is None:
        return True
    total = sum(float(p.height_mm or 0) for p in members)
    return total <= height_limit + _EPS


def _ordered(members: list) -> bool:
    """Mass and volume never increase from bottom to top."""
    for lower, upper in zip(members, members[1:]):
        low_mass = planning_mass(lower)
        up_mass = planning_mass(upper)
        if low_mass is None or up_mass is None:
            return False
        if up_mass > low_mass + _EPS:
            return False
        if _volume(upper) > _volume(lower) + 1e-9:
            return False
    for lower, upper in zip(members, members[1:]):
        if not _holds(lower, upper):
            return False
    return True


def _volume(package) -> float:
    return ((float(package.length_mm or 0) * float(package.width_mm or 0)
             * float(package.height_mm or 0)) / 1e9)


def _legal_orders(members: list, height_limit: float | None) -> list | None:
    """One legal bottom-to-top order for this set, or ``None``.

    The height sum is checked before any permutation: it is the cheapest reason
    a set of boxes cannot be one stack, and skipping the permutations when it
    already fails is what keeps the enumeration over ten packages quick.
    """
    if len(members) > _MAX_LAYERS:
        return None
    if height_limit is not None:
        if sum(float(p.height_mm or 0) for p in members) > height_limit + _EPS:
            return None
    for order in itertools.permutations(members):
        if _ordered(list(order)):
            return list(order)
    return None


@dataclass
class FloorBound:
    """The smallest floor area any legal arrangement needs, and why."""

    required_area_m2: float
    available_area_m2: float
    fits_by_area: bool
    deficit_m2: float
    stacks: list[dict] = field(default_factory=list)
    unstackable_ids: list[str] = field(default_factory=list)
    note: str = ""
    complete: bool = True

    def to_dict(self) -> dict:
        return {
            "required_area_m2": round(self.required_area_m2, 4),
            "available_area_m2": round(self.available_area_m2, 4),
            "fits_by_area": self.fits_by_area,
            "deficit_m2": round(self.deficit_m2, 4),
            "stacks": self.stacks,
            "unstackable_ids": self.unstackable_ids,
            "note": self.note,
            "complete": self.complete,
        }

    def proof(self) -> str | None:
        """A sentence the operator can act on, or ``None`` when nothing is proven."""
        if self.fits_by_area or not self.complete:
            return None
        count = sum(stack["layers"] for stack in self.stacks) or len(self.unstackable_ids)
        return (
            f"底面面积不足：按当前约束（上层不重于下层、不高于下层、需完全支撑），"
            f"这批 {count} 件货最少需要 {self.required_area_m2:.2f} m² 箱底，"
            f"实际可用 {self.available_area_m2:.2f} m²，缺 {self.deficit_m2:.2f} m²；"
            "因此任何合法摆放都无法把全部货物放进该箱型，"
            "缺口只能通过换更大箱型或减少件数解决。"
        )


def floor_area_bound(packages: list, container, *,
                     height_limit: float | None = None,
                     min_support_ratio: float = 1.0) -> FloorBound:
    """Exact minimum floor area over all legal stackings.

    ``min_support_ratio`` below 1 is deliberately treated as 1: partial support
    means an upper box may overhang, which changes the geometry in ways a
    footprint-area sum cannot express.  Rather than silently under-count, the
    result is marked incomplete and no proof is issued.
    """
    items = list(packages)
    available = (float(container.internal_length_mm) * float(container.internal_width_mm)) / 1e6
    limit = height_limit if height_limit is not None else float(container.internal_height_mm)
    if min_support_ratio < 1.0 - _EPS:
        return FloorBound(0.0, available, True, 0.0, complete=False,
                          note="允许局部支撑时无法用面积下界证明不可行，已放弃判定")

    # Index the cargo; anything without usable dimensions cannot be bounded.
    usable = [p for p in items if p.length_mm and p.width_mm and p.height_mm]
    missing = [p for p in items if p not in usable]
    if missing:
        return FloorBound(0.0, available, True, 0.0, complete=False,
                          unstackable_ids=[getattr(p, "cargo_id", "?") for p in missing],
                          note="存在尺寸缺失的包装，面积下界不适用")

    n = len(usable)
    if n == 0:
        return FloorBound(0.0, available, True, 0.0)
    if n > 14:
        return FloorBound(0.0, available, True, 0.0, complete=False,
                          note="件数超过面积下界的枚举上限，未判定")

    # Exact set-partition DP over bitmasks.  ``best[mask]`` is the cheapest
    # total floor area for the packages in ``mask``; ``choice[mask]`` is the
    # stack that was put down first, and ``order_of[mask]`` records its legal
    # bottom-to-top order so the answer can be shown rather than asserted.
    best: dict[int, float] = {0: 0.0}
    choice: dict[int, int] = {}
    order_of: dict[int, list] = {}
    full = (1 << n) - 1
    for mask in range(1, full + 1):
        low = mask & -mask
        low_index = low.bit_length() - 1
        rest = mask ^ low
        sub = rest
        best_total = float("inf")
        best_subset = None
        while True:
            subset = sub | low
            if subset not in order_of:
                members = [usable[i] for i in range(n) if subset & (1 << i)]
                order = _legal_orders(members, limit)
                order_of[subset] = order
            order = order_of[subset]
            if order is not None:
                base_package = order[0]
                area = float(base_package.length_mm) * float(base_package.width_mm) / 1e6
                prev = best.get(mask ^ subset)
                if prev is not None:
                    total = prev + area
                    if total < best_total - _EPS:
                        best_total = total
                        best_subset = subset
            if sub == 0:
                break
            sub = (sub - 1) & rest
        if best_subset is not None:
            best[mask] = best_total
            choice[mask] = best_subset
        _ = low_index  # kept for readability of the subset enumeration

    if full not in best:
        return FloorBound(0.0, available, True, 0.0, complete=False,
                          note="没有找到合法的堆叠划分，面积下界未判定")

    required = best[full]
    stacks: list[dict] = []
    mask = full
    while mask:
        subset = choice[mask]
        order = order_of[subset]
        base = order[0]
        stacks.append({
            "base_id": getattr(base, "cargo_id", "?"),
            "members": [getattr(p, "cargo_id", "?") for p in order],
            "layers": len(order),
            "height_mm": round(sum(float(p.height_mm or 0) for p in order), 1),
            "base_area_m2": round(float(base.length_mm) * float(base.width_mm) / 1e6, 4),
        })
        mask ^= subset
    unstacked: list[str] = []
    deficit = max(0.0, required - available)
    return FloorBound(
        required_area_m2=required,
        available_area_m2=available,
        fits_by_area=required <= available + _EPS,
        deficit_m2=deficit,
        stacks=stacks,
        unstackable_ids=unstacked,
        note="面积下界由全部合法堆叠划分枚举得出，仅用于证明不可行；可行时它不构成可行性结论",
    )
