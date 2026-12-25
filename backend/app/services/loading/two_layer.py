"""TWO_LAYER_WEIGHT_AWARE packing.

This is a deterministic two-layer trial solver on top of the existing package,
rotation, floor, balance and validation primitives.  It never invents a
per-package top-load capacity: when a stack's packaging data is unknown the
stack is geometrically valid but explicitly marked "承压待确认" and the plan is
CONDITIONAL, not FEASIBLE.

The solver pairs a heavier bottom with a lighter top whose rotated footprint
is fully inside the bottom footprint (support ratio 1.0).  It then packs the
resulting stack units with a deterministic MaxRects-style floor packer.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

from .constraints import (compatible, effective_height_limit_mm, group_of,
                          group_prefixes, policy_for, policies_from_profile)
from .container_specs import ContainerProfile
from .manifest import CargoPackage
from .solver import (Placement, SolveResult, _mass_basis, _mass_of, _orientations,
                     _verified_gross,
                     _EPS)


STRATEGY_CODE = "TWO_LAYER_WEIGHT_AWARE"
ALGORITHM_VERSION = "1.1"


@dataclass(frozen=True)
class TwoLayerConfig:
    target_layers: int = 2
    max_stack_layers: int = 2
    allow_rotation: bool = True
    #: Full support is the only geometry threshold; no arbitrary safety
    #: percentage is silently invented.  A customer-approved partial-support
    #: threshold can later be supplied explicitly.
    min_support_ratio: float = 1.0
    trial_mode: bool = True
    #: Bounded search budget. Multi-container jobs may lower this; the
    #: standalone 22-case solver keeps the original 300k default.
    backtrack_nodes: int = 300_000
    #: Customer hard height cap (e.g. 2150 mm).  A stack whose top exceeds it is
    #: never emitted, even when the container ceiling would allow it.
    hard_height_limit_mm: float | None = None
    #: Soft height target; recorded for scoring, never used as a cap.
    preferred_height_mm: float | None = None
    #: The customer's stacking matrix, verbatim from the profile.  The solver
    #: must not carry a built-in matrix of its own.
    stack_compatibility: dict = field(default_factory=dict)
    #: Known CASE prefixes, longest first.  Empty means "derive from the matrix".
    group_prefixes: tuple[str, ...] = ()
    #: Whether a group's exact-layer requirement is enforced as a hard filter.
    enforce_exact_layers: bool = True

    def validate(self) -> None:
        if self.target_layers != 2:
            raise ValueError("TWO_LAYER_REQUIRES_TARGET_LAYERS_2")
        if self.max_stack_layers < 2:
            raise ValueError("MAX_STACK_LAYERS_MUST_BE_AT_LEAST_2")
        if not (0 < self.min_support_ratio <= 1):
            raise ValueError("INVALID_SUPPORT_RATIO")
        if self.backtrack_nodes < 1:
            raise ValueError("INVALID_BACKTRACK_NODES")
        if self.hard_height_limit_mm is not None and self.hard_height_limit_mm <= 0:
            raise ValueError("INVALID_HARD_HEIGHT_LIMIT")

    def policies(self) -> dict:
        return policies_from_profile({"defaults": {
            "stack_compatibility": self.stack_compatibility,
            "group_prefixes": list(self.group_prefixes),
        }})

    def prefixes(self) -> list[str]:
        return list(self.group_prefixes) or group_prefixes(
            {"defaults": {"stack_compatibility": self.stack_compatibility}})

    def to_dict(self) -> dict:
        return asdict(self)


def _volume_m3(p: CargoPackage) -> float:
    if not (p.length_mm and p.width_mm and p.height_mm):
        return 0.0
    return (p.length_mm * p.width_mm * p.height_mm) / 1e9


def _stack_allowed(p: CargoPackage) -> bool:
    if p.fragile:
        return False
    if p.stackable_known and not p.stackable:
        return False
    return True


def _top_fits(bottom: tuple[float, float, float], top: tuple[float, float, float],
              min_support: float) -> bool:
    """Return True only when the upper footprint is fully on the lower top.

    ``support_ratio`` is supported_area / upper_base_area (not upper area /
    lower area).  With the default full-support requirement the upper footprint
    must be contained by the lower top, giving ratio 1.0.  A partial-support
    threshold is not enabled unless explicitly configured.
    """
    bl, bw, _bh = bottom
    tl, tw, _th = top
    if tl > bl + _EPS or tw > bw + _EPS:
        return False
    support_ratio = 1.0
    return support_ratio >= min_support - _EPS


def _case_kind(package: CargoPackage, prefixes: list[str]) -> str:
    """CASE prefix, resolved from the profile's declared prefixes only.

    V2.1 Gate 1: the previous hardcoded ``("DLLS", "LS", "ZZ", "ZY", "XY",
    "JS")`` tuple lived in the solver and silently applied the Demo matrix to
    any customer whose CASE numbers happened to share a prefix.  The prefix list
    now comes from the customer profile; an unknown prefix yields ``""`` and is
    treated as an isolated group rather than inheriting another policy.
    """
    return group_of(getattr(package, "case_id", None) or package.cargo_id, prefixes)


def _compatible(bottom: CargoPackage, top: CargoPackage, prefixes: list[str],
                policies: dict) -> tuple[bool, str]:
    return compatible(_case_kind(bottom, prefixes), _case_kind(top, prefixes), policies)


def _match(bottom: CargoPackage, top: CargoPackage, container: ContainerProfile,
           config: TwoLayerConfig, prefixes: list[str], policies: dict,
           height_limit_mm: float | None):
    """Return the best (bottom orientation, top orientation, score)."""
    allowed, _reason = _compatible(bottom, top, prefixes, policies)
    if not allowed:
        return None
    if not _stack_allowed(bottom) or not _stack_allowed(top):
        return None
    b_mass = _mass_of(bottom)
    t_mass = _mass_of(top)
    if b_mass is None or t_mass is None or t_mass <= 0 or b_mass <= 0:
        return None
    # Weight and volume priority: the upper package must not be heavier or
    # bulkier than the lower support.  This keeps large-volume cargo on the
    # floor/bottom layer even when its mass is not the largest.
    if t_mass > b_mass + _EPS:
        return None
    if _volume_m3(top) > _volume_m3(bottom) + 1e-9:
        return None
    # Layer caps come from the customer policy of the *supporting* group, then
    # from the package data.  The tighter applies.  With no customer matrix the
    # package data alone governs (the solver must not invent a 1-layer cap).
    if policies:
        policy = policy_for(_case_kind(bottom, prefixes), policies)
        customer_cap = policy.max_layers_for_height(bottom.height_mm)
    else:
        customer_cap = 99
    pkg_cap = bottom.max_stack_layers if bottom.max_stack_layers is not None else 99
    if min(customer_cap, pkg_cap) < 2:
        return None
    if bottom.max_top_load_kg is not None and t_mass > bottom.max_top_load_kg + _EPS:
        return None
    b_opts = _orientations(bottom, height_limit_mm)
    t_opts = _orientations(top, height_limit_mm)
    if not config.allow_rotation:
        b_opts = b_opts[:1]
        t_opts = t_opts[:1]
    best = None
    for bl, bw, bh, brot in b_opts:
        for tl, tw, th, trot in t_opts:
            if height_limit_mm is not None and bh + th > height_limit_mm + _EPS:
                continue
            if bh + th > container.internal_height_mm + _EPS:
                continue
            if not _top_fits((bl, bw, bh), (tl, tw, th), config.min_support_ratio):
                continue
            # Prefer full support, close footprints, lower stack, lighter top.
            score = (
                1.0,
                round(bl * bw - tl * tw, 3),
                round(_volume_m3(bottom) - _volume_m3(top), 6),
                round(bh + th, 3),
                round(t_mass, 3),
                bl,
                bw,
            )
            if best is None or score > best[0]:
                best = (score, (bl, bw, bh, brot), (tl, tw, th, trot))
    return best


def _split_free(free: list[tuple[float, float, float, float]],
                used: tuple[float, float, float, float]):
    x, y, l, w = used
    remaining: list[tuple[float, float, float, float]] = []
    for fx, fy, fw, fh in free:
        if x >= fx + fw - _EPS or x + l <= fx + _EPS or y >= fy + fh - _EPS or y + w <= fy + _EPS:
            remaining.append((fx, fy, fw, fh))
            continue
        if x > fx + _EPS:
            remaining.append((fx, fy, x - fx, fh))
        if x + l < fx + fw - _EPS:
            remaining.append((x + l, fy, fx + fw - (x + l), fh))
        if y > fy + _EPS:
            remaining.append((fx, fy, fw, y - fy))
        if y + w < fy + fh - _EPS:
            remaining.append((fx, y + w, fw, fy + fh - (y + w)))
    return remaining


def _unit_variants(unit: dict) -> list[dict]:
    variants = [unit]
    bottom = unit["bottom"]
    top = unit.get("top")
    if not bottom.can_rotate_90 or (top is not None and not top.can_rotate_90):
        return variants
    if abs(unit["l"] - unit["w"]) <= _EPS:
        return variants
    rotated = dict(unit)
    rotated["l"], rotated["w"] = unit["w"], unit["l"]
    rotated["brot"] = not unit["brot"]
    if top is not None:
        tl, tw, th, trot = unit["tt"]
        rotated["tt"] = (tw, tl, th, not trot)
    rotated["unit_rotated"] = True
    variants.append(rotated)
    return variants


def _ordered_units(units: list[dict], order: str) -> list[dict]:
    if order == "length":
        return sorted(units, key=lambda u: (-u["l"], -(u["l"] * u["w"]), u["bottom"].cargo_id))
    if order == "width":
        return sorted(units, key=lambda u: (-u["w"], -(u["l"] * u["w"]), u["bottom"].cargo_id))
    if order == "height":
        return sorted(units, key=lambda u: (-u["bh"], -(u["l"] * u["w"]), u["bottom"].cargo_id))
    if order == "mass":
        return sorted(units, key=lambda u: (-u["mass"], -(u["l"] * u["w"]), u["bottom"].cargo_id))
    return sorted(units, key=lambda u: (-(u["l"] * u["w"]), -u["mass"], u["bottom"].cargo_id))


def _emit_unit(unit: dict, x: float, y: float, out: list[Placement]) -> None:
    bottom = unit["bottom"]
    stack_id = unit.get("stack_id")
    top = unit.get("top")
    unverified = bool(top and (
        bottom.max_top_load_kg is None or bottom.max_stack_layers is None
        or not bottom.stackable_known
    ))
    bottom_warnings = ["顶端承压待确认：下层包装未提供已确认允许顶载/堆码许可"] if unverified else []
    out.append(Placement(
        cargo_id=bottom.cargo_id, x=x, y=y, z=0,
        length_mm=unit["l"], width_mm=unit["w"], height_mm=unit["bh"],
        rotated=unit["brot"], tier=0,
        mass_basis=_mass_basis(bottom), gross_weight_kg=_verified_gross(bottom),
        planning_mass_kg=_mass_of(bottom),
        warnings=bottom_warnings,
        source_line_id=bottom.source_line_id, stack_id=stack_id,
    ))
    if top is not None:
        tl, tw, th, trot = unit["tt"]
        tx = x + (unit["l"] - tl) / 2
        ty = y + (unit["w"] - tw) / 2
        warnings = ["顶端承压待确认：下层包装未提供已确认允许顶载/堆码许可"] if unverified else []
        out.append(Placement(
            cargo_id=top.cargo_id, x=tx, y=ty, z=unit["bh"],
            length_mm=tl, width_mm=tw, height_mm=th, rotated=trot, tier=1,
            mass_basis=_mass_basis(top), gross_weight_kg=_verified_gross(top),
            planning_mass_kg=_mass_of(top),
            support_below=[bottom.cargo_id], warnings=warnings,
            source_line_id=top.source_line_id, stack_id=stack_id,
        ))


def _place_units_backtracking(units: list[dict], container: ContainerProfile,
                               order: str = "width", node_limit: int = 300_000):
    """Bounded backtracking floor packer with unit-level 90° rotation.

    The earlier greedy packer froze each successful coordinate; on the 40HQ
    customer load that left a 2.31m × 0.85m stack unit with no remaining slot even
    though a different arrangement fits.  This search is intentionally small
    (12–16 units) and bounded; failure is "not found within search", never
    "physically impossible".
    """
    ordered = _ordered_units(units, order)
    nodes = 0
    chosen: list[tuple[dict, float, float]] = []

    def rec(index: int, floor_rects: list[tuple[float, float, float, float]]):
        nonlocal nodes
        nodes += 1
        if nodes > node_limit:
            return None
        if index == len(ordered):
            return list(chosen)
        unit = ordered[index]
        positions = {(0.0, 0.0)}
        for rx, ry, rl, rw in floor_rects:
            positions.add((rx + rl, ry))
            positions.add((rx, ry + rw))
        for x, y in sorted(positions, key=lambda pos: (pos[0], pos[1])):
            for variant in _unit_variants(unit):
                l, w = variant["l"], variant["w"]
                if x + l > container.internal_length_mm + _EPS:
                    continue
                if y + w > container.internal_width_mm + _EPS:
                    continue
                if any(
                    x < rx + rl - _EPS and x + l > rx + _EPS
                    and y < ry + rw - _EPS and y + w > ry + _EPS
                    for rx, ry, rl, rw in floor_rects
                ):
                    continue
                chosen.append((variant, x, y))
                result = rec(index + 1, floor_rects + [(x, y, l, w)])
                if result is not None:
                    return result
                chosen.pop()
        return None

    solution = rec(0, [])
    if solution is None:
        return None
    out: list[Placement] = []
    for variant, x, y in solution:
        _emit_unit(variant, x, y, out)
    return out


def _place_units(units: list[dict], container: ContainerProfile,
                 order: str = "area") -> tuple[list[Placement], list[dict], list[dict]]:
    floor_rects: list[tuple[float, float, float, float]] = []
    out: list[Placement] = []
    unplaced: list[dict] = []
    failed: list[dict] = []
    ordered = _ordered_units(units, order)
    for unit in ordered:
        positions = {(0.0, 0.0)}
        for rx, ry, rl, rw in floor_rects:
            positions.add((rx + rl, ry))
            positions.add((rx, ry + rw))
        best = None
        for x, y in sorted(positions, key=lambda pos: (pos[0], pos[1])):
            if x + unit["l"] > container.internal_length_mm + _EPS:
                continue
            if y + unit["w"] > container.internal_width_mm + _EPS:
                continue
            overlap = any(
                x < rx + rl - _EPS and x + unit["l"] > rx + _EPS
                and y < ry + rw - _EPS and y + unit["w"] > ry + _EPS
                for rx, ry, rl, rw in floor_rects
            )
            if not overlap:
                best = (x, y)
                break
        if best is None:
            failed.append(unit)
            unplaced.append({"cargo_id": unit["bottom"].cargo_id,
                             "reason": "双层单元在集装箱底层找不到合法位置"})
            if unit.get("top") is not None:
                unplaced.append({"cargo_id": unit["top"].cargo_id,
                                 "reason": "其下层单元未安置，不能作为上层单独放置"})
            continue
        x, y = best
        bottom = unit["bottom"]
        stack_id = unit.get("stack_id")
        top = unit.get("top")
        unverified = bool(top and (
            bottom.max_top_load_kg is None or bottom.max_stack_layers is None
            or not bottom.stackable_known
        ))
        bottom_warnings = ["顶端承压待确认：下层包装未提供已确认允许顶载/堆码许可"] if unverified else []
        out.append(Placement(
            cargo_id=bottom.cargo_id, x=x, y=y, z=0,
            length_mm=unit["l"], width_mm=unit["w"], height_mm=unit["bh"],
            rotated=unit["brot"], tier=0,
            mass_basis=_mass_basis(bottom), gross_weight_kg=_verified_gross(bottom),
            planning_mass_kg=_mass_of(bottom),
            warnings=bottom_warnings,
            source_line_id=bottom.source_line_id, stack_id=stack_id,
        ))
        if top is not None:
            tl, tw, th, trot = unit["tt"]
            tx = x + (unit["l"] - tl) / 2
            ty = y + (unit["w"] - tw) / 2
            warnings = ["顶端承压待确认：下层包装未提供已确认允许顶载/堆码许可"] if unverified else []
            out.append(Placement(
                cargo_id=top.cargo_id, x=tx, y=ty, z=unit["bh"],
                length_mm=tl, width_mm=tw, height_mm=th, rotated=trot, tier=1,
                mass_basis=_mass_basis(top), gross_weight_kg=_verified_gross(top),
                planning_mass_kg=_mass_of(top),
                support_below=[bottom.cargo_id], warnings=warnings,
                source_line_id=top.source_line_id, stack_id=stack_id,
            ))
        floor_rects.append((x, y, unit["l"], unit["w"]))
    return out, unplaced, failed


def solve_two_layer(packages: list[CargoPackage], container: ContainerProfile,
                    config: TwoLayerConfig | None = None) -> SolveResult:
    cfg = config or TwoLayerConfig()
    cfg.validate()
    prefixes = cfg.prefixes()
    policies = cfg.policies()
    height_limit = effective_height_limit_mm(
        container.internal_height_mm, cfg.hard_height_limit_mm, cfg.preferred_height_mm)
    usable = [p for p in packages if p.length_mm and p.width_mm and p.height_mm]
    # A single piece taller than the customer cap can never be loaded legally,
    # so it is excluded up front with an explicit reason instead of failing
    # geometry later.
    too_tall = [p for p in usable
                if height_limit is not None and (p.height_mm or 0) > height_limit + _EPS]
    usable = [p for p in usable if p not in too_tall]
    layered_only: list[tuple[CargoPackage, str]] = []
    # Groups whose policy demands more layers than this solver can build are
    # reported as "not supported by this solver", never as physically
    # impossible.
    if cfg.enforce_exact_layers:
        for p in list(usable):
            policy = policy_for(_case_kind(p, prefixes), policies)
            if policy.exact_layers is not None and policy.exact_layers > cfg.max_stack_layers:
                usable.remove(p)
                layered_only.append((
                    p, f"客户规则要求恰好 {policy.exact_layers} 层，"
                       f"当前两层求解器无法满足（待 N 层求解器，非物理不可行）"))

    bottoms = sorted(usable, key=lambda p: (
        -_volume_m3(p), -(_mass_of(p) or 0),
        -(p.length_mm * p.width_mm), p.cargo_id,
    ))
    used: set[str] = set()
    pairs: list[tuple[CargoPackage, CargoPackage, tuple, tuple]] = []

    for bottom in bottoms:
        if bottom.cargo_id in used or not _stack_allowed(bottom):
            continue
        candidates = []
        for top in usable:
            if top.cargo_id == bottom.cargo_id or top.cargo_id in used:
                continue
            matched = _match(bottom, top, container, cfg, prefixes, policies, height_limit)
            if matched:
                candidates.append((matched, top))
        if not candidates:
            continue
        # Prefer a full-support, close-footprint, light top.  The second term of
        # the score already prefers the smaller top, so a heavier bottom is not
        # paired with a needlessly large upper box.
        candidates.sort(key=lambda item: (
            -(1.0 if item[0][0][0] >= cfg.min_support_ratio - _EPS else item[0][0][0]),
            item[0][0][1], item[0][0][2], item[0][0][3], item[1].cargo_id,
        ))
        _, bottom_orient, top_orient = candidates[0][0]
        top = candidates[0][1]
        used.add(bottom.cargo_id)
        used.add(top.cargo_id)
        pairs.append((bottom, top, bottom_orient, top_orient))

    units: list[dict] = []
    for index, (bottom, top, bo, to) in enumerate(pairs, start=1):
        units.append({
            "bottom": bottom, "top": top, "l": bo[0], "w": bo[1],
            "bh": bo[2], "brot": bo[3], "tt": to, "mass": (_mass_of(bottom) or 0) + (_mass_of(top) or 0),
            "stack_id": f"TL{index:02d}",
        })
    exact_blocked: list[tuple[CargoPackage, str]] = []
    for p in usable:
        if p.cargo_id in used:
            continue
        policy = policy_for(_case_kind(p, prefixes), policies)
        if cfg.enforce_exact_layers and policy.exact_layers is not None and policy.exact_layers >= 2:
            # "Exactly two layers" is a hard rule: leaving the piece as a single
            # would silently violate it.  Report it instead.
            exact_blocked.append((
                p, f"客户规则要求恰好 {policy.exact_layers} 层，未找到满足 100% 支撑与硬高度限制的配对"))
            continue
        opts = _orientations(p, height_limit)
        if not opts:
            continue
        if not cfg.allow_rotation:
            opts = opts[:1]
        # Prefer the orientation with the largest floor contact for a single.
        l, w, h, rotated = max(opts, key=lambda o: (o[0] * o[1], -o[2]))
        units.append({"bottom": p, "top": None, "l": l, "w": w, "bh": h,
                      "brot": rotated, "mass": _mass_of(p) or 0, "stack_id": None})

    placements: list[Placement] = []
    unplaced: list[dict] = []
    failed: list[dict] = []
    search_found = False
    # A bounded backtracking pass with unit-level rotations is tried first.
    # It is what recovers the 40HQ 22-piece arrangement that the greedy
    # first-fit packer missed; failure is reported as "not found in search".
    for order in ("width", "area", "length", "height", "mass"):
        searched = _place_units_backtracking(units, container, order,
                                             node_limit=cfg.backtrack_nodes)
        if searched is not None:
            placements = searched
            unplaced = []
            failed = []
            search_found = True
            break
    # Fallback: several deterministic greedy orderings; keep the one that
    # places the most physical packages, then the one with the most stacks.
    if not search_found:
        for order in ("area", "length", "width", "height", "mass"):
            candidate_p, candidate_u, candidate_f = _place_units(units, container, order)
            if (len(candidate_p), sum(1 for p in candidate_p if p.tier > 0)) > (
                    len(placements), sum(1 for p in placements if p.tier > 0)):
                placements, unplaced, failed = candidate_p, candidate_u, candidate_f
    if failed and not search_found:
        # A stack unit can be too deep for the remaining floor even though its
        # two members would fit separately.  Preserve the already placed units
        # and retry with only the failed stacks broken into singles.
        failed_ids = {id(unit) for unit in failed}
        retry_units = [unit for unit in units if id(unit) not in failed_ids]
        for unit in failed:
            if unit.get("top") is None:
                retry_units.append(unit)
                continue
            for member, _is_top in ((unit["bottom"], False), (unit["top"], True)):
                opts = _orientations(member, height_limit)
                if not opts:
                    continue
                l, w, h, rotated = max(opts, key=lambda o: (o[0] * o[1], -o[2]))
                retry_units.append({
                    "bottom": member, "top": None, "l": l, "w": w, "bh": h,
                    "brot": rotated, "mass": _mass_of(member) or 0, "stack_id": None,
                })
        for order in ("area", "length", "width", "height", "mass"):
            retry_placements, retry_unplaced, _ = _place_units(retry_units, container, order)
            if len(retry_placements) > len(placements):
                placements, unplaced = retry_placements, retry_unplaced
    placed_ids = {p.cargo_id for p in placements}
    blocked = {p.cargo_id: reason for p, reason in (*layered_only, *exact_blocked)}
    for p in too_tall:
        blocked.setdefault(
            p.cargo_id,
            f"单件高度 {p.height_mm:g}mm 超过客户硬高度上限 {height_limit:g}mm，不可装载")
    for p in packages:
        if p.cargo_id in placed_ids or any(u["cargo_id"] == p.cargo_id for u in unplaced):
            continue
        unplaced.append({"cargo_id": p.cargo_id,
                         "reason": blocked.get(p.cargo_id, "尺寸不完整或没有合法摆放方向")})
    occ_l = max((p.x + p.length_mm for p in placements), default=0)
    occ_w = max((p.y + p.width_mm for p in placements), default=0)
    used_volume = sum(p.length_mm * p.width_mm * p.height_mm for p in placements) / 1e9
    return SolveResult(
        placements=placements, unplaced=unplaced,
        occupied_length_mm=round(occ_l, 1), occupied_width_mm=round(occ_w, 1),
        used_volume_m3=round(used_volume, 4),
        heuristic=("two-layer weight/volume-aware: large-heavy bottom / small-light top, "
                   "full-footprint support; customer hard height cap; bounded backtracking; trial"),
        stacking_requested=True, stacked_count=sum(1 for p in placements if p.tier > 0),
    )


def strategy_block(config: TwoLayerConfig, container: ContainerProfile) -> dict:
    limit = effective_height_limit_mm(
        container.internal_height_mm, config.hard_height_limit_mm, config.preferred_height_mm)
    return {
        "strategy_code": STRATEGY_CODE,
        "algorithm_version": ALGORITHM_VERSION,
        "target_layers": config.target_layers,
        "max_stack_layers": config.max_stack_layers,
        "priority": "LARGE_VOLUME_HEAVY_BOTTOM",
        "priority_note": "大体积、大重量优先下层；轻小货物优先上层",
        "allow_rotation": config.allow_rotation,
        "min_support_ratio": config.min_support_ratio,
        "trial_mode": config.trial_mode,
        "container_height_mm": container.internal_height_mm,
        "hard_height_limit_mm": config.hard_height_limit_mm,
        "preferred_height_mm": config.preferred_height_mm,
        "effective_height_limit_mm": limit,
        "height_limit_source": "CUSTOMER_HARD_LIMIT" if (
            config.hard_height_limit_mm is not None
            and round(limit or 0, 3) == round(float(config.hard_height_limit_mm), 3)
        ) else "CONTAINER_INTERNAL",
        "stack_matrix_source": "CUSTOMER_PROFILE" if config.stack_compatibility else "NONE",
        "stack_groups": sorted(config.stack_compatibility.keys()),
    }
