"""Layer-first packing: fill the floor, then build upwards.

This is the third layout strategy of the simple packing module, distinct from
the two already shipped:

* ``stack`` (build_stacks + solve_stacks) grows tall towers first and then lays
  those towers on the floor -- few roots, high stacks, low floor coverage;
* ``flat`` puts every package on the floor as a single layer -- maximum floor
  coverage but a hard floor-area ceiling that can leave cargo unloaded;
* ``layer`` (this module) places as many packages as possible on the floor
  first (maximising floor utilisation), and only when the floor is full does it
  stack the overflow onto the top faces of packages already placed -- while
  still honouring the module's 25 kg rule, full support, height and payload
  limits.  The result keeps a high floor rate *and* uses multiple layers.

Every package is placed one at a time into a container.  A placement is either

1. a new root on the floor (2D bottom-left bin packing), or
2. a child on an existing package's free top face (first-fit), provided the
   whole ancestor chain still satisfies the 25 kg rule.

The trees produced here use the same ``Node`` / ``Stack`` / ``PlacedStack``
types as the other two strategies, so the orchestration layer's independent
verification, metrics, views and exports work unchanged.  Rotation is baked
into each ``Node`` (root included); a ``PlacedStack`` is never rotated as a
whole, which keeps child coordinates in one consistent local frame.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ..loading.container_specs import ContainerProfile
from .models import Node, SimplePackage, Stack, stack_weight
from .packing import ContainerLoad, PackAttempt, PlacedStack, _left_share
from .rules import (
    EPS,
    SUPPORT_EVIDENCE_DECLARED,
    SUPPORT_EVIDENCE_DIMENSION,
    UPPER_LOAD_TOLERANCE_KG,
)
from .stacking import Rect, _first_fit, _record_rejection, _split

#: Deterministic orderings for the layer-first strategy.  The name describes
#: the order in which packages are offered to the *floor*; anything the floor
#: cannot take is offered to top faces.
LAYER_ORDER_VARIANTS = (
    "footprint_desc",
    "weight_desc",
    "length_desc",
)


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------
def _order(packages: list[SimplePackage], variant: str) -> list[SimplePackage]:
    if variant == "weight_desc":
        return sorted(packages, key=lambda p: (-(p.weight_kg or 0.0),
                                               -p.footprint_mm2, p.package_id))
    if variant == "length_desc":
        return sorted(packages, key=lambda p: (-max(p.length_mm or 0, p.width_mm or 0),
                                               -p.footprint_mm2, p.package_id))
    return sorted(packages, key=lambda p: (-p.footprint_mm2,
                                           -(p.weight_kg or 0.0), p.package_id))


def _node_load_limit(node: Node) -> float:
    """The strictest ceiling a node may carry: 25 kg rule and declared top load."""
    limit = (node.package.weight_kg or 0.0) + UPPER_LOAD_TOLERANCE_KG
    declared = node.package.declared_top_load_kg
    if declared is not None and 0 <= declared < limit:
        limit = declared
    return limit


def _walk_with_ancestors(root: Node):
    """Yield ``(node, ancestors)`` with ancestors ordered root-first."""
    def rec(node: Node, ancestors: list[Node]):
        yield node, ancestors
        for child in node.children:
            yield from rec(child, ancestors + [node])
    yield from rec(root, [])


def _floor_candidates(boxes: list[tuple[float, float, float, float]],
                      length: float, width: float,
                      container: ContainerProfile) -> list[tuple[float, float]]:
    points = {(0.0, 0.0)}
    for x, y, l, w in boxes:
        points.add((round(x + l, 3), round(y, 3)))
        points.add((round(x, 3), round(y + w, 3)))
        points.add((0.0, round(y + w, 3)))
    result = []
    for x, y in sorted(points, key=lambda p: (p[1], p[0])):
        if x < -EPS or y < -EPS:
            continue
        if x + length > container.internal_length_mm + EPS:
            continue
        if y + width > container.internal_width_mm + EPS:
            continue
        result.append((x, y))
    return result


def _overlaps(boxes: list[tuple[float, float, float, float]],
              x: float, y: float, length: float, width: float) -> bool:
    for bx, by, bl, bw in boxes:
        if (x < bx + bl - EPS and x + length > bx + EPS
                and y < by + bw - EPS and y + width > by + EPS):
            return True
    return False


def _single_stack(package: SimplePackage, rotated: bool, stack_id: str) -> Stack:
    root = Node(package=package, x=0.0, y=0.0, z=0.0, layer=0, rotated=rotated)
    length, width = root.length_mm, root.width_mm
    evidence = (SUPPORT_EVIDENCE_DECLARED if package.stackable_declared
                else SUPPORT_EVIDENCE_DIMENSION)
    warnings: list[str] = []
    if package.stackable_declared is False:
        warnings.append(f"{package.package_id}: 箱单声明不可堆码，只作单件存放")
    return Stack(
        stack_id=stack_id,
        root=root,
        footprint_l_mm=length,
        footprint_w_mm=width,
        height_mm=root.height_mm,
        total_weight_kg=package.weight_kg if package.weight_known else None,
        support_evidence=evidence,
        warnings=warnings,
    )


# ---------------------------------------------------------------------------
# one container
# ---------------------------------------------------------------------------
@dataclass
class _ContainerFill:
    load: ContainerLoad
    remaining: list[SimplePackage]


def _fill_one_container(
    ordered: list[SimplePackage],
    container: ContainerProfile,
    height_limit: float,
    rejections: list[dict],
    id_start: int,
) -> _ContainerFill:
    load = ContainerLoad(index=0)
    door_width = float(container.door_width_mm)
    payload_limit = float(container.max_payload_kg or 0.0)
    floor_boxes: list[tuple[float, float, float, float]] = []
    free_tops: dict[int, list[Rect]] = {}
    remaining: list[SimplePackage] = []
    stack_no = id_start

    for package in ordered:
        if not package.has_geometry:
            continue  # handled by the orchestrator as MISSING_DIMENSION
        mass = package.weight_kg or 0.0
        if payload_limit and load.mass_kg + mass > payload_limit + EPS:
            remaining.append(package)
            continue

        # -- 1) try the floor ------------------------------------------------
        floor_pick: tuple[float, float, bool] | None = None
        floor_key: tuple[float, float] | None = None
        orientations = (False, True) if package.can_rotate_90 else (False,)
        for rotated in orientations:
            length = package.width_mm if rotated else package.length_mm
            width = package.length_mm if rotated else package.width_mm
            if min(length, width) > door_width + EPS:
                continue
            for x, y in _floor_candidates(floor_boxes, length, width, container):
                if _overlaps(floor_boxes, x, y, length, width):
                    continue
                key = (y, x)  # pack towards the closed end and the left wall
                if floor_key is None or key < floor_key:
                    floor_key = key
                    floor_pick = (x, y, rotated)
        if floor_pick is not None:
            x, y, rotated = floor_pick
            stack_no += 1
            stack = _single_stack(package, rotated, f"S{stack_no:03d}")
            place = PlacedStack(stack=stack, container_index=load.index,
                                x=round(x, 3), y=round(y, 3), rotated=False)
            load.placements.append(place)
            floor_boxes.append((x, y, stack.footprint_l_mm, stack.footprint_w_mm))
            free_tops[id(stack.root)] = [Rect(0.0, 0.0,
                                              stack.footprint_l_mm,
                                              stack.footprint_w_mm)]
            if package.weight_known:
                load.mass_kg = round(load.mass_kg + mass, 3)
            else:
                load.unknown_mass_count += 1
            load.floor_area_mm2 = round(
                load.floor_area_mm2 + stack.footprint_l_mm * stack.footprint_w_mm, 3)
            continue

        # -- 2) try the free top face of something already placed ------------
        top_pick = _try_top(package, load.placements, free_tops,
                            height_limit, rejections)
        if top_pick is not None:
            stack, parent = top_pick
            if package.weight_known:
                load.mass_kg = round(load.mass_kg + mass, 3)
            else:
                load.unknown_mass_count += 1
            continue

        # -- 3) nowhere to put it in this box --------------------------------
        remaining.append(package)

    return _ContainerFill(load=load, remaining=remaining)


def _try_top(
    package: SimplePackage,
    placements: list[PlacedStack],
    free_tops: dict[int, list[Rect]],
    height_limit: float,
    rejections: list[dict],
) -> tuple[Stack, Node] | None:
    """First free top face that fully carries ``package`` under every rule."""
    if not package.weight_known:
        # Without a weight the 25 kg comparison cannot be evaluated in any
        # direction, so an unweighed piece never joins a stack.
        return None
    for place in placements:
        stack = place.stack
        for node, ancestors in _walk_with_ancestors(stack.root):
            if not node.package.weight_known:
                continue
            if node.z + node.height_mm + package.height_mm > height_limit + EPS:
                continue
            free = free_tops.get(id(node))
            if not free:
                continue
            fit = _first_fit(free, package)
            if fit is None:
                continue
            # The new piece adds its weight to every node above which it ends
            # up (the chosen node and all of its ancestors).
            blocked: tuple[Node, ...] = tuple(ancestors) + (node,)
            if any(anc.subtree_weight_kg + (package.weight_kg or 0.0)
                   > _node_load_limit(anc) + EPS for anc in blocked):
                _record_rejection(rejections, node, package,
                                  node.subtree_weight_kg + (package.weight_kg or 0.0),
                                  _node_load_limit(node),
                                  (node.package.weight_kg or 0.0) + UPPER_LOAD_TOLERANCE_KG)
                continue
            child = Node(
                package=package,
                x=round(node.x + fit.rect.x, 3),
                y=round(node.y + fit.rect.y, 3),
                z=round(node.z + node.height_mm, 3),
                rotated=fit.rotated,
                layer=node.layer + 1,
            )
            node.children.append(child)
            free_tops[id(node)] = _split(free, fit.rect, fit, package)
            free_tops[id(child)] = [Rect(0.0, 0.0, child.length_mm, child.width_mm)]
            return stack, node
    return None


# ---------------------------------------------------------------------------
# balance tie-break (same definition as the other strategies)
# ---------------------------------------------------------------------------
def _balance_key(loads: list[ContainerLoad], container: ContainerProfile) -> tuple[float, float]:
    total_mass = sum(load.mass_kg for load in loads)
    if total_mass <= 0:
        return (0.0, 0.0)
    left = right = sx = 0.0
    mid_x = float(container.internal_length_mm) / 2
    mid_y = float(container.internal_width_mm) / 2
    for load in loads:
        for place in load.placements:
            mass = place.stack.total_weight_kg or 0.0
            if mass <= 0:
                continue
            share = _left_share(place.y, place.width_mm, mid_y)
            left += mass * share
            right += mass * (1 - share)
            sx += (place.x + place.length_mm / 2) * mass
    return (
        round(abs(left - right) / total_mass, 6),
        round(abs(sx / total_mass - mid_x) / max(mid_x, 1e-9), 6),
    )


def _reason_for(package: SimplePackage, container: ContainerProfile,
                height_limit: float) -> str:
    if package.height_mm and package.height_mm > height_limit + EPS:
        return "TOO_TALL"
    if package.has_geometry and min(package.length_mm, package.width_mm) > \
            float(container.door_width_mm) + EPS:
        return "TOO_WIDE_FOR_DOOR"
    return "NO_SPACE"


def _attempt_layers(
    ordered: list[SimplePackage],
    container: ContainerProfile,
    max_containers: int,
    height_limit: float,
    rejections: list[dict],
) -> PackAttempt:
    loads: list[ContainerLoad] = []
    remaining = list(ordered)
    stack_no = 0
    for index in range(max(1, max_containers)):
        fill = _fill_one_container(remaining, container, height_limit,
                                   rejections, stack_no)
        load = fill.load
        load.index = index
        for place in load.placements:
            place.container_index = index
            place.stack.container_index = index
        loads.append(load)
        stack_no = max([stack_no] + [
            int(p.stack.stack_id[1:]) for p in load.placements
            if p.stack.stack_id.startswith("S") and p.stack.stack_id[1:].isdigit()
        ])
        remaining = fill.remaining
        if not remaining:
            break

    unplaced: list[tuple[Stack, str]] = []
    for package in remaining:
        root = Node(package=package, x=0.0, y=0.0, z=0.0, layer=0)
        stack = Stack(
            stack_id=f"U{len(unplaced) + 1:03d}",
            root=root,
            footprint_l_mm=float(package.length_mm or 0),
            footprint_w_mm=float(package.width_mm or 0),
            height_mm=float(package.height_mm or 0),
            total_weight_kg=stack_weight(root),
            support_evidence=SUPPORT_EVIDENCE_DIMENSION,
            warnings=["分层满铺：本柜地板与可用顶面均放不下该货物"],
        )
        unplaced.append((stack, _reason_for(package, container, height_limit)))

    placed_count = sum(p.stack.package_count
                       for load in loads for p in load.placements)
    return PackAttempt(
        variant="layer",
        loads=loads,
        unplaced=unplaced,
        placed_package_count=placed_count,
        balance_key=_balance_key(loads, container),
    )


def solve_layers(
    packages: list[SimplePackage],
    container: ContainerProfile,
    max_containers: int = 1,
    height_limit: float | None = None,
    rejections: list[dict] | None = None,
) -> tuple[PackAttempt, list[dict]]:
    """Try each layer-first ordering and keep the one loading the most packages.

    Signature mirrors ``solve_stacks`` so the orchestration layer can swap
    strategies without changing anything downstream.  Rejections are gathered
    per candidate and the winner's list is written back to ``rejections``.
    """
    usable = [p for p in packages if p.has_geometry]
    if height_limit is None:
        height_limit = float(min(container.internal_height_mm, container.door_height_mm))
    attempts: list[tuple[PackAttempt, list[dict]]] = []
    for variant in LAYER_ORDER_VARIANTS:
        local_rejections: list[dict] = []
        attempt = _attempt_layers(_order(usable, variant), container,
                                  max_containers, height_limit, local_rejections)
        attempt.variant = variant
        attempts.append((attempt, local_rejections))
    best, best_rejections = min(
        attempts, key=lambda pair: (-pair[0].placed_package_count, pair[0].balance_key))
    if rejections is not None:
        rejections[:] = best_rejections
    # ``Stack`` is shared and mutated across attempts; re-stamp the winner's
    # placement state so the report can never print a rejected attempt's data.
    for load in best.loads:
        for place in load.placements:
            place.stack.container_index = load.index
            place.stack.x = place.x
            place.stack.y = place.y
            place.stack.rotated = False
    summary = [
        {
            "variant": attempt.variant,
            "placed_package_count": attempt.placed_package_count,
            "containers_used": sum(1 for load in attempt.loads if load.placements),
            "balance_key": list(attempt.balance_key),
            "selected": attempt is best,
        }
        for attempt, _ in attempts
    ]
    return best, summary


__all__ = ["solve_layers", "LAYER_ORDER_VARIANTS"]
