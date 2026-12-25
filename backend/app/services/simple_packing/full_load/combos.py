"""客户规则驱动的合法堆叠组合生成与验证。

生成底货+上层的候选组合，逐组合验证：类别相容、层数限制、总高、朝向、
毛重/顶载、支撑面积。每件货物记录 stack_group_id、层级、直接承托、
所承托上层、累计上层载荷、支撑面积、适用规则编号、验证结果。

只做规则判断与组合枚举；三维落位交给现有 Solver。
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from .rules import (
    ParsedCargo, cargo_name_of, category_of, is_p_sales, merge_layer_rules,
)


@dataclass
class StackMember:
    """堆叠组中的一件货，承托关系可表达一件上层由多个底货共同支撑。"""
    cargo_id: str
    source_ref: dict
    category: str
    layer: int
    name: str | None = None
    color_group: str | None = None
    max_layers: int | None = None
    x_mm: float = 0.0
    y_mm: float = 0.0
    z_mm: float = 0.0
    length_mm: float = 0.0
    width_mm: float = 0.0
    height_mm: float = 0.0
    rotated: bool = False
    weight_kg: float | None = None
    support_below: list[str] = field(default_factory=list)
    supports_above: list[str] = field(default_factory=list)
    contact_area_mm2: dict[str, float] = field(default_factory=dict)
    accumulated_load_kg: float = 0.0
    rule_ids: list[str] = field(default_factory=list)
    verification: str = "PENDING"

    def to_dict(self) -> dict:
        return {
            "cargo_id": self.cargo_id, "source_ref": self.source_ref,
            "category": self.category, "layer": self.layer,
            "name": self.name, "color_group": self.color_group,
            "max_layers": self.max_layers,
            "x_mm": self.x_mm, "y_mm": self.y_mm, "z_mm": self.z_mm,
            "length_mm": self.length_mm, "width_mm": self.width_mm,
            "height_mm": self.height_mm, "rotated": self.rotated,
            "weight_kg": self.weight_kg,
            "support_below": self.support_below,
            "supports_above": self.supports_above,
            "contact_area_mm2": self.contact_area_mm2,
            "accumulated_load_kg": round(self.accumulated_load_kg, 4),
            "rule_ids": self.rule_ids, "verification": self.verification,
        }


@dataclass
class StackGroup:
    stack_group_id: str
    members: list[StackMember] = field(default_factory=list)
    rule_ids: list[str] = field(default_factory=list)
    verification: str = "PENDING"
    failures: list[str] = field(default_factory=list)

    @property
    def layer_count(self) -> int:
        return max((m.layer for m in self.members), default=-1) + 1

    @property
    def height_mm(self) -> float:
        return max((m.z_mm + m.height_mm for m in self.members), default=0.0)

    def to_dict(self) -> dict:
        return {
            "stack_group_id": self.stack_group_id,
            "layer_count": self.layer_count,
            "height_mm": round(self.height_mm, 2),
            "rule_ids": sorted(set(self.rule_ids)),
            "verification": self.verification,
            "failures": self.failures,
            "bottom_cargo_ids": [m.cargo_id for m in self.members if m.layer == 0],
            "upper_cargo_ids": [m.cargo_id for m in self.members if m.layer > 0],
            "members": [m.to_dict() for m in self.members],
        }


def footprint(c: ParsedCargo, rotated: bool = False) -> tuple[float, float]:
    if rotated:
        return c.width_mm, c.length_mm
    return c.length_mm, c.width_mm


def _fits_on(*, top: ParsedCargo, bottom: ParsedCargo) -> bool:
    """上层底面能否完整落在下层底面上（允许下层旋转 90°）。"""
    for rot in (False, True):
        pl, pw = footprint(bottom, rot)
        ol, ow = footprint(top)
        if ol <= pl + 1e-6 and ow <= pw + 1e-6:
            return True
    return False


def _mass_pair_ok(bottom: ParsedCargo, top: ParsedCargo, policy: dict) -> bool:
    """上层是否可能合法压在 ``bottom`` 上——只看质量倒挂，与 Solver 同口径。

    配垛必须在 Solver 之前就排除物理上不被接受的组合：一旦把「重箱压轻箱」
    配成一组，整组是不可拆的，Solver 只落位下面那件、上面那件静默变成未装，
    报告里既没有错误码也没有原因。这里按客户档案声明的容差判定，
    容差与超底板系数缺失时按 Solver 默认（0%、不启用），不自行放宽。
    """
    bottom_mass = bottom.weight_kg
    top_mass = top.weight_kg
    if bottom_mass is None or top_mass is None:
        return True  # 重量缺失交给 Solver 的 MASS_UNKNOWN 判，不在这里猜
    tolerance = 1.0 + float(policy.get("mass_inversion_tolerance_pct") or 0.0) / 100.0
    if top_mass <= bottom_mass * tolerance + 1e-6:
        return True
    ratio = policy.get("oversize_base_area_ratio")
    if ratio is None:
        return False
    base_area = float(bottom.length_mm or 0) * float(bottom.width_mm or 0)
    this_area = float(top.length_mm or 0) * float(top.width_mm or 0)
    if base_area <= 0 or this_area <= 0:
        return False
    return (base_area / this_area) >= float(ratio)


def rect_overlap(a: tuple[float, float, float, float],
                 b: tuple[float, float, float, float]) -> tuple[float, float]:
    """两矩形 (x, y, l, w) 的重叠面积；无重叠返回 (0,0)。"""
    x1 = max(a[0], b[0]); y1 = max(a[1], b[1])
    x2 = min(a[0] + a[2], b[0] + b[2])
    y2 = min(a[1] + a[3], b[1] + b[3])
    if x2 <= x1 or y2 <= y1:
        return 0.0, 0.0
    return (x2 - x1) * (y2 - y1), (x2 - x1)


#: 奇数件消化策略。pair_only 是历史行为（只两两配对，落单件原样保留）；
#: triple_first 允许把落单件并入已有垛/构造三件垛，是显式选择、不改客户规则。
ODD_GROUP_MODES = ("pair_only", "triple_first")


def _category_ok(c: ParsedCargo, other: ParsedCargo,
                 constraints: dict[str, dict]) -> bool:
    """两类能否同垛：同类或彼此 allowed_with 明确允许。"""
    cat = c.category
    allowed = set(constraints.get(c.cargo_id, {}).get("allowed_with") or [])
    other_allowed = set(constraints.get(other.cargo_id, {}).get("allowed_with") or [])
    return cat == other.category or other.category in allowed or cat in other_allowed


def _try_triple(bottom: ParsedCargo, middle: ParsedCargo, top: ParsedCargo,
                constraints: dict[str, dict], stack_policy: dict,
                hard_height: float) -> tuple[bool, str]:
    """验证三件能否自底向上成一个合法三层垛。

    逐层复核底面完整支撑与质量不倒挂（与 Solver 同口径），总高不超档案硬顶。
    不在此处放宽任何规则；只判断既有规则下是否可行。
    """
    for upper, lower in ((middle, bottom), (top, middle)):
        if not _category_ok(lower, upper, constraints):
            return False, "CATEGORY_INCOMPATIBLE"
        if not _fits_on(top=upper, bottom=lower):
            return False, "FOOTPRINT_NOT_SUPPORTED"
        if not _mass_pair_ok(lower, upper, stack_policy):
            return False, "MASS_INVERSION"
    con_b = constraints.get(bottom.cargo_id, {})
    con_m = constraints.get(middle.cargo_id, {})
    con_t = constraints.get(top.cargo_id, {})
    for con in (con_b, con_m, con_t):
        if con.get("exact_layers") == 2:
            return False, "EXACT_TWO_LAYERS"
        mx = con.get("max_layers")
        if mx is not None and int(mx) < 3:
            return False, "MAX_LAYERS_LT_THREE"
    total_h = bottom.height_mm + middle.height_mm + top.height_mm
    if total_h > hard_height:
        return False, f"HEIGHT_EXCEEDED:{total_h:.0f}>{hard_height:.0f}"
    return True, "TRIPLE_STRUCTURE_PASS"


def build_groups(cargos: list[ParsedCargo], profile: dict | None,
                 *, prefer_same_name: bool = True,
                 voluntary_same_name_pairs: bool = False,
                 odd_group_mode: str = "pair_only") -> dict:
    """按客户规则生成候选堆叠组。

    规则驱动而非类别名拼接：只有 stack_compatibility.allowed_with 明确允许的
    类别才能同垛；min/max/exact_layers 与 P（双层）精确双层合并为最严约束。
    返回 {"groups": [...], "singles": [...], "constraints": {...}}。
    """
    rules = ((profile or {}).get("defaults") or {}).get("stack_compatibility") or {}
    profile_rules = (profile or {}).get("rules") or []
    stack_policy = ((profile or {}).get("defaults") or {}).get("stacking_policy") or {}
    hard_height = float(((profile or {}).get("defaults") or {}).get(
        "hard_height_limit_mm") or 2150)

    by_id = {c.cargo_id: c for c in cargos}
    constraints: dict[str, dict] = {}
    for c in cargos:
        merged = merge_layer_rules(c, rules, profile_rules)
        constraints[c.cargo_id] = merged

    groups: list[StackGroup] = []
    singles: list[ParsedCargo] = []
    used: set[str] = set()
    gid = 0

    def _single_group(c: ParsedCargo, verification: str = "SINGLE") -> StackGroup:
        nonlocal gid
        gid += 1
        g = StackGroup(stack_group_id=f"SG-{gid:03d}",
                       rule_ids=constraints[c.cargo_id].get("rule_ids") or [])
        g.members.append(StackMember(
            cargo_id=c.cargo_id, source_ref=c.source_ref, category=c.category,
            name=cargo_name_of(c), color_group=c.color_group,
            max_layers=constraints[c.cargo_id].get("max_layers"),
            layer=0, length_mm=c.length_mm, width_mm=c.width_mm,
            height_mm=c.height_mm, weight_kg=c.weight_kg,
            rule_ids=constraints[c.cargo_id].get("rule_ids") or [],
            verification=verification,
        ))
        g.verification = verification
        return g

    def _stack_group(items: tuple[ParsedCargo, ...] | list[ParsedCargo],
                     verification: str, extra_rule_ids: list[str] | None = None
                     ) -> StackGroup:
        """自底向上构造 2/3/4 件垛，逐层写承托链、累计载荷与实际 z 坐标。"""
        nonlocal gid
        gid += 1
        g = StackGroup(stack_group_id=f"SG-{gid:03d}")
        g.rule_ids = list(extra_rule_ids or [])
        z_cursor = 0.0
        for i, item in enumerate(items):
            m = StackMember(
                cargo_id=item.cargo_id, source_ref=item.source_ref,
                category=item.category, layer=i,
                name=cargo_name_of(item), color_group=item.color_group,
                max_layers=constraints[item.cargo_id].get("max_layers"),
                z_mm=z_cursor,
                length_mm=item.length_mm, width_mm=item.width_mm,
                height_mm=item.height_mm, weight_kg=item.weight_kg,
                rule_ids=constraints[item.cargo_id].get("rule_ids") or [],
            )
            z_cursor += item.height_mm
            g.rule_ids += constraints[item.cargo_id].get("rule_ids") or []
            if i > 0:
                lower = items[i - 1]
                m.support_below = [lower.cargo_id]
                m.accumulated_load_kg = sum(x.weight_kg or 0.0 for x in items[i:])
                g.members[i - 1].supports_above.append(item.cargo_id)
                g.members[i - 1].contact_area_mm2[item.cargo_id] = round(
                    min(lower.length_mm, item.length_mm) *
                    min(lower.width_mm, item.width_mm), 2)
            g.members.append(m)
        g.verification = verification
        return g

    # 1) P（双层）与 exact_layers=2：优先找同底面/相容类别的货配对成双层。
    ordered = sorted(cargos, key=lambda c: (
        0 if constraints[c.cargo_id].get("exact_layers") == 2 else 1,
        0 if (constraints[c.cargo_id].get("min_layers") or 0) >= 2 else 1,
        -c.volume_m3, c.cargo_id,
    ))
    for c in ordered:
        if c.cargo_id in used:
            continue
        con = constraints[c.cargo_id]
        exact = con.get("exact_layers")
        need = exact or con.get("min_layers") or 1
        allowed = set(con.get("allowed_with") or [])
        cat = c.category
        # 找伙伴：同类别或 allowed_with 明确允许；底面能完整支撑；质量不倒挂。
        partners: list[ParsedCargo] = []
        for other in cargos:
            if other.cargo_id in used or other.cargo_id == c.cargo_id:
                continue
            ocat = other.category
            if cat != ocat and ocat not in allowed and cat not in set(
                    constraints[other.cargo_id].get("allowed_with") or []):
                continue
            if not _fits_on(top=other, bottom=c):
                continue
            # 底面放得下还不够：上层更重且超底板系数不足时 Solver 会拒绝这一层，
            # 配成整组只会让上面那件无声丢掉（既不报错也不算未装原因）。
            if not _mass_pair_ok(c, other, stack_policy):
                continue
            partners.append(other)
        # 排版偏好：先选同名货叠放，其次同类别与底面接近；这只是搜索偏好，
        # 不改变 min/max/exact 层数、相容类别和几何硬约束。
        partners.sort(key=lambda o: (
            0 if prefer_same_name and cargo_name_of(o) == cargo_name_of(c) else 1,
            0 if o.category == cat else 1,
            -(min(o.length_mm, o.width_mm) * max(o.length_mm, o.width_mm)),
            o.cargo_id,
        ))
        voluntary = False
        if need < 2 and voluntary_same_name_pairs and prefer_same_name:
            # 仅用于「同品名优先」排版：在层数上限允许的货之间主动配同名垛。
            # max=1 / exact=1 属明确禁堆，不因偏好而放开。
            if (con.get("max_layers") is None or int(con["max_layers"]) >= 2) and (
                    con.get("exact_layers") is None or int(con["exact_layers"]) >= 2):
                partners = [o for o in partners if cargo_name_of(o) == cargo_name_of(c)]
                voluntary = bool(partners)
        if (need >= 2 or voluntary) and partners:
            # triple_first：先枚举 (mate, third) 找合法三层垛，再退回两件配对。
            # 顺序很重要：若先定 mate（底面积优先）会选走 1150 大底件，
            # 剩下 640 小件无法再叠，真正的 {大底+两个小底} 组合就被错过。
            # exact=2 / P 系列在 _try_triple 内被拒，绝不放宽规则。
            triple: tuple[ParsedCargo, ParsedCargo] | None = None
            if odd_group_mode == "triple_first":
                for i, m1 in enumerate(partners):
                    if m1.cargo_id in used:
                        continue
                    for m2 in partners[i + 1:]:
                        if m2.cargo_id in used:
                            continue
                        ok, _ = _try_triple(c, m1, m2, constraints,
                                            stack_policy, hard_height)
                        if ok:
                            triple = (m1, m2)
                            break
                    if triple:
                        break
            if triple:
                mate, third = triple
                used.add(c.cargo_id); used.add(mate.cargo_id); used.add(third.cargo_id)
                groups.append(_stack_group((c, mate, third), "TRIPLE_STRUCTURE_PASS"))
            else:
                mate = partners[0]
                used.add(c.cargo_id); used.add(mate.cargo_id)
                group = _stack_group((c, mate),
                                     "VOLUNTARY_SAME_NAME_PAIR" if voluntary
                                     else "RULE_STRUCTURE_PASS")
                if c.height_mm + mate.height_mm > hard_height:
                    group.verification = "HEIGHT_EXCEEDED"
                    group.failures.append(
                        f"stack_height={c.height_mm + mate.height_mm} > {hard_height}")
                groups.append(group)
        else:
            used.add(c.cargo_id)
            singles.append(c)
            if need >= 2:
                # 没有合法伙伴 → 不是几何失败，是规则配对失败。
                singles[-1].issues.append({
                    "code": "NO_LEGAL_STACK_PARTNER",
                    "detail": f"need_layers={need}, allowed_with={sorted(allowed)}",
                })
            # 无论是否需要配对，未成组的货都必须作为单层组保留，不能丢弃。
            groups.append(_single_group(c))

    # 2) 落单件消化（仅 triple_first）。落单件按「贴到已有垛顶」与
    # 「跨货号配对」两种手段归组；两者都只是改变分组/落位顺序，不改层数规则，
    # 也不给单层件开豁免——仍不满足 min_layers 的保持落单并保留告警。
    absorbed: list[str] = []
    if odd_group_mode == "triple_first" and singles:
        by_gid = {g.stack_group_id: g for g in groups}
        for lone in list(singles):
            lone_con = constraints[lone.cargo_id]
            need = lone_con.get("exact_layers") or lone_con.get("min_layers") or 1
            if need < 2:
                continue
            if lone_con.get("exact_layers") == 2:
                # P 系列 / exact=2 只能成对，且必须同规则伙伴，不进奇数消化。
                continue
            top_of: list[tuple[StackGroup, ParsedCargo]] = []
            for g in groups:
                if len(g.members) < 2:
                    continue
                top_id = g.members[-1].cargo_id
                top_cargo = by_id.get(top_id)
                if not top_cargo:
                    continue
                top_of.append((g, top_cargo))
            # 落单件作为上层贴到已有垛顶：底面积/mass/总高全部按既有规则复核。
            # 垛顶件与落单件都已在 used 中，不能据此排除——落单消化的对象正是它们。
            candidates: list[tuple[StackGroup, ParsedCargo, str]] = []
            for g, top_cargo in top_of:
                lower = by_id.get(g.members[-2].cargo_id)
                if not lower:
                    continue
                ok, reason = _try_triple(lower, top_cargo, lone, constraints,
                                         stack_policy, hard_height)
                if ok:
                    candidates.append((g, top_cargo, reason))
            # 跨货号配对：落单件与另一件仍落在单层组里的货自成双层组。
            # 只挑未被纳入多件组的 single 成员，避免拆散已成立的垛。
            multi_members = {m.cargo_id for g in groups if len(g.members) > 1
                             for m in g.members}
            cross_partners: list[ParsedCargo] = []
            for other in cargos:
                if other.cargo_id == lone.cargo_id or other.cargo_id in multi_members:
                    continue
                if not _category_ok(lone, other, constraints):
                    continue
                if not _fits_on(top=other, bottom=lone):
                    continue
                if not _mass_pair_ok(lone, other, stack_policy):
                    continue
                cross_partners.append(other)
            absorbed_ids: list[str] = []
            if candidates:
                # 优先贴到同品名/同类的垛顶，减少混装；choice 只对排版排序。
                candidates.sort(key=lambda t: (
                    0 if cargo_name_of(t[1]) == cargo_name_of(lone) else 1,
                    t[0].stack_group_id))
                g, top_cargo, reason = candidates[0]
                ids = [m.cargo_id for m in g.members]
                trio = tuple(by_id[i] for i in ids) + (lone,)
                new_group = _stack_group(trio, "LONELY_ABSORBED_TOP")
                new_group.stack_group_id = g.stack_group_id
                new_group.failures = list(g.failures)
                groups[groups.index(g)] = new_group
                absorbed_ids = [lone.cargo_id]
                lone.issues.append({"code": "LONELY_ABSORBED_TOP",
                                    "detail": f"absorbed_into={g.stack_group_id}, check={reason}"})
            elif cross_partners:
                mate = cross_partners[0]
                group = _stack_group((lone, mate), "LONELY_CROSS_PAIR")
                groups.append(group)
                absorbed_ids = [lone.cargo_id, mate.cargo_id]
                lone.issues.append({"code": "LONELY_CROSS_PAIR",
                                    "detail": f"paired_with={mate.cargo_id}"})
            if absorbed_ids:
                used.update(absorbed_ids)
                absorbed.extend(absorbed_ids)
                # 拆掉被消化件各自原来的单人组，否则同一货会出现两次、被
                # Solver 落位成 "XY-23 / XY-23-2" 这种假的第二件。
                groups[:] = [g for g in groups
                             if not (len(g.members) == 1
                                     and g.members[0].cargo_id in absorbed_ids
                                     and g.verification == "SINGLE")]
        for lone_id in absorbed:
            singles[:] = [x for x in singles if x.cargo_id != lone_id]

    # 剩余货作为单层组（不可堆叠货、允许多层但未配对的货）。
    for c in cargos:
        if c.cargo_id in used:
            continue
        used.add(c.cargo_id)
        groups.append(_single_group(c))

    return {
        "groups": [g.to_dict() for g in groups],
        "group_objects": groups,
        "singles": [c.cargo_id for c in singles],
        "constraints": constraints,
        "hard_height_limit_mm": hard_height,
        "odd_group_mode": odd_group_mode,
        "absorbed_singles": absorbed,
    }
