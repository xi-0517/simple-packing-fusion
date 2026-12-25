"""Stack building: one lower package carrying several upper packages.

The rules enforced here are the module's own, not a customer's:

* every upper package's footprint lies **completely inside** one lower package's
  top face (no overhang, no partial contact);
* upper packages on the same face never overlap each other in plan view;
* the total weight of everything above a package is at most that package's own
  weight plus 25 kg (absolute difference);
* the resulting stack must fit under the usable height limit.

Support is taken from the declared dimensions of the package -- the rectangle
the package actually occupies.  It is explicitly *not* a manufacturer's top-load
rating: unless the sheet declares ``允许顶载`` the report carries
``TOP_LOAD_UNVERIFIED``.  Where a declared top load exists it is enforced as an
additional ceiling, because ignoring evidence the sheet did supply would be a
worse error than being conservative.
"""

from __future__ import annotations

from dataclasses import dataclass

from .models import Node, SimplePackage, Stack, stack_bounds, stack_weight
from .rules import (
    EPS,
    SUPPORT_EVIDENCE_DECLARED,
    SUPPORT_EVIDENCE_DIMENSION,
    UPPER_LOAD_TOLERANCE_KG,
)


@dataclass
class Rect:
    x: float
    y: float
    l: float
    w: float

    @property
    def area(self) -> float:
        return self.l * self.w


@dataclass
class _Fit:
    rect: Rect
    rotated: bool


def _ordered(pool: list[SimplePackage]) -> list[SimplePackage]:
    """Deterministic upper-package order: biggest footprint first, then heaviest.

    Big-first is the classic first-fit-decreasing order; weight breaks ties so a
    heavy carton is not displaced by an equally sized light one.
    """
    return sorted(
        pool,
        key=lambda p: (-p.footprint_mm2, -(p.weight_kg or 0.0), p.package_id),
    )


def _first_fit(free: list[Rect], package: SimplePackage) -> _Fit | None:
    """First free rectangle that fully contains the package footprint."""
    for rect in free:
        if rect.l + EPS >= package.length_mm and rect.w + EPS >= package.width_mm:
            return _Fit(rect=rect, rotated=False)
    if package.can_rotate_90 and abs(package.length_mm - package.width_mm) > EPS:
        for rect in free:
            if rect.l + EPS >= package.width_mm and rect.w + EPS >= package.length_mm:
                return _Fit(rect=rect, rotated=True)
    return None


def _split(free: list[Rect], used: Rect, fit: _Fit, package: SimplePackage) -> list[Rect]:
    """Guillotine split: replace the used rectangle with the two leftovers."""
    length = package.width_mm if fit.rotated else package.length_mm
    width = package.length_mm if fit.rotated else package.width_mm
    rest = [r for r in free if r is not used]
    dy = used.l - length
    dx = used.w - width
    if dy >= dx:
        if dy > 1.0:
            rest.append(Rect(used.x + length, used.y, dy, used.w))
        if dx > 1.0:
            rest.append(Rect(used.x, used.y + width, length, dx))
    else:
        if dx > 1.0:
            rest.append(Rect(used.x, used.y + width, used.l, dx))
        if dy > 1.0:
            rest.append(Rect(used.x + length, used.y, dy, width))
    return rest


def _weight_budget(node: Node, warnings: list[str]) -> float:
    """How much weight the node may carry, from the 25 kg rule and any declared cap."""
    base = node.package.weight_kg or 0.0
    budget = base + UPPER_LOAD_TOLERANCE_KG
    declared = node.package.declared_top_load_kg
    if declared is not None and declared >= 0:
        if declared + EPS < budget:
            warnings.append(
                f"{node.package.package_id}: 箱单声明允许顶载 {declared:g} kg，"
                f"低于本模块 25 kg 规则给出的 {budget:g} kg，按更严格的声明值执行"
            )
            budget = declared
    return budget


def _fill_top(
    node: Node,
    pool: list[SimplePackage],
    height_limit_mm: float,
    blocked: set[str] | None = None,
    warnings: list[str] | None = None,
    extra_cap: float | None = None,
    rejections: list[dict] | None = None,
) -> tuple[list[Node], float, set[str]]:
    """Fill one package's top face, then carry on upwards with what is left.

    Two passes, in this order on purpose: the *whole* available face is filled
    with siblings first, and only the remaining weight budget is spent on
    stacking above those siblings.  Recursing immediately after each placement
    turns three cartons that should stand side by side into a four-high tower --
    geometrically legal, but not what "一件承托多件" means.

    ``blocked`` carries the packages already consumed elsewhere in this stack --
    without it a grandchild could reuse a package that is already a sibling of
    its parent, i.e. one carton counted twice.
    """
    warnings = warnings if warnings is not None else []
    blocked = set(blocked or ())
    budget = _weight_budget(node, warnings)
    if extra_cap is not None:
        # A package cannot carry more than what is left of its own parent's
        # budget either: the load travels down the whole chain.
        budget = min(budget, extra_cap)
    if budget <= EPS:
        return [], 0.0, set()

    free = [Rect(0.0, 0.0, node.length_mm, node.width_mm)]
    children: list[Node] = []
    used = 0.0
    used_ids: set[str] = set()

    twenty_five_limit = (node.package.weight_kg or 0.0) + UPPER_LOAD_TOLERANCE_KG

    # -- pass 1: direct children on this face -----------------------------
    for package in _ordered(pool):
        if package.package_id in used_ids or package.package_id in blocked:
            continue
        weight = package.weight_kg or 0.0
        if node.z + node.height_mm + package.height_mm > height_limit_mm + EPS:
            continue
        fit = _first_fit(free, package)
        if fit is None:
            continue
        if weight > budget - used + EPS:
            # The rectangle fits: this is a refusal on weight, and the reason
            # must be visible, otherwise "why aren't these stacked?" has no
            # answer in the report.
            if rejections is not None:
                _record_rejection(rejections, node, package, used + weight,
                                  budget, twenty_five_limit)
            continue
        children.append(Node(
            package=package,
            x=round(node.x + fit.rect.x, 3),
            y=round(node.y + fit.rect.y, 3),
            z=round(node.z + node.height_mm, 3),
            rotated=fit.rotated,
            layer=node.layer + 1,
        ))
        used += weight
        used_ids.add(package.package_id)
        free = _split(free, fit.rect, fit, package)

    # -- pass 2: anything else goes on top, out of the same budget ---------
    remaining = budget - used
    for child in children:
        if remaining <= EPS:
            break
        grand, sub_used, sub_ids = _fill_top(
            child, pool, height_limit_mm,
            blocked | used_ids, warnings, extra_cap=remaining,
            rejections=rejections,
        )
        child.children = grand
        remaining -= sub_used
        used += sub_used
        used_ids |= sub_ids
    return children, used, used_ids


def _record_rejection(rejections: list[dict], node: Node, package: SimplePackage,
                      upper_total: float, budget: float,
                      twenty_five_limit: float) -> None:
    """Log a pair that fitted geometrically but broke a weight limit."""
    if len(rejections) >= 200:
        return
    code = ("UPPER_LOAD_EXCEEDED" if upper_total > twenty_five_limit + EPS
            else "DECLARED_TOP_LOAD_EXCEEDED")
    rejections.append({
        "code": code,
        "package_id": package.package_id,
        "candidate_support": node.package.package_id,
        "upper_total_weight_kg": round(upper_total, 3),
        "limit_kg": round(budget, 3),
        "rule_limit_kg": round(twenty_five_limit, 3),
        "message": (
            f"{package.package_id} 放到 {node.package.package_id} 上后，上方累计 "
            f"{upper_total:.2f} kg 超过允许上限 {budget:.2f} kg"
            "（上方累计 ≤ 下层自重 + 25 kg）"
        ),
    })


def build_stack(
    base: SimplePackage,
    pool: list[SimplePackage],
    height_limit_mm: float,
    stack_id: str,
    rejections: list[dict] | None = None,
) -> tuple[Stack, set[str]]:
    """Build one stack rooted at ``base`` and report the packages it consumed."""
    warnings: list[str] = []
    root = Node(package=base, x=0.0, y=0.0, z=0.0, layer=0)
    if base.stackable_declared is False:
        # "不可堆码" is evidence the package may not carry; it stays alone.
        warnings.append(f"{base.package_id}: 箱单声明不可堆码，只作单件存放")
        return Stack(
            stack_id=stack_id,
            root=root,
            footprint_l_mm=float(base.length_mm),
            footprint_w_mm=float(base.width_mm),
            height_mm=float(base.height_mm),
            total_weight_kg=stack_weight(root),
            support_evidence=SUPPORT_EVIDENCE_DECLARED,
            warnings=warnings,
        ), set()

    budget = _weight_budget(root, warnings)
    children, _used, consumed = _fill_top(root, pool, height_limit_mm,
                                          warnings=warnings, extra_cap=budget,
                                          rejections=rejections)
    root.children = children
    length, width, height = stack_bounds(root)

    # The support region is the base package's own top face.  Whether that face
    # is *declared* load-bearing is a separate fact the report must not blur.
    evidence = (
        SUPPORT_EVIDENCE_DECLARED
        if base.stackable_declared
        else SUPPORT_EVIDENCE_DIMENSION
    )
    stack = Stack(
        stack_id=stack_id,
        root=root,
        footprint_l_mm=length,
        footprint_w_mm=width,
        height_mm=height,
        total_weight_kg=stack_weight(root),
        support_evidence=evidence,
        warnings=warnings,
    )
    return stack, consumed


def build_stacks(
    packages: list[SimplePackage],
    height_limit_mm: float,
    rejections: list[dict] | None = None,
) -> tuple[list[Stack], list[SimplePackage], list[SimplePackage]]:
    """Turn packages into stacks.

    Returns ``(stacks, single_package_stacks, leftovers)``:

    * a stack may hold one or many packages;
    * a package without a usable weight becomes its own one-piece stack -- it can
      still be loaded, but nothing may be placed on it and it may not be placed
      on anything, because the 25 kg comparison cannot be evaluated without it;
    * a package without dimensions cannot be laid out at all and is left over
      with a reason.
    """
    usable = [p for p in packages if p.has_geometry]
    leftovers = [p for p in packages if not p.has_geometry]

    weighted = [p for p in usable if p.weight_known]
    unweighted = [p for p in usable if not p.weight_known]

    remaining = sorted(
        weighted, key=lambda p: (-p.footprint_mm2, -(p.weight_kg or 0.0), p.package_id)
    )
    stacks: list[Stack] = []
    while remaining:
        base = remaining.pop(0)
        stack, consumed = build_stack(
            base, remaining, height_limit_mm, stack_id=f"S{len(stacks) + 1:03d}",
            rejections=rejections,
        )
        remaining = [p for p in remaining if p.package_id not in consumed]
        stacks.append(stack)

    singles: list[Stack] = []
    for package in sorted(unweighted, key=lambda p: (-p.footprint_mm2, p.package_id)):
        root = Node(package=package, x=0.0, y=0.0, z=0.0, layer=0)
        length, width, height = stack_bounds(root)
        singles.append(
            Stack(
                stack_id=f"U{len(singles) + 1:03d}",
                root=root,
                footprint_l_mm=length,
                footprint_w_mm=width,
                height_mm=height,
                total_weight_kg=None,
                support_evidence=SUPPORT_EVIDENCE_DIMENSION,
                warnings=[f"{package.package_id}: 无可用重量，禁止承托其它货物，也禁止被承托"],
            )
        )
    return stacks, singles, leftovers


__all__ = ["build_stacks", "build_stack", "Rect"]
