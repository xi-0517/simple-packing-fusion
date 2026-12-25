"""Independent validation of a solved plan.

The validator recomputes every constraint from the final placements rather than
trusting the solver status: package coverage and duplicates, container
boundaries, allowed orientations, true 3D non-overlap, door clearance, stack
support and cumulative top load, stack layer limits, payload, floor load, and
the consistency of the mass balance.

It returns FEASIBLE / CONDITIONAL / INFEASIBLE / NOT_ENOUGH_DATA plus explicit
findings.  An incomplete plan is never silently labelled feasible.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

from .constraints import (compatible, effective_height_limit_mm, group_of,
                          group_prefixes, policy_for, policies_from_profile,
                          stack_groups_from_placements)
from .container_specs import ContainerProfile
from .manifest import CargoPackage
from .solver import Placement, _EPS, door_passable
from .weight import WeightBalance, compute_balance
from .support_geometry import analyze_support, find_support_cycles
from . import weight_semantics as wsem

#: Reason codes the solver attaches when the customer's own layer rule is what
#: kept a carton off the floor.  Spelled out here rather than imported so the
#: validator stays independent of the solver that produced the plan it judges.
_RULE_REFUSAL_CODES = {
    "MIN_LAYERS_UNMET": "未达到客户要求的层数下限",
    "EXACT_LAYERS_UNMET": "未凑成客户要求的层数",
    "PACKAGE_PAIR_NOT_FOUND": "P（双层）找不到合法配对件",
}


@dataclass
class ValidationFinding:
    code: str
    severity: str  # error | warning | info
    message: str
    cargo_ids: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class ValidationResult:
    status: str  # FEASIBLE | CONDITIONAL | INFEASIBLE | NOT_ENOUGH_DATA
    findings: list[ValidationFinding] = field(default_factory=list)
    balance: dict | None = None

    def to_dict(self) -> dict:
        return {"status": self.status,
                "findings": [f.to_dict() for f in self.findings],
                "balance": self.balance}


def _rect_union_area(rects: list[tuple[float, float, float, float]]) -> float:
    """Area of the union of axis-aligned rectangles (x, y, w, h)."""
    if not rects:
        return 0.0
    xs = sorted({r[0] for r in rects} | {r[0] + r[2] for r in rects})
    area = 0.0
    for i in range(len(xs) - 1):
        x0, x1 = xs[i], xs[i + 1]
        if x1 - x0 <= _EPS:
            continue
        intervals: list[tuple[float, float]] = []
        for rx, ry, rw, rh in rects:
            if rx < x1 - _EPS and rx + rw > x0 + _EPS:
                intervals.append((ry, ry + rh))
        if not intervals:
            continue
        intervals.sort()
        merged_y = 0.0
        cur_start, cur_end = intervals[0]
        for y0, y1 in intervals[1:]:
            if y0 <= cur_end + _EPS:
                cur_end = max(cur_end, y1)
            else:
                merged_y += cur_end - cur_start
                cur_start, cur_end = y0, y1
        merged_y += cur_end - cur_start
        area += (x1 - x0) * merged_y
    return area


def _supported_area(pl: Placement, supports: list[Placement]) -> float:
    rects = []
    for s in supports:
        x0 = max(pl.x, s.x)
        y0 = max(pl.y, s.y)
        x1 = min(pl.x + pl.length_mm, s.x + s.length_mm)
        y1 = min(pl.y + pl.width_mm, s.y + s.width_mm)
        if x1 - x0 > _EPS and y1 - y0 > _EPS:
            rects.append((x0, y0, x1 - x0, y1 - y0))
    return _rect_union_area(rects)


def _mass(p: Placement) -> float | None:
    """The mass this placement was planned with (verified gross, else net)."""
    value = wsem.mass_of(p)
    return value if value is not None and value > 0 else None


def validate(packages: list[CargoPackage], placements: list[Placement],
             unplaced: list[dict], container: ContainerProfile,
             strategy_bounds: dict | None = None,
             stack_trial: bool = False,
             constraints: dict | None = None) -> ValidationResult:
    findings: list[ValidationFinding] = []
    has_error = False
    has_condition = False
    missing_dims = False
    required = {p.cargo_id: p for p in packages}
    by_id = {p.cargo_id: p for p in placements}

    # Customer constraints are consumed here independently of the solver: the
    # validator re-derives the height cap, the layer caps and the stacking
    # compatibility from the placements, so an illegal plan cannot pass merely
    # because the solver believed it was valid.
    rules = constraints or {}
    customer_hard_height = rules.get("hard_height_limit_mm")
    height_limit = effective_height_limit_mm(
        container.internal_height_mm, customer_hard_height,
        rules.get("preferred_height_mm"))
    prefixes = list(rules.get("group_prefixes") or []) or group_prefixes(
        {"defaults": {"stack_compatibility": rules.get("stack_compatibility") or {}}})
    policies = policies_from_profile(
        {"defaults": {"stack_compatibility": rules.get("stack_compatibility") or {}}})
    enforce_exact = bool(rules.get("enforce_exact_layers", True))

    if not packages:
        findings.append(ValidationFinding("NO_PACKAGES", "error", "清单中没有可装柜的包装"))
        return ValidationResult("NOT_ENOUGH_DATA", findings, None)

    for p in packages:
        if not (p.length_mm and p.width_mm and p.height_mm) or min(
                p.length_mm or 0, p.width_mm or 0, p.height_mm or 0) <= 0:
            missing_dims = True
            findings.append(ValidationFinding("MISSING_DIMENSION", "error",
                                              f"{p.cargo_id} 缺少完整尺寸，无法排布", [p.cargo_id]))

    # Coverage: every required physical package appears exactly once.
    placed_ids: dict[str, int] = {}
    for pl in placements:
        placed_ids[pl.cargo_id] = placed_ids.get(pl.cargo_id, 0) + 1
    for cid, count in placed_ids.items():
        if count > 1:
            has_error = True
            findings.append(ValidationFinding("DUPLICATE_PLACEMENT", "error",
                                              f"{cid} 被放置了 {count} 次", [cid]))
    for item in unplaced:
        has_error = True
        code = str(item.get("code") or "")
        refusal = _RULE_REFUSAL_CODES.get(code)
        if refusal:
            # Two different failures wear the same "not placed" badge: "the box
            # is full" and "the customer's own layer rule refused the pair".
            # Only the first is answered by booking another container, so the
            # verdict has to say which one happened.  It stays a warning: the
            # carton is already reported as unplaced, and promoting this to an
            # error would flip a "search stopped early" plan to "impossible",
            # which is a different claim from the one being made here.
            findings.append(ValidationFinding(
                "CUSTOMER_RULE_LEFT_CARGO", "warning",
                f"{item['cargo_id']} 未装载：{item.get('reason') or refusal}（{code}）",
                [item["cargo_id"]]))
        else:
            findings.append(ValidationFinding("UNPLACED", "error",
                                              f"{item['cargo_id']} 未安置：{item['reason']}",
                                              [item["cargo_id"]]))
    for cid in required:
        if cid not in placed_ids:
            has_error = True
            findings.append(ValidationFinding("MISSING_PLACEMENT", "error",
                                              f"{cid} 未出现在方案中", [cid]))
    for cid in placed_ids:
        if cid not in required:
            has_error = True
            findings.append(ValidationFinding("UNKNOWN_PLACEMENT", "error",
                                              f"{cid} 不在货物清单中", [cid]))

    # Per-placement checks.
    for pl in placements:
        pkg = required.get(pl.cargo_id)
        if pl.x < -_EPS or pl.y < -_EPS or pl.z < -_EPS:
            has_error = True
            findings.append(ValidationFinding("NEGATIVE_COORD", "error",
                                              f"{pl.cargo_id} 坐标为负", [pl.cargo_id]))
        if pl.x + pl.length_mm > container.internal_length_mm + 1:
            has_error = True
            findings.append(ValidationFinding("LENGTH_OVERFLOW", "error",
                                              f"{pl.cargo_id} 超出箱体长度", [pl.cargo_id]))
        if pl.y + pl.width_mm > container.internal_width_mm + 1:
            has_error = True
            findings.append(ValidationFinding("WIDTH_OVERFLOW", "error",
                                              f"{pl.cargo_id} 超出箱体宽度", [pl.cargo_id]))
        if pl.z + pl.height_mm > container.internal_height_mm + 1:
            has_error = True
            findings.append(ValidationFinding("HEIGHT_OVERFLOW", "error",
                                              f"{pl.cargo_id} 超出箱体高度", [pl.cargo_id]))

        # Oriented dimensions must match the package's allowed orientation.
        if pkg is not None and pkg.length_mm and pkg.width_mm and pkg.height_mm:
            expected = ((pkg.width_mm, pkg.length_mm, pkg.height_mm) if pl.rotated
                        else (pkg.length_mm, pkg.width_mm, pkg.height_mm))
            actual = (pl.length_mm, pl.width_mm, pl.height_mm)
            if any(abs(a - e) > 0.5 for a, e in zip(actual, expected)):
                has_error = True
                findings.append(ValidationFinding(
                    "ORIENTATION_MISMATCH", "error",
                    f"{pl.cargo_id} 摆放尺寸 {actual[0]:g}×{actual[1]:g}×{actual[2]:g} 与包装尺寸/朝向不一致",
                    [pl.cargo_id],
                ))
            if pl.rotated and not pkg.can_rotate_90:
                has_error = True
                findings.append(ValidationFinding("ROTATION_NOT_ALLOWED", "error",
                                                  f"{pl.cargo_id} 不允许 90° 旋转却被旋转", [pl.cargo_id]))

        # Door opening.  We do not model tilting; a tall package is a
        # conditional warning, an impossible horizontal cross-section is an error.
        if pkg is not None:
            horizontal = min(pl.length_mm, pl.width_mm) if pkg.can_rotate_90 else pl.width_mm
            if horizontal > container.door_width_mm + _EPS:
                has_error = True
                findings.append(ValidationFinding(
                    "DOOR_WIDTH_EXCEEDED", "error",
                    f"{pl.cargo_id} 最小水平边 {horizontal:g}mm 超过箱门净宽 {container.door_width_mm}mm",
                    [pl.cargo_id],
                ))
            elif container.door_width_mm - horizontal < 20:
                has_condition = True
                findings.append(ValidationFinding(
                    "DOOR_WIDTH_TIGHT", "warning",
                    f"{pl.cargo_id} 与箱门净宽仅余 {container.door_width_mm - horizontal:g}mm",
                    [pl.cargo_id],
                ))
            if pl.height_mm > container.door_height_mm + _EPS:
                has_condition = True
                findings.append(ValidationFinding(
                    "DOOR_HEIGHT_EXCEEDED", "warning",
                    f"{pl.cargo_id} 高度 {pl.height_mm:g}mm 超过箱门净高 {container.door_height_mm}mm；"
                    "需确认倾斜装入姿态，本方案未建模倾斜",
                    [pl.cargo_id],
                ))
            elif container.door_height_mm - pl.height_mm < 20:
                has_condition = True
                findings.append(ValidationFinding(
                    "DOOR_HEIGHT_TIGHT", "warning",
                    f"{pl.cargo_id} 与箱门净高仅余 {container.door_height_mm - pl.height_mm:g}mm",
                    [pl.cargo_id],
                ))

        # Roof drop near the side walls.
        #
        # The corner height is the height at which the arched roof meets the side
        # wall.  It is NOT a ceiling: cargo standing in the middle of the box may
        # legitimately reach ``internal_height_mm``.  So this is a conditional
        # warning for cargo that is both against a side wall and tall enough to
        # reach the roof edge — never an error, and never a limit applied to the
        # whole floor.
        if container.corner_height_mm is not None:
            near_side = pl.y < 300 or pl.y + pl.width_mm > container.internal_width_mm - 300
            if near_side and pl.z + pl.height_mm > container.corner_height_mm:
                has_condition = True
                approximate = getattr(container, "corner_height_is_approximate", False)
                height_text = f"{'约 ' if approximate else ''}{container.corner_height_mm}mm"
                suffix = ("；该边角高度为估算值，仅作提醒，不作为全箱限高"
                          if approximate else "")
                findings.append(ValidationFinding(
                    "SIDE_ROOF_CLEARANCE", "warning",
                    f"{pl.cargo_id} 靠侧壁且顶部 {pl.z + pl.height_mm:g}mm 超过侧边较低净高 "
                    f"{height_text}{suffix}",
                    [pl.cargo_id],
                ))

    # Customer hard height limit (e.g. 2150 mm) and per-group layer caps.
    # Recomputed from coordinates: a 2200 mm stack inside a 2393 mm box is a
    # violation even though it passes the box-ceiling check above.  One finding
    # per stack keeps the report readable; the members list names every piece.
    if policies or height_limit is not None or any(
            p.exact_stack_layers is not None or p.min_stack_layers is not None
            or p.p_sales_exact_two_layers for p in packages):
        for group in stack_groups_from_placements(placements):
            members = group["members"]
            base_pkg = required.get(group["base"])
            group_key = group_of(
                (getattr(base_pkg, "case_id", None) or group["base"]) if base_pkg else group["base"],
                prefixes)
            policy = policy_for(group_key, policies) if policies else None
            layers = int(group["layers"])
            reported: set[str] = set()
            if policy is not None and policy.declared:
                cap = policy.max_layers_for_height(
                    getattr(base_pkg, "height_mm", None) if base_pkg else None)
                if layers > cap:
                    has_error = True
                    findings.append(ValidationFinding(
                        "CUSTOMER_LAYER_LIMIT_EXCEEDED", "error",
                        f"货垛 {group['base']} 共 {layers} 层，超过客户对 {group_key or '未分组'} "
                        f"规定的 {cap} 层上限",
                        members,
                    ))
                if enforce_exact and policy.exact_layers is not None and layers != policy.exact_layers:
                    has_error = True
                    reported.add("CUSTOMER_EXACT_LAYERS_VIOLATED")
                    findings.append(ValidationFinding(
                        "CUSTOMER_EXACT_LAYERS_VIOLATED", "error",
                        f"货垛 {group['base']} 共 {layers} 层，客户要求 {group_key or '该组'} "
                        f"恰好 {policy.exact_layers} 层",
                        members,
                    ))
            # Per-package layer rules, rebuilt from the placements rather than
            # read back from the solver.  A P（双层）carton that ended up alone is
            # a hard violation even when no group policy applies to it.
            for member in members:
                pkg = required.get(member)
                if pkg is None:
                    continue
                is_p_sales = bool(getattr(pkg, "p_sales_exact_two_layers", False))
                exact_pkg = getattr(pkg, "exact_stack_layers", None)
                min_pkg = getattr(pkg, "min_stack_layers", None)
                if enforce_exact and exact_pkg is not None and layers != int(exact_pkg):
                    code = ("P_SALES_LAYER_REQUIREMENT_VIOLATED" if is_p_sales
                            else "CUSTOMER_EXACT_LAYERS_VIOLATED")
                    if code in reported:
                        continue
                    reported.add(code)
                    has_error = True
                    findings.append(ValidationFinding(
                        code, "error",
                        f"货垛 {group['base']} 共 {layers} 层，"
                        f"{'P（双层）要求' if is_p_sales else '客户要求该件'}恰好 {int(exact_pkg)} 层",
                        members,
                    ))
                elif min_pkg is not None and layers < int(min_pkg):
                    code = ("P_SALES_LAYER_REQUIREMENT_VIOLATED" if is_p_sales
                            else "CUSTOMER_MIN_LAYERS_VIOLATED")
                    if code in reported:
                        continue
                    reported.add(code)
                    has_error = True
                    findings.append(ValidationFinding(
                        code, "error",
                        f"货垛 {group['base']} 共 {layers} 层，少于客户要求的 "
                        f"{int(min_pkg)} 层下限",
                        members,
                    ))
            if height_limit is not None and group["top_height_mm"] > height_limit + _EPS:
                has_error = True
                findings.append(ValidationFinding(
                    "STACK_HEIGHT_LIMIT_EXCEEDED", "error",
                    f"货垛 {group['base']} 垛高 {group['top_height_mm']:.0f}mm 超过上限 "
                    f"{height_limit:.0f}mm",
                    members,
                ))
            if policies:
                for member in members:
                    node = by_id.get(member)
                    if node is None:
                        continue
                    for support in node.support_below:
                        parent = by_id.get(support)
                        if parent is None:
                            continue
                        parent_pkg = required.get(support)
                        child_pkg = required.get(member)
                        parent_group = group_of(
                            (getattr(parent_pkg, "case_id", None) or support)
                            if parent_pkg else support, prefixes)
                        child_group = group_of(
                            (getattr(child_pkg, "case_id", None) or member)
                            if child_pkg else member, prefixes)
                        ok, reason = compatible(parent_group, child_group, policies)
                        if not ok:
                            has_error = True
                            findings.append(ValidationFinding(
                                "STACK_INCOMPATIBLE", "error",
                                f"{member}（{child_group or '未分组'}）不得叠放在 "
                                f"{support}（{parent_group or '未分组'}）之上：{reason}",
                                [member, support],
                            ))

    # Same-size-only is re-judged here from the placed dimensions, not from the
    # solver's stack list: the question is what physically sits on what, and the
    # solver's own answer is exactly the thing under test.  Orientation is taken
    # from the placement, so a pair the solver thought identical but laid down
    # differently is still caught when the rule says orientation must match.
    same = rules.get("same_size") or {}
    if str(same.get("mode") or "") == "only":
        tolerance = float(same.get("tolerance_mm") or 0)
        compare_orientation = bool(same.get("compare_orientation", True))
        for pl in placements:
            for support_id in pl.support_below:
                below = by_id.get(support_id)
                if below is None:
                    continue
                child_edges = [pl.length_mm, pl.width_mm]
                parent_edges = [below.length_mm, below.width_mm]
                if compare_orientation:
                    child_edges.sort()
                    parent_edges.sort()
                if (abs(child_edges[0] - parent_edges[0]) > tolerance + _EPS
                        or abs(child_edges[1] - parent_edges[1]) > tolerance + _EPS):
                    has_error = True
                    findings.append(ValidationFinding(
                        "SAME_SIZE_ONLY_VIOLATED", "error",
                        f"{pl.cargo_id}（{child_edges[0]:g}×{child_edges[1]:g}mm）叠放在 "
                        f"{support_id}（{parent_edges[0]:g}×{parent_edges[1]:g}mm）上，"
                        f"但条件要求仅允许同尺寸叠放（容差 {tolerance:g}mm）",
                        [pl.cargo_id, support_id],
                    ))
        if unplaced:
            # "It does not fit" and "it does not fit under this rule" are
            # different answers to the same question, and only one of them means
            # the cargo has to be re-booked.  The rule is named; whether it is
            # the cause is left to a run with the rule off, because claiming
            # causation from one solve would be a guess.
            has_condition = True
            findings.append(ValidationFinding(
                "SAME_SIZE_ONLY_LEFT_CARGO", "warning",
                f"以「仅允许同尺寸叠放」求解时 {len(unplaced)} 件未能安置"
                f"（{', '.join(str(item.get('cargo_id')) for item in unplaced[:8])}）；"
                "该条件收窄了可叠放组合，是否确由它造成，需在同一清单上关闭该条件复算确认",
                [str(item.get("cargo_id")) for item in unplaced],
            ))

    # True 3D pairwise overlap: touching faces are allowed, interpenetration is not.
    for i in range(len(placements)):
        a = placements[i]
        for j in range(i + 1, len(placements)):
            b = placements[j]
            if (a.x < b.x + b.length_mm - _EPS and a.x + a.length_mm > b.x + _EPS
                    and a.y < b.y + b.width_mm - _EPS and a.y + a.width_mm > b.y + _EPS
                    and a.z < b.z + b.height_mm - _EPS and a.z + a.height_mm > b.z + _EPS):
                has_error = True
                findings.append(ValidationFinding("OVERLAP", "error",
                                                  f"{a.cargo_id} 与 {b.cargo_id} 三维重叠",
                                                  [a.cargo_id, b.cargo_id]))

    # V3.7.2 M3：支撑图必须是有向无环图。
    # 有环说明快照被写坏了，任何递归的载荷/层数计算都会失真；
    # 必须显式报出来，而不是靠 seen 集合静默截断成 0 层。
    cycles = find_support_cycles([
        {"cargo_id": p.cargo_id, "support_below": list(p.support_below or [])}
        for p in placements])
    for cyc in cycles[:3]:
        has_error = True
        findings.append(ValidationFinding(
            "SUPPORT_CYCLE", "error",
            "支撑关系成环：" + " → ".join(cyc),
            list(dict.fromkeys(cyc))))

    # Stack support and cumulative load.
    children: dict[str, list[Placement]] = {pl.cargo_id: [] for pl in placements}
    for pl in placements:
        if pl.z > _EPS:
            if not pl.support_below:
                has_error = True
                findings.append(ValidationFinding("FLOATING_PACKAGE", "error",
                                                  f"{pl.cargo_id} 悬空（z={pl.z:g}），没有支撑包装",
                                                  [pl.cargo_id]))
                continue
            supports = [by_id.get(sid) for sid in pl.support_below]
            existing = [s for s in supports if s is not None]
            if len(existing) != len(pl.support_below):
                has_error = True
                findings.append(ValidationFinding("SUPPORT_MISSING", "error",
                                                  f"{pl.cargo_id} 的支撑包装不存在", [pl.cargo_id]))
            if not existing:
                continue
            for s in existing:
                children.setdefault(s.cargo_id, []).append(pl)
                if abs((s.z + s.height_mm) - pl.z) > 1:
                    has_error = True
                    findings.append(ValidationFinding(
                        "SUPPORT_GAP", "error",
                        f"{pl.cargo_id} 底面 z={pl.z:g} 与支撑 {s.cargo_id} 顶面 "
                        f"z={s.z + s.height_mm:g} 不接触",
                        [pl.cargo_id, s.cargo_id],
                    ))
            covered = _supported_area(pl, existing)
            required_area = pl.length_mm * pl.width_mm
            # 有效支撑比例阈值。默认 1.0 —— 这是既有权威口径（底面必须被完全
            # 覆盖），此处只把它显式化成可配置项，不改变默认行为。
            # 业务若确认可以放宽，通过档案 support_ratio_threshold 下发，
            # 届时这里才允许部分覆盖；未下发时一律按 100% 判。
            ratio_need = float(rules.get("support_ratio_threshold") or 1.0)
            if covered + 1 < required_area * ratio_need:
                has_error = True
                if ratio_need >= 1.0:
                    detail = f"{pl.cargo_id} 仅 {covered / required_area * 100:.0f}% 底面积被支撑"
                else:
                    detail = (f"{pl.cargo_id} 仅 {covered / required_area * 100:.0f}% 底面积"
                              f"被支撑，低于该档案要求的 {ratio_need * 100:.0f}%")
                findings.append(ValidationFinding(
                    "INSUFFICIENT_SUPPORT", "error", detail, [pl.cargo_id]))
            # --- V3.7.2 M3：联合承托的几何质量 --------------------------------
            # 面积够，不等于放得稳。A、B 两件分得很开时，C 横跨过去：并集面积
            # 可能刚好 100%，但重心落在中间的缝上，箱子实际是"架在两条凳子上"。
            # 这里把几何事实算出来并单独成条，不改上面那条面积判定，
            # 也不把几何结论冒充承压结论。
            geom = analyze_support(
                {"cargo_id": pl.cargo_id, "x": pl.x, "y": pl.y, "z": pl.z,
                 "length_mm": pl.length_mm, "width_mm": pl.width_mm,
                 "height_mm": pl.height_mm},
                [{"cargo_id": s.cargo_id, "x": s.x, "y": s.y, "z": s.z,
                  "length_mm": s.length_mm, "width_mm": s.width_mm,
                  "height_mm": s.height_mm} for s in existing],
            )
            if not geom.center_supported:
                has_error = True
                findings.append(ValidationFinding(
                    "CENTER_OF_MASS_UNSUPPORTED", "error",
                    f"{pl.cargo_id} 由 {len(existing)} 件支撑，但重心投影落在"
                    f"支撑空隙上（覆盖 {geom.ratio * 100:.0f}%，需跨越 "
                    f"{geom.max_gap_mm:.0f}mm），存在倾覆风险",
                    [pl.cargo_id] + list(geom.support_ids),
                ))
            # 桥接：跨度多大算"必须提供跨距承载证据"，业务尚未给定权威阈值。
            # 未配置时按最保守口径处理——只要真的存在跨度，就降级为 CONDITIONAL
            # 并写明"缺少证据"，而不是替业务默认它安全。
            bridge_limit = rules.get("support_bridge_gap_mm")
            if geom.max_gap_mm > 1.0:
                if bridge_limit is None:
                    has_condition = True
                    findings.append(ValidationFinding(
                        "SUPPORT_BRIDGE_UNVERIFIED", "warning",
                        f"{pl.cargo_id} 的支撑存在 {geom.max_gap_mm:.0f}mm 无支撑跨度，"
                        "缺少箱体跨距承载证据，且未配置 bridge 阈值，按条件性处理",
                        [pl.cargo_id],
                    ))
                elif geom.max_gap_mm > float(bridge_limit):
                    has_condition = True
                    findings.append(ValidationFinding(
                        "SUPPORT_BRIDGE_UNVERIFIED", "warning",
                        f"{pl.cargo_id} 的无支撑跨度 {geom.max_gap_mm:.0f}mm 超过允许的 "
                        f"{float(bridge_limit):.0f}mm，缺少跨距承载证据",
                        [pl.cargo_id],
                    ))
            if geom.height_mismatch:
                has_condition = True
                names = "、".join(m["cargo_id"] for m in geom.height_mismatch[:4])
                findings.append(ValidationFinding(
                    "SUPPORT_HEIGHT_MISMATCH", "warning",
                    f"{pl.cargo_id} 下方 {names} 的顶面与底面不齐（最高差 "
                    f"{max(abs(m['delta_mm']) for m in geom.height_mismatch):.0f}mm），"
                    "未经确认的垫平结构不得视为共面承托",
                    [pl.cargo_id] + [m["cargo_id"] for m in geom.height_mismatch],
                ))
            for s in existing:
                sp = required.get(s.cargo_id)
                if sp is None:
                    continue
                if not sp.stackable or not sp.stackable_known:
                    if stack_trial:
                        has_condition = True
                        findings.append(ValidationFinding(
                            "STACK_TRIAL_UNVERIFIED", "warning",
                            f"{s.cargo_id} 未确认可堆码，双层方案仅作几何试排，承压待确认",
                            [s.cargo_id],
                        ))
                    else:
                        has_error = True
                        findings.append(ValidationFinding(
                            "STACK_NOT_CONFIRMED", "error",
                            f"{s.cargo_id} 未确认可堆码，却被用作下层支撑",
                            [s.cargo_id],
                        ))
                if sp.max_top_load_kg is None or sp.max_stack_layers is None:
                    if stack_trial:
                        has_condition = True
                        findings.append(ValidationFinding(
                            "TOP_LOAD_UNVERIFIED", "warning",
                            f"{s.cargo_id} 缺少已确认的允许顶载或最大堆码层数；仅几何试排",
                            [s.cargo_id],
                        ))
                    else:
                        has_error = True
                        findings.append(ValidationFinding(
                            "STACK_DATA_MISSING", "error",
                            f"{s.cargo_id} 缺少已确认的允许顶载或最大堆码层数",
                            [s.cargo_id],
                        ))
                if not pkg_stackable(required.get(pl.cargo_id)):
                    has_condition = True
                    findings.append(ValidationFinding(
                        "STACKED_PACKAGE_UNKNOWN", "warning",
                        f"{pl.cargo_id} 被堆码但其自身可堆码状态未确认",
                        [pl.cargo_id],
                    ))

    def subtree_load(pid: str, seen: set[str] | None = None) -> float:
        seen = seen or set()
        if pid in seen:
            return 0.0
        seen.add(pid)
        node = by_id.get(pid)
        own = _mass(node) if node else 0.0
        total = own or 0.0
        for child in children.get(pid, []):
            total += subtree_load(child.cargo_id, seen)
        return total

    def subtree_layers(pid: str, seen: set[str] | None = None) -> int:
        seen = seen or set()
        if pid in seen:
            return 0
        seen.add(pid)
        kids = children.get(pid, [])
        return 1 + (max((subtree_layers(c.cargo_id, seen) for c in kids), default=0))

    for pl in placements:
        pkg = required.get(pl.cargo_id)
        if pkg is None:
            continue
        above = subtree_load(pl.cargo_id) - (_mass(pl) or 0.0)
        if pkg.max_top_load_kg is not None and above > pkg.max_top_load_kg + _EPS:
            has_error = True
            findings.append(ValidationFinding(
                "TOP_LOAD_EXCEEDED", "error",
                f"{pl.cargo_id} 上方累计载荷 {above:.1f}kg 超过允许顶载荷 {pkg.max_top_load_kg:.1f}kg",
                [pl.cargo_id],
            ))
        layers = subtree_layers(pl.cargo_id)
        if pkg.max_stack_layers is not None and layers > pkg.max_stack_layers:
            has_error = True
            findings.append(ValidationFinding(
                "STACK_LAYERS_EXCEEDED", "error",
                f"{pl.cargo_id} 所在堆码共 {layers} 层，超过允许 {pkg.max_stack_layers} 层",
                [pl.cargo_id],
            ))

    # Payload and floor load.
    balance: WeightBalance = compute_balance(placements, container)
    known_masses = [pl for pl in placements if _mass(pl) is not None]
    if balance.total_mass_kg > container.max_payload_kg + _EPS:
        has_error = True
        basis_note = ("" if balance.formal_payload_verified
                      else "（质量口径为净重或未核实，此超限以偏低的重量计得，"
                           "实际毛重只会更高）")
        findings.append(ValidationFinding(
            "PAYLOAD_EXCEEDED", "error",
            f"总质量 {balance.total_mass_kg:.1f}kg 超过 {container.max_payload_kg:.0f}kg"
            f"{basis_note}",
        ))
    if balance.missing_mass_ids:
        has_condition = True
        findings.append(ValidationFinding(
            "MISSING_MASS", "warning",
            f"{len(balance.missing_mass_ids)} 件缺少质量；总重与重心仅为已知部分",
            balance.missing_mass_ids,
        ))
    # Anything that is not a source-declared gross weight cannot back a formal
    # payload verdict, so the plan stays CONDITIONAL however good the geometry is.
    net_like = [pl for pl in placements if wsem.is_net_like(pl.mass_basis)]
    if net_like:
        has_condition = True
        findings.append(ValidationFinding(
            "NET_ONLY_WEIGHT", "warning",
            f"{len(net_like)} 件仅使用净重，包装自重未计；总重、载荷与重心均为暂定，"
            "不能作为正式毛重结论",
            [pl.cargo_id for pl in net_like],
        ))
    unlabelled = [pl for pl in placements if pl.mass_basis == wsem.UNLABELLED]
    if unlabelled:
        has_condition = True
        findings.append(ValidationFinding(
            "WEIGHT_BASIS_UNVERIFIED", "warning",
            f"{len(unlabelled)} 件的重量来源未标明净重或毛重；载荷结论保持 CONDITIONAL，"
            "如需正式结论请提供逐包毛重",
            [pl.cargo_id for pl in unlabelled],
        ))
    estimated = [pl for pl in placements if pl.mass_basis == wsem.ESTIMATED]
    if estimated:
        has_condition = True
        findings.append(ValidationFinding(
            "ESTIMATED_WEIGHT", "warning",
            f"{len(estimated)} 件使用估算质量；总重与重心为暂定",
            [pl.cargo_id for pl in estimated],
        ))
    if container.floor_load_kg_per_m2:
        floor_area_m2 = (container.internal_length_mm * container.internal_width_mm) / 1e6
        if floor_area_m2 > 0:
            average = balance.total_mass_kg / floor_area_m2
            if average > container.floor_load_kg_per_m2 + _EPS:
                has_error = True
                findings.append(ValidationFinding(
                    "FLOOR_LOAD_EXCEEDED", "error",
                    f"平均地板载荷 {average:.1f}kg/m² 超过 {container.floor_load_kg_per_m2:g}kg/m²",
                ))
        for pl in placements:
            if _mass(pl) is None:
                continue
            area_m2 = (pl.length_mm * pl.width_mm) / 1e6
            if area_m2 <= 0:
                continue
            effective = subtree_load(pl.cargo_id)
            local = effective / area_m2
            if local > container.floor_load_kg_per_m2 + _EPS:
                has_error = True
                findings.append(ValidationFinding(
                    "LOCAL_FLOOR_LOAD_EXCEEDED", "error",
                    f"{pl.cargo_id} 局部地板载荷 {local:.1f}kg/m² 超过 "
                    f"{container.floor_load_kg_per_m2:g}kg/m²",
                    [pl.cargo_id],
                ))

    # Optional approved CG limits.
    if balance.cg_x_mm is not None:
        if container.max_cg_offset_x_mm is not None and abs(balance.offset_x_from_mid_mm or 0) > container.max_cg_offset_x_mm:
            has_error = True
            findings.append(ValidationFinding(
                "CG_X_LIMIT_EXCEEDED", "error",
                f"纵向重心偏移 {balance.offset_x_from_mid_mm:+.1f}mm 超过配置限值 "
                f"±{container.max_cg_offset_x_mm:g}mm",
            ))
        if container.max_cg_offset_y_mm is not None and abs(balance.offset_y_from_centre_mm or 0) > container.max_cg_offset_y_mm:
            has_error = True
            findings.append(ValidationFinding(
                "CG_Y_LIMIT_EXCEEDED", "error",
                f"横向重心偏移 {balance.offset_y_from_centre_mm:+.1f}mm 超过配置限值 "
                f"±{container.max_cg_offset_y_mm:g}mm",
            ))
        if container.max_cg_height_mm is not None and balance.cg_z_mm is not None and balance.cg_z_mm > container.max_cg_height_mm:
            has_error = True
            findings.append(ValidationFinding(
                "CG_HEIGHT_LIMIT_EXCEEDED", "error",
                f"垂直重心 {balance.cg_z_mm:.1f}mm 超过配置限值 {container.max_cg_height_mm:g}mm",
            ))

    # A mass the source stated without labelling net or gross is still a mass.
    # Reading only ``gross_weight_kg``/``net_weight_kg`` here used to declare
    # "no usable mass" for a sheet whose weight column is headed 小计重量, and
    # the whole plan fell back to NOT_ENOUGH_DATA although every package had a
    # number -- which is a data problem we invent ourselves.
    if not any((wsem.planning_mass(p) or 0) > 0 for p in packages):
        findings.append(ValidationFinding("NO_KNOWN_MASS", "error",
                                          "所有包装都缺少可用质量，无法计算重量与重心"))
        return ValidationResult("NOT_ENOUGH_DATA", findings, balance.to_dict())
    if missing_dims:
        return ValidationResult("NOT_ENOUGH_DATA", findings, balance.to_dict())

    if strategy_bounds:
        allowed_end = float(strategy_bounds["allowed_end_mm"])
        target_end = float(strategy_bounds["target_end_mm"])
        reserve_start = float(strategy_bounds["reserve_start_mm"])
        allow_expansion = bool(strategy_bounds["allow_expansion"])
        for pl in placements:
            right = pl.y + pl.width_mm
            if pl.y < -_EPS or right > allowed_end + 1:
                has_error = True
                findings.append(ValidationFinding(
                    "ONE_SIDE_BOUNDARY", "error",
                    f"{pl.cargo_id} 超出单侧允许装载边界 {allowed_end:.0f}mm",
                    [pl.cargo_id],
                ))
            elif not allow_expansion and right > target_end + 1:
                has_error = True
                findings.append(ValidationFinding(
                    "BUFFER_LOCKED", "error",
                    f"{pl.cargo_id} 进入中间缓冲区，但 allow_expansion=false",
                    [pl.cargo_id],
                ))
            if right > reserve_start + 1:
                has_error = True
                findings.append(ValidationFinding(
                    "RESERVE_VIOLATION", "error",
                    f"{pl.cargo_id} 侵入右侧 20% 强制预留区",
                    [pl.cargo_id],
                ))
            if pl.z + pl.height_mm > container.internal_height_mm + 1:
                has_error = True

    if has_error:
        status = "INFEASIBLE"
    elif has_condition:
        status = "CONDITIONAL"
    else:
        status = "FEASIBLE"
    return ValidationResult(status=status, findings=findings, balance=balance.to_dict())


def pkg_stackable(pkg: CargoPackage | None) -> bool:
    return bool(pkg and pkg.stackable and pkg.stackable_known)
