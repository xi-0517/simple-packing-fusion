"""P2 配垛重建算子：允许重新组合货物，而非只搬完整堆叠组。

五种算子（每次重组后都调用 full_load.combos 的约束口径复核）：
1. Stack Destroy       — 拆散若干双层组为单件（释放配对自由度）
2. Pair Exchange       — 两个双层组交换上层货，重新验证底面/类别/高度
3. Orphan Repair       — 落单件尝试与当前落单件重新配对
4. Floor Reserve Repair— 不可堆叠货（JS/FRAGILE）从组中抽出为独立底位件
5. Color Group Rebuild — 按颜色桶重建组，保证同色同组（颜色硬约束前置）

.search control only：不改规则、柜型、Solver；每次算子产出都做合法性复核。
"""
from __future__ import annotations

import random
from copy import deepcopy

from app.services.simple_packing.full_load.combos import StackGroup, StackMember, footprint
from app.services.simple_packing.full_load.rules import ParsedCargo


def _member_from(c: ParsedCargo, constraints: dict, layer: int = 0,
                 verification: str = "SINGLE") -> StackMember:
    return StackMember(cargo_id=c.cargo_id, source_ref=c.source_ref, category=c.category,
                       layer=layer, length_mm=c.length_mm, width_mm=c.width_mm,
                       height_mm=c.height_mm, weight_kg=c.weight_kg,
                       rule_ids=constraints.get(c.cargo_id, {}).get("rule_ids") or [],
                       verification=verification)


def _legal_pair(base: ParsedCargo, upper: ParsedCargo, constraints: dict,
                hard_height: float) -> tuple[bool, str]:
    cb = constraints.get(base.cargo_id, {}); cu = constraints.get(upper.cargo_id, {})
    # 层数：base/upper 必须允许成层，upper 至少 1 层
    if cu.get("max_layers") is not None and int(cu["max_layers"]) < 1:
        return False, "UPPER_NO_LAYER"
    if cb.get("max_layers") is not None and int(cb["max_layers"]) < 2:
        return False, "BASE_NO_STACK"
    # 类别相容
    allowed = set(cb.get("allowed_with") or []); uallowed = set(cu.get("allowed_with") or [])
    if base.category != upper.category and upper.category not in allowed \
            and base.category not in uallowed:
        return False, "CATEGORY_INCOMPATIBLE"
    # 高度
    h = base.height_mm + upper.height_mm
    if h > hard_height + 1e-6:
        return False, "HEIGHT_EXCEEDED"
    # 底面完整支撑
    bl, bw = footprint(base)
    ok = any(footprint(upper, r)[0] <= bl + 1e-6 and footprint(upper, r)[1] <= bw + 1e-6
             for r in (False, True))
    if not ok:
        bl, bw = footprint(base, True)
        ok = any(footprint(upper, r)[0] <= bl + 1e-6 and footprint(upper, r)[1] <= bw + 1e-6
                 for r in (False, True))
    if not ok:
        return False, "BASE_SUPPORT_FAILED"
    return True, "OK"


def _rebuild_pair_group(base: ParsedCargo, upper: ParsedCargo, constraints: dict,
                        hard_height: float, gid: str) -> StackGroup | None:
    ok, _ = _legal_pair(base, upper, constraints, hard_height)
    if not ok:
        return None
    g = StackGroup(stack_group_id=gid,
                   rule_ids=sorted(set(constraints.get(base.cargo_id, {}).get("rule_ids") or [])
                                   | set(constraints.get(upper.cargo_id, {}).get("rule_ids") or [])))
    mb = _member_from(base, constraints, 0, "RULE_STRUCTURE_PASS")
    mu = _member_from(upper, constraints, 1, "RULE_STRUCTURE_PASS")
    mb.supports_above = [upper.cargo_id]
    mb.contact_area_mm2[upper.cargo_id] = round(min(base.length_mm, upper.length_mm)
                                                 * min(base.width_mm, upper.width_mm), 2)
    mu.support_below = [base.cargo_id]
    mu.accumulated_load_kg = upper.weight_kg or 0.0
    g.members.extend([mb, mu]); g.verification = "RULE_STRUCTURE_PASS"
    return g


def stack_destroy(groups: list[StackGroup], by_id: dict, constraints: dict,
                  rng: random.Random, max_destroy: int = 2) -> dict:
    """算子1：拆散最多 max_destroy 个双层组为单件组（合法化：单件恒合法）。"""
    out = deepcopy(groups)
    multi = [i for i, g in enumerate(out) if g.layer_count >= 2]
    rng.shuffle(multi)
    changed = []
    for idx in multi[:max_destroy]:
        g = out[idx]
        singles = []
        for m in g.members:
            c = by_id[m.cargo_id]
            sg = StackGroup(stack_group_id=f"{g.stack_group_id}-S{m.cargo_id}",
                            rule_ids=list(g.rule_ids))
            sg.members.append(_member_from(c, constraints))
            sg.verification = "SINGLE"
            singles.append(sg)
            changed.append(m.cargo_id)
        out[idx:idx + 1] = singles
    return {"groups": out, "operator": "StackDestroy", "changed": changed}


def pair_exchange(groups: list[StackGroup], by_id: dict, constraints: dict,
                  hard_height: float, rng: random.Random) -> dict:
    """算子2：两个双层组交换上层货，逐次复核；不合法则原样返回。"""
    out = deepcopy(groups)
    multi = [i for i, g in enumerate(out) if g.layer_count == 2]
    if len(multi) < 2:
        return {"groups": out, "operator": "PairExchange", "changed": []}
    i, j = rng.sample(multi, 2)
    gi, gj = out[i], out[j]
    bi, ui = gi.members[0].cargo_id, gi.members[1].cargo_id
    bj, uj = gj.members[0].cargo_id, gj.members[1].cargo_id
    # 尝试交叉：bi<-uj, bj<-ui
    if _legal_pair(by_id[bi], by_id[uj], constraints, hard_height)[0] \
            and _legal_pair(by_id[bj], by_id[ui], constraints, hard_height)[0]:
        gi2 = _rebuild_pair_group(by_id[bi], by_id[uj], constraints, hard_height, gi.stack_group_id)
        gj2 = _rebuild_pair_group(by_id[bj], by_id[ui], constraints, hard_height, gj.stack_group_id)
        if gi2 and gj2:
            out[i], out[j] = gi2, gj2
            return {"groups": out, "operator": "PairExchange",
                    "changed": [ui, uj], "pairs": [(bi, uj), (bj, ui)]}
    return {"groups": out, "operator": "PairExchange", "changed": []}


def orphan_repair(groups: list[StackGroup], by_id: dict, constraints: dict,
                  hard_height: float, rng: random.Random) -> dict:
    """算子3：落单件与当前落单件尝试重新配对（全部候选逐一验证，首个合法成组）。"""
    out = deepcopy(groups)
    singles = [g for g in out if g.layer_count == 1]
    if len(singles) < 2:
        return {"groups": out, "operator": "OrphanRepair", "changed": []}
    rng.shuffle(singles)
    changed = []
    for a in range(len(singles)):
        ca = by_id[singles[a].members[0].cargo_id]
        # 落单货若规则要求必须成层（need>=2）才尝试修复
        need = constraints.get(ca.cargo_id, {}).get("exact_layers") or \
               constraints.get(ca.cargo_id, {}).get("min_layers") or 1
        if need < 2:
            continue
        for b in range(a + 1, len(singles)):
            cb = by_id[singles[b].members[0].cargo_id]
            for base, upper in ((ca, cb), (cb, ca)):
                ng = _rebuild_pair_group(base, upper, constraints, hard_height,
                                         f"{singles[a].stack_group_id}+{singles[b].stack_group_id}")
                if ng:
                    out.remove(singles[a]); out.remove(singles[b]); out.append(ng)
                    changed.extend([ca.cargo_id, cb.cargo_id])
                    return {"groups": out, "operator": "OrphanRepair", "changed": changed,
                            "pairs": [(base.cargo_id, upper.cargo_id)]}
    return {"groups": out, "operator": "OrphanRepair", "changed": []}


def floor_reserve_repair(groups: list[StackGroup], by_id: dict, constraints: dict) -> dict:
    """算子4：不可堆叠货（max_layers=1 / JS / FRAGILE）抽为独立底位件，上方禁放。
    若它当前是上层（不应出现），拆分并置为单层。"""
    out = deepcopy(groups)
    changed = []
    for g in out:
        for m in list(g.members):
            con = constraints.get(m.cargo_id, {})
            no_stack = (con.get("max_layers") == 1
                        or by_id[m.cargo_id].category == "JS"
                        or "FRAGILE" in str(by_id[m.cargo_id].remarks or "").upper())
            if no_stack and g.layer_count > 1:
                c = by_id[m.cargo_id]
                sg = StackGroup(stack_group_id=f"{g.stack_group_id}-F{m.cargo_id}",
                                rule_ids=list(con.get("rule_ids") or []))
                sg.members.append(_member_from(c, constraints))
                sg.verification = "SINGLE_FLOOR_RESERVED"
                g.members.remove(m)
                g.verification = "PARTIAL_AFTER_FLOOR_RESERVE"
                out.append(sg)
                changed.append(m.cargo_id)
    # 清理空组
    out = [g for g in out if g.members]
    return {"groups": out, "operator": "FloorReserveRepair", "changed": changed}


def color_group_rebuild(groups: list[StackGroup], by_id: dict,
                        color_of: dict[str, str]) -> dict:
    """算子5：颜色硬约束前置——确保每个组内所有成员同色；异色组拆为单件。
    （真正的按色分桶在 P4 allocator 完成；此处保证组级不混色。）"""
    out = deepcopy(groups)
    changed = []
    rebuilt: list[StackGroup] = []
    for g in out:
        colors = {color_of.get(m.cargo_id, "WHITE") for m in g.members}
        if len(colors) <= 1:
            rebuilt.append(g)
            continue
        for m in g.members:
            sg = StackGroup(stack_group_id=f"{g.stack_group_id}-C{m.cargo_id}",
                            rule_ids=list(g.rule_ids))
            nm = deepcopy(m); nm.layer = 0; nm.support_below = []; nm.supports_above = []
            nm.contact_area_mm2 = {}; nm.accumulated_load_kg = 0.0; nm.verification = "SINGLE"
            sg.members.append(nm); sg.verification = "SINGLE"
            rebuilt.append(sg)
            changed.append(m.cargo_id)
    return {"groups": rebuilt, "operator": "ColorGroupRebuild", "changed": changed}


OPERATORS = {
    "StackDestroy": stack_destroy,
    "PairExchange": pair_exchange,
    "OrphanRepair": orphan_repair,
    "FloorReserveRepair": floor_reserve_repair,
    "ColorGroupRebuild": color_group_rebuild,
}
