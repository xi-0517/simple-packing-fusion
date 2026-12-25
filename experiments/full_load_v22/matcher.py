"""P1 配垛匹配引擎：为每件货保留多个合法配垛候选，有界回溯求最大匹配。

对比 V2.1 combos.py 的缺陷（已审计确认）：
- V2.1：`ordered` 固定顺序 + `mate = partners[0]` 首个合法即锁定 + `used` 无回溯；
- V2.2：生成全部合法候选 → 按「候选度升序」优先处理最受限货 → DFS 回溯求最大基数匹配，
  每件货最终只进一个组（不重复分配）。

只读复用 full_load.rules 的约束合并与 full_load.combos 的数据结构，
不修改任何规则语义；仅改变「搜索组合」的方式（搜索控制，非规则）。
"""
from __future__ import annotations

from dataclasses import dataclass, field

from app.services.simple_packing.full_load.combos import StackGroup, StackMember, footprint
from app.services.simple_packing.full_load.rules import ParsedCargo, merge_layer_rules


@dataclass
class Candidate:
    """一件货 c 与伙伴 o 的一个合法双层配对方向。"""
    cargo_id: str
    partner_id: str
    c_is_base: bool          # True: c 在下；False: o 在下
    stack_height_mm: float


def _compatible(c: ParsedCargo, o: ParsedCargo,
                ccon: dict, ocon: dict) -> bool:
    cat, ocat = c.category, o.category
    allowed = set(ccon.get("allowed_with") or [])
    oallowed = set(ocon.get("allowed_with") or [])
    return cat == ocat or ocat in allowed or cat in oallowed


def _base_supports(base: ParsedCargo, upper: ParsedCargo) -> bool:
    """上层底面必须完整落在下层底面内（旋转任一朝向）。底面积严格不放大。"""
    bl, bw = footprint(base)
    for rot in (False, True):
        ul, uw = footprint(upper, rot)
        if ul <= bl + 1e-6 and uw <= bw + 1e-6:
            return True
    # 下层也允许旋转
    bl, bw = footprint(base, True)
    for rot in (False, True):
        ul, uw = footprint(upper, rot)
        if ul <= bl + 1e-6 and uw <= bw + 1e-6:
            return True
    return False


def build_candidates(cargos: list[ParsedCargo], profile: dict | None,
                     color_of: dict[str, str] | None = None) -> dict:
    """为每件需要配对的货生成全部合法候选（多候选，不再首个锁定）。

    color_of 非空时施加颜色硬约束：只允许同色货配成一组（不混色）。
    """
    color_of = color_of or {}
    rules = ((profile or {}).get("defaults") or {}).get("stack_compatibility") or {}
    profile_rules = (profile or {}).get("rules") or []
    hard_height = float(((profile or {}).get("defaults") or {}).get(
        "hard_height_limit_mm") or 2150)
    constraints = {c.cargo_id: merge_layer_rules(c, rules, profile_rules) for c in cargos}
    by_id = {c.cargo_id: c for c in cargos}

    cand: dict[str, list[Candidate]] = {}
    for c in cargos:
        con = constraints[c.cargo_id]
        need = con.get("exact_layers") or con.get("min_layers") or 1
        if need < 2:
            cand[c.cargo_id] = []
            continue
        lst: list[Candidate] = []
        for o in cargos:
            if o.cargo_id == c.cargo_id:
                continue
            # 颜色硬约束：同色才能同组（阻止跨色配对）
            if color_of and color_of.get(c.cargo_id) != color_of.get(o.cargo_id):
                continue
            # 伙伴也必须允许成层（P 双层/JS 禁堆等）：max_layers>=2
            ocon = constraints[o.cargo_id]
            if (ocon.get("max_layers") is not None
                    and int(ocon["max_layers"]) < 2):
                continue
            if not _compatible(c, o, con, ocon):
                continue
            h = c.height_mm + o.height_mm
            if h > hard_height + 1e-6:
                continue
            if _base_supports(c, o):
                lst.append(Candidate(c.cargo_id, o.cargo_id, True, h))
            if _base_supports(o, c):
                lst.append(Candidate(c.cargo_id, o.cargo_id, False, h))
        # 候选按「伙伴的候选度」稍后在 max_matching 里动态用；这里去重
        seen = set(); uniq = []
        for x in lst:
            key = (x.partner_id, x.c_is_base)
            if key not in seen:
                seen.add(key); uniq.append(x)
        cand[c.cargo_id] = uniq
    return {
        "candidates": cand,
        "constraints": constraints,
        "by_id": by_id,
        "hard_height_limit_mm": hard_height,
    }


def max_pair_matching(cargos: list[ParsedCargo], ctx: dict,
                      max_backtrack_nodes: int = 20000) -> dict:
    """有界 DFS 回溯：为所有 need>=2 的货求最大基数配对。

    返回 {"pairs": [(base_id, upper_id, height), ...], "matched": set,
           "nodes": int, "bounded": bool}。
    DFS 变量顺序按候选度升序（most-constrained-first），显著减少回溯。
    """
    cand = ctx["candidates"]; constraints = ctx["constraints"]
    by_id = ctx["by_id"]
    need_ids = [c.cargo_id for c in cargos
                if (constraints[c.cargo_id].get("exact_layers")
                    or constraints[c.cargo_id].get("min_layers") or 1) >= 2]
    # 候选度：双向计数（a 把 b 当候选 或 b 把 a 当候选）
    degree = {cid: 0 for cid in need_ids}
    for cid in need_ids:
        for x in cand[cid]:
            if x.partner_id in degree:
                degree[cid] += 1
    order = sorted(need_ids, key=lambda x: (degree[x], x))
    order_set = set(order)

    best: list[tuple[str, str, float]] = []
    chosen: list[tuple[str, str, float]] = []
    used: set[str] = set()
    nodes = [0]
    bounded = [False]

    def dfs(i: int):
        if nodes[0] >= max_backtrack_nodes:
            bounded[0] = True
            return
        if len(chosen) + (len(order) - i) // 2 <= len(best):
            return  # 上界剪枝
        if i >= len(order):
            if len(chosen) > len(best):
                best.clear(); best.extend(chosen)
            return
        cid = order[i]
        nodes[0] += 1
        # 若本件已被前面的货选作伙伴，不能再作为主体配对或落单（防重复分配）
        if cid in used:
            dfs(i + 1)
            return
        # 选项1：与某个尚未使用的候选配对
        opts = sorted(cand[cid], key=lambda x: (degree.get(x.partner_id, 0), x.partner_id))
        for x in opts:
            pid = x.partner_id
            if pid in used:
                continue
            # 双方都必须在 need 集合内（避免与禁堆/不需配对的货成双层）
            if pid not in order_set:
                continue
            base, upper = (cid, pid) if x.c_is_base else (pid, cid)
            used.add(cid); used.add(pid)
            chosen.append((base, upper, x.stack_height_mm))
            dfs(i + 1)
            chosen.pop()
            used.discard(cid); used.discard(pid)
            if nodes[0] >= max_backtrack_nodes:
                return
        # 选项2：本件落单（留给 Orphan Repair / 单件组）。
        # 必须标记 used，否则后续配对会再次把本件当伙伴，导致重复分配。
        used.add(cid)
        dfs(i + 1)
        used.discard(cid)

    dfs(0)
    return {
        "pairs": best,
        "matched": {cid for p in best for cid in (p[0], p[1])},
        "nodes": nodes[0],
        "bounded": bounded[0],
        "need_count": len(need_ids),
    }


def pairs_to_groups(pairs: list[tuple[str, str, float]], ctx: dict,
                    all_cargos: list[ParsedCargo], singles_policy: str = "single_group") -> dict:
    """把匹配对 + 落单件展开为 StackGroup 列表（每组 ID 唯一，不重复分配）。"""
    constraints = ctx["constraints"]; by_id = ctx["by_id"]
    groups: list[StackGroup] = []
    used: set[str] = set()
    gid = 0

    def new_gid() -> str:
        nonlocal gid
        gid += 1
        return f"V22-{gid:03d}"

    for base, upper, height in pairs:
        bc, uc = by_id[base], by_id[upper]
        g = StackGroup(stack_group_id=new_gid(),
                       rule_ids=sorted(set(constraints[base].get("rule_ids") or [])
                                       | set(constraints[upper].get("rule_ids") or [])))
        mb = StackMember(cargo_id=base, source_ref=bc.source_ref, category=bc.category,
                         layer=0, length_mm=bc.length_mm, width_mm=bc.width_mm,
                         height_mm=bc.height_mm, weight_kg=bc.weight_kg,
                         rule_ids=constraints[base].get("rule_ids") or [],
                         supports_above=[upper])
        mu = StackMember(cargo_id=upper, source_ref=uc.source_ref, category=uc.category,
                         layer=1, length_mm=uc.length_mm, width_mm=uc.width_mm,
                         height_mm=uc.height_mm, weight_kg=uc.weight_kg,
                         rule_ids=constraints[upper].get("rule_ids") or [],
                         support_below=[base],
                         accumulated_load_kg=uc.weight_kg or 0.0)
        mb.contact_area_mm2[upper] = round(min(bc.length_mm, uc.length_mm)
                                            * min(bc.width_mm, uc.width_mm), 2)
        g.members.extend([mb, mu])
        g.verification = "RULE_STRUCTURE_PASS"
        groups.append(g)
        used.add(base); used.add(upper)

    for c in all_cargos:
        if c.cargo_id in used:
            continue
        g = StackGroup(stack_group_id=new_gid(),
                       rule_ids=constraints[c.cargo_id].get("rule_ids") or [])
        g.members.append(StackMember(
            cargo_id=c.cargo_id, source_ref=c.source_ref, category=c.category,
            layer=0, length_mm=c.length_mm, width_mm=c.width_mm, height_mm=c.height_mm,
            weight_kg=c.weight_kg, rule_ids=constraints[c.cargo_id].get("rule_ids") or [],
            verification="SINGLE"))
        g.verification = "SINGLE"
        groups.append(g)
        used.add(c.cargo_id)

    assert used == {c.cargo_id for c in all_cargos}, "配垛必须覆盖全部货物且不重复"
    return {"groups": groups, "constraints": constraints,
            "hard_height_limit_mm": ctx["hard_height_limit_mm"]}
