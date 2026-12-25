"""Floor packing of whole stacks into containers.

Each stack is placed as one rigid block -- its outer footprint is what occupies
floor space, while the *contact* geometry inside the stack stays exactly as
built in ``stacking``.  Treating the outer rectangle as the support area would
be wrong and is never done: the outer rectangle only reserves space.

Fill comes first: the candidate that loads the most packages wins.  Balance is
only a tie-break between candidates that load the same number of packages, and
it is a *ranking*, not a pass/fail threshold -- no operating tolerance has been
approved, so the numbers are reported and no "balanced" claim is invented here.

Heuristic, stated plainly: within a 500 mm band measured from the loading end,
the position that best equalises left/right mass is preferred.  That is a
deterministic tie-break, not an optimiser.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ..loading.container_specs import ContainerProfile
from .models import Stack
from .rules import EPS, ORDER_VARIANTS

#: Lateral-balance tie-break band, in millimetres.  Purely a search parameter:
#: it does not appear in any verdict.
BALANCE_BAND_MM = 500.0


@dataclass
class PlacedStack:
    stack: Stack
    container_index: int
    x: float
    y: float
    rotated: bool

    @property
    def length_mm(self) -> float:
        """Footprint along x *as placed* (the stack may be turned 90°)."""
        return self.stack.footprint_w_mm if self.rotated else self.stack.footprint_l_mm

    @property
    def width_mm(self) -> float:
        return self.stack.footprint_l_mm if self.rotated else self.stack.footprint_w_mm


@dataclass
class ContainerLoad:
    index: int
    placements: list[PlacedStack] = field(default_factory=list)
    mass_kg: float = 0.0
    unknown_mass_count: int = 0
    floor_area_mm2: float = 0.0


@dataclass
class PackAttempt:
    variant: str
    loads: list[ContainerLoad]
    unplaced: list[tuple[Stack, str]]
    placed_package_count: int
    balance_key: tuple[float, float]


def _height_limit(container: ContainerProfile) -> float:
    """Usable stack height: the smaller of internal height and door height.

    A stack has to pass the door as a unit, so the door opening is a real
    ceiling here, not a note.  The value is reported alongside the result.
    """
    return float(min(container.internal_height_mm, container.door_height_mm))


def _orientations(stack: Stack) -> list[bool]:
    if stack.rotatable and abs(stack.footprint_l_mm - stack.footprint_w_mm) > EPS:
        return [False, True]
    return [False]


def _candidates(placed: list[PlacedStack], container: ContainerProfile,
                length: float, width: float) -> list[tuple[float, float]]:
    """Bottom-left candidate corners in the current (loading-end) coordinate space."""
    limit_l = float(container.internal_length_mm)
    limit_w = float(container.internal_width_mm)
    points = {(0.0, 0.0)}
    for item in placed:
        points.add((item.x + item.length_mm, item.y))
        points.add((item.x, item.y + item.width_mm))
        points.add((0.0, item.y + item.width_mm))
    result = []
    for x, y in sorted(points, key=lambda p: (round(p[0], 3), round(p[1], 3))):
        if x < -EPS or y < -EPS:
            continue
        if x + length > limit_l + EPS or y + width > limit_w + EPS:
            continue
        result.append((round(x, 3), round(y, 3)))
    return result


def _overlaps(placed: list[PlacedStack], x: float, y: float,
              length: float, width: float) -> bool:
    for item in placed:
        other_l = item.length_mm
        other_w = item.width_mm
        if (x < item.x + other_l - EPS and x + length > item.x + EPS
                and y < item.y + other_w - EPS and y + width > item.y + EPS):
            return True
    return False


def _lateral_penalty(placed: list[PlacedStack], container: ContainerProfile,
                     y: float, width: float, mass: float | None) -> float:
    """How far a candidate pushes the left/right split away from even."""
    if not mass:
        return 0.0
    mid = float(container.internal_width_mm) / 2
    left = right = 0.0
    for item in placed:
        value = item.stack.total_weight_kg or 0.0
        share = _left_share(item.y, item.width_mm, mid)
        left += value * share
        right += value * (1 - share)
    share = _left_share(y, width, mid)
    left += mass * share
    right += mass * (1 - share)
    total = left + right
    return round(abs(left - right) / total, 6) if total > 0 else 0.0


def _left_share(y: float, width: float, mid: float) -> float:
    share = max(0.0, min(y + width, mid) - max(y, 0.0))
    return min(1.0, max(0.0, share / max(width, 1e-9)))


def _order(stacks: list[Stack], variant: str) -> list[Stack]:
    def weight_of(item: Stack) -> float:
        return item.total_weight_kg or 0.0

    if variant == "length_desc":
        return sorted(stacks, key=lambda s: (-max(s.footprint_l_mm, s.footprint_w_mm),
                                             -s.footprint_area_mm2, s.stack_id))
    if variant == "weight_desc":
        return sorted(stacks, key=lambda s: (-weight_of(s), -s.footprint_area_mm2, s.stack_id))
    if variant == "height_desc":
        return sorted(stacks, key=lambda s: (-s.height_mm, -s.footprint_area_mm2, s.stack_id))
    # footprint_desc and fill_from_door share the ordering; only the end they
    # fill from differs.
    return sorted(stacks, key=lambda s: (-s.footprint_area_mm2, -weight_of(s), s.stack_id))


def _fill_one_container(
    pool: list[Stack],
    container: ContainerProfile,
    height_limit: float,
    mirror: bool,
) -> tuple[ContainerLoad, list[Stack]]:
    load = ContainerLoad(index=0)
    remaining = list(pool)
    payload_limit = float(container.max_payload_kg or 0.0)
    door_width = float(container.door_width_mm)

    while True:
        chosen: tuple[Stack, float, float, bool] | None = None
        for stack in remaining:
            if stack.height_mm > height_limit + EPS:
                continue
            mass = stack.total_weight_kg or 0.0
            if payload_limit and load.mass_kg + mass > payload_limit + EPS:
                continue
            best_key: tuple[float, float, float] | None = None
            best: tuple[float, float, bool] | None = None
            for rotated in _orientations(stack):
                length = stack.footprint_w_mm if rotated else stack.footprint_l_mm
                width = stack.footprint_l_mm if rotated else stack.footprint_w_mm
                # A block enters through the door on its shorter edge.
                if min(length, width) > door_width + EPS:
                    continue
                for x, y in _candidates(load.placements, container, length, width):
                    if _overlaps(load.placements, x, y, length, width):
                        continue
                    # Distance from the loading end; equal for both ends because
                    # the mirrored run measures the same way.
                    band = int(x // BALANCE_BAND_MM)
                    key = (
                        float(band),
                        _lateral_penalty(load.placements, container, y, width,
                                         stack.total_weight_kg),
                        y,
                    )
                    if best_key is None or key < best_key:
                        best_key = key
                        best = (x, y, rotated)
            if best is not None:
                chosen = (stack, best[0], best[1], best[2])
                break
        if chosen is None:
            break
        stack, x, y, rotated = chosen
        remaining.remove(stack)
        item = PlacedStack(stack=stack, container_index=load.index, x=round(x, 3),
                           y=round(y, 3), rotated=rotated)
        load.placements.append(item)
        if stack.total_weight_kg is None:
            load.unknown_mass_count += 1
        else:
            load.mass_kg = round(load.mass_kg + stack.total_weight_kg, 3)
        load.floor_area_mm2 = round(
            load.floor_area_mm2 + stack.footprint_area_mm2, 3)
    if mirror:
        # Convert the mirrored run back to the solver's axis convention
        # (x = 0 at the front, +x toward the doors).
        limit = float(container.internal_length_mm)
        for item in load.placements:
            item.x = round(limit - (item.x + item.length_mm), 3)
    return load, remaining


def _reason_for(stack: Stack, container: ContainerProfile, height_limit: float,
                payload_limit: float, remaining_mass: float) -> str:
    if stack.height_mm > height_limit + EPS:
        return "TOO_TALL"
    if min(stack.footprint_l_mm, stack.footprint_w_mm) > float(container.door_width_mm) + EPS:
        return "TOO_WIDE_FOR_DOOR"
    mass = stack.total_weight_kg or 0.0
    if payload_limit and remaining_mass + mass > payload_limit + EPS:
        return "OVER_PAYLOAD"
    return "NO_SPACE"


def attempt_pack(
    stacks: list[Stack],
    container: ContainerProfile,
    max_containers: int,
    variant: str,
) -> PackAttempt:
    height_limit = _height_limit(container)
    remaining = _order(stacks, variant)
    loads: list[ContainerLoad] = []
    for index in range(max(1, max_containers)):
        load, remaining = _fill_one_container(
            remaining, container, height_limit, mirror=(variant == "fill_from_door"))
        load.index = index
        for item in load.placements:
            item.container_index = index
            item.stack.container_index = index
        loads.append(load)
        if not remaining:
            break

    # Anything still unplaced gets the most specific reason we can defend.
    unplaced: list[tuple[Stack, str]] = []
    last = loads[-1] if loads else None
    payload_limit = float(container.max_payload_kg or 0.0)
    used_mass = last.mass_kg if last else 0.0
    for stack in remaining:
        unplaced.append((stack, _reason_for(stack, container, height_limit,
                                            payload_limit, used_mass)))

    placed_count = sum(item.stack.package_count for load in loads for item in load.placements)
    total_mass = sum(load.mass_kg for load in loads)
    left = right = 0.0
    sx = 0.0
    mid_x = float(container.internal_length_mm) / 2
    mid_y = float(container.internal_width_mm) / 2
    for load in loads:
        for item in load.placements:
            mass = item.stack.total_weight_kg or 0.0
            if mass <= 0:
                continue
            share = _left_share(item.y, item.width_mm, mid_y)
            left += mass * share
            right += mass * (1 - share)
            sx += (item.x + item.length_mm / 2) * mass
    if total_mass > 0:
        cg_x = sx / total_mass
        balance_key = (
            round(abs(left - right) / total_mass, 6),
            round(abs(cg_x - mid_x) / max(mid_x, 1e-9), 6),
        )
    else:
        balance_key = (0.0, 0.0)
    return PackAttempt(variant=variant, loads=loads, unplaced=unplaced,
                       placed_package_count=placed_count, balance_key=balance_key)


def solve_stacks(
    stacks: list[Stack],
    container: ContainerProfile,
    max_containers: int = 1,
    variants: tuple[str, ...] = ORDER_VARIANTS,
) -> tuple[PackAttempt, list[dict]]:
    """Try every ordering and keep the best by (packages loaded, balance).

    The comparison is lexicographic on purpose: loading one more package always
    beats a prettier weight distribution, which is what "装满优先" means.
    """
    attempts: list[PackAttempt] = []
    for variant in variants:
        # ``Stack`` carries mutable placement state; reset it before each attempt.
        for stack in stacks:
            stack.container_index = None
            stack.x = stack.y = 0.0
            stack.rotated = False
        attempts.append(attempt_pack(stacks, container, max_containers, variant))
    best = min(
        attempts,
        key=lambda a: (-a.placed_package_count, a.balance_key),
    )
    # The stacks are shared objects: after trying every variant their state
    # belongs to the *last* run, not the winner.  Re-stamp the chosen plan so
    # the report can never print coordinates from a rejected candidate.
    for load in best.loads:
        for item in load.placements:
            item.stack.container_index = load.index
            item.stack.x = item.x
            item.stack.y = item.y
            item.stack.rotated = item.rotated
    summary = [
        {
            "variant": a.variant,
            "placed_package_count": a.placed_package_count,
            "containers_used": sum(1 for load in a.loads if load.placements),
            "balance_key": list(a.balance_key),
            "selected": a.variant == best.variant,
        }
        for a in attempts
    ]
    return best, summary


__all__ = ["solve_stacks", "attempt_pack", "PackAttempt", "PlacedStack", "ContainerLoad"]
