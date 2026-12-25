"""满载寻优主编排：规则选择 → 货物解析 → 规则驱动配垛 → 多柜分配 →
现有 Solver 落位 → 独立验证 → 承托/失败追踪。

Shadow 性质：不写 LoadingPlan、不覆盖正式结果、不自动开放业务。
"""

from __future__ import annotations

import sys
import time
import uuid
from collections import Counter, defaultdict
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable

from . import MODULE_ID, RULE_VERSION
from .allocator import (
    DEFAULT_PORTFOLIO_SEEDS,
    Allocation,
    _default_name,
    default_strategy_specs,
    optimise,
    portfolio_candidates,
)
from .combos import StackGroup, build_groups
from .profiles import customer_mismatch, list_profiles, load_profile
from .rules import ParsedCargo, is_p_sales

# 生产 Solver / 验证器：只读复用，不修改。
_BACKEND = Path(__file__).resolve().parents[3]
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))


#: 仅这些客户规则可在「例外预览」中被显式停用。柜体几何、门洞、碰撞、
#: 顶载与任何绝对硬约束永远不在白名单内。
EXCEPTION_WHITELIST = (
    "STACK_LAYER", "CATEGORY_COMPATIBILITY", "COLOR_GROUPING", "P_LAYER",
)
_LAYER_ACTIONS = {"set_min_layers", "set_max_layers", "set_exact_layers",
                  "force_stack", "prohibit_stack"}
_COMPAT_ACTIONS = {"set_allowed_with"}
_EXCEPTION_ERROR_CODES = {
    "STACK_LAYER": {
        "CUSTOMER_LAYER_LIMIT_EXCEEDED", "CUSTOMER_EXACT_LAYERS_VIOLATED",
        "CUSTOMER_MIN_LAYERS_VIOLATED",
    },
    "P_LAYER": {"P_SALES_LAYER_REQUIREMENT_VIOLATED"},
    "CATEGORY_COMPATIBILITY": {"STACK_INCOMPATIBLE", "SAME_SIZE_ONLY_VIOLATED"},
    "COLOR_GROUPING": set(),
}


def _as_int(value: Any) -> int | None:
    """箱单上的层数可能写成 2 / "2" / 2.0；读不成整数就是没声明，不猜。"""
    if value in (None, ""):
        return None
    try:
        return int(round(float(value)))
    except (TypeError, ValueError):
        return None


def _container_capacities(codes: list[str], slots: list[dict] | None) -> list[float]:
    """逐柜内部体积（m3），只用于分配阶段的容量可行性判断。"""
    from app.services.loading.container_specs import apply_overrides, get_profile

    out: list[float] = []
    for idx, code in enumerate(codes):
        try:
            base = get_profile(str(code))
            slot = slots[idx] if slots and idx < len(slots) else None
            overrides = slot.get("overrides") if isinstance(slot, dict) else None
            spec = apply_overrides(base, overrides) if isinstance(overrides, dict) else base
            out.append(float(spec.internal_length_mm) * float(spec.internal_width_mm)
                       * float(spec.internal_height_mm) / 1e9)
        except (KeyError, ValueError, TypeError):
            out.append(float("inf"))
    return out


def _container_payloads(codes: list[str], slots: list[dict] | None) -> list[float]:
    """逐柜最大载重（kg），来自柜型档案；读不到就不设上限。

    体积装得下不等于装得动：4 柜方案里 40GP 只装 59 件就可能到 26.9 t，
    超过 40GP 的 26.7 t 上限。分配阶段不看载重，Solver 落完位再报
    ``PAYLOAD_EXCEEDED`` 已经无法回退，所以这里把上限一并交给分配器。
    """
    from app.services.loading.container_specs import apply_overrides, get_profile

    out: list[float] = []
    for idx, code in enumerate(codes):
        try:
            base = get_profile(str(code))
            slot = slots[idx] if slots and idx < len(slots) else None
            overrides = slot.get("overrides") if isinstance(slot, dict) else None
            spec = apply_overrides(base, overrides) if isinstance(overrides, dict) else base
            out.append(float(spec.max_payload_kg))
        except (KeyError, ValueError, TypeError, AttributeError):
            out.append(float("inf"))
    return out


def _cohesion(alloc: Allocation) -> dict:
    """同箱/同名叠放偏好得分（搜索控制，不是客户规则）。"""
    name_bins: dict[str, set[int]] = defaultdict(set)
    name_in_bin: dict[tuple[int, str], int] = Counter()
    stack_pairs = 0
    for idx, bucket in enumerate(alloc.bins):
        for g in bucket:
            names = Counter((m.name or m.cargo_id).strip() for m in g.members)
            for name, count in names.items():
                name_bins[name].add(idx)
                name_in_bin[(idx, name)] += count
                if count >= 2:
                    stack_pairs += count * (count - 1) // 2
    same_bin_pairs = sum(c * (c - 1) // 2 for c in name_in_bin.values())
    split_names = sorted(n for n, bins in name_bins.items() if len(bins) > 1)
    return {
        "same_bin_name_pairs": same_bin_pairs,
        "same_name_stack_pairs": stack_pairs,
        "split_name_count": len(split_names),
        "split_names": split_names[:20],
    }


def _relaxed_profile(profile: dict | None, allowed: set[str]) -> tuple[dict | None, dict]:
    """生成仅供例外预览的档案副本；原档案、权威柜型与历史 Plan 均不改动。"""
    meta: dict[str, Any] = {
        "enabled": bool(allowed), "allowed": sorted(allowed),
        "relaxed_rule_ids": [], "relaxed_default_paths": [],
        "absolute_constraints_untouched": [
            "geometry", "door", "hard_height", "payload", "top_load", "collision",
        ],
    }
    if not allowed or not profile:
        return profile, meta
    relaxed = deepcopy(profile)
    for rule in relaxed.get("rules") or []:
        actions = {a.get("action") for a in (rule.get("actions") or [])}
        conditions = str(rule.get("conditions") or "")
        disable = False
        if "STACK_LAYER" in allowed and actions & _LAYER_ACTIONS:
            disable = True
        elif "CATEGORY_COMPATIBILITY" in allowed and actions & _COMPAT_ACTIONS:
            disable = True
        elif "P_LAYER" in allowed and (
                "p_sales" in conditions.lower() or "双层" in conditions):
            disable = True
        if disable and rule.get("enabled", True) is not False:
            rule["enabled"] = False
            meta["relaxed_rule_ids"].append(rule.get("rule_id"))
    defaults = relaxed.get("defaults") or {}
    compat = defaults.get("stack_compatibility") or {}
    if "STACK_LAYER" in allowed and compat:
        for cfg in compat.values():
            if not isinstance(cfg, dict):
                continue
            if cfg.get("exact_layers") is not None:
                cfg.pop("exact_layers")
                meta["relaxed_default_paths"].append("defaults.stack_compatibility.*.exact_layers")
            if cfg.get("min_layers") and cfg["min_layers"] > 1:
                cfg["min_layers"] = 1
                meta["relaxed_default_paths"].append("defaults.stack_compatibility.*.min_layers")
            if cfg.get("max_layers") == 1:
                cfg["max_layers"] = 4
                meta["relaxed_default_paths"].append("defaults.stack_compatibility.*.max_layers")
        defaults["enforce_exact_layers"] = False
        meta["relaxed_default_paths"].append("defaults.enforce_exact_layers")
    if "CATEGORY_COMPATIBILITY" in allowed and compat:
        categories = sorted(compat)
        for cfg in compat.values():
            if isinstance(cfg, dict) and cfg.get("allowed_with") is not None:
                cfg["allowed_with"] = categories
                meta["relaxed_default_paths"].append(
                    "defaults.stack_compatibility.*.allowed_with")
    if "COLOR_GROUPING" in allowed:
        objectives = relaxed.get("objectives") or []
        relaxed["objectives"] = [o for o in objectives
                                 if "color" not in str(o).lower()]
        meta["relaxed_default_paths"].append("objectives(color)")
    return relaxed, meta


def _cargo_objects(packages: list[dict], profile: dict | None,
                   group_prefixes: list[str]) -> tuple[list[ParsedCargo], list[dict]]:
    """解析货物并补齐 P（双层）标记（源 remarks → flag，修复试算发现的丢失）。"""
    from app.services.loading.customer_rules import is_p_sales as prod_is_p_sales

    out: list[ParsedCargo] = []
    warnings: list[dict] = []
    for i, raw in enumerate(packages, 1):
        cargo_id = str(raw.get("cargo_id") or raw.get("package_id") or f"PKG-{i}")
        dims = (raw.get("length_mm") or raw.get("length"),
                raw.get("width_mm") or raw.get("width"),
                raw.get("height_mm") or raw.get("height"))
        if not all(d and float(d) > 0 for d in dims):
            continue
        remarks = raw.get("remarks") or raw.get("packing_note")
        from .rules import category_of
        c = ParsedCargo(
            cargo_id=cargo_id,
            source_ref={
                "file": raw.get("source_file"), "sheet": raw.get("source_sheet"),
                "row": raw.get("source_row") or raw.get("source_rows", [None])[0]
                if isinstance(raw.get("source_rows"), list) else raw.get("source_row"),
                "raw_remarks": remarks,
            },
            category=category_of(cargo_id, group_prefixes),
            length_mm=float(dims[0]), width_mm=float(dims[1]),
            height_mm=float(dims[2]),
            weight_kg=(raw.get("gross_weight_kg") or raw.get("planning_mass_kg")
                       or raw.get("weight_kg")),
            declared_top_load_kg=raw.get("declared_top_load_kg"),
            remarks=remarks,
            name=(raw.get("cargo_name") or raw.get("description") or cargo_id),
            color_group=raw.get("color_group"),
            can_rotate=bool(raw.get("can_rotate_90", True)),
            stackable=raw.get("stackable"),
            fragile=bool(raw.get("fragile")),
            max_stack_layers=_as_int(raw.get("max_stack_layers")),
            min_stack_layers=_as_int(raw.get("min_stack_layers")),
            exact_stack_layers=_as_int(raw.get("exact_stack_layers")),
            package_count_basis=str(raw.get("package_count_basis") or "declared"),
        )
        if prod_is_p_sales(remarks) and not raw.get("p_sales_exact_two_layers"):
            warnings.append({
                "code": "P_SALES_FLAG_RESTORED", "cargo_id": cargo_id,
                "message": "从源 remarks 恢复 P（双层）精确双层标记",
            })
        out.append(c)
    return out, warnings


def _to_solver_packages(cargos: list[ParsedCargo], profile: dict | None,
                        combos: dict) -> list[Any]:
    """把规则组展开成 CargoPackage 交给生产 Solver。

    规则组用于配垛决策与追踪；Solver 仍按单件落位，规则由 profile 在 Solver 内执行。
    """
    from dataclasses import replace
    from app.services.loading.manifest import CargoPackage
    from app.services.loading.customer_rules import is_p_sales

    out: list[CargoPackage] = []
    for c in cargos:
        con = combos["constraints"].get(c.cargo_id) or {}
        p = CargoPackage(
            cargo_id=c.cargo_id,
            description=(c.name or c.cargo_id),
            package_type="Box",
            quantity=1, package_count=1,
            length_mm=c.length_mm, width_mm=c.width_mm, height_mm=c.height_mm,
            gross_weight_kg=c.weight_kg, net_weight_kg=None,
            planning_mass_kg=c.weight_kg,
            planning_mass_basis="customer_rule_gross" if profile else "net_only",
            can_rotate_90=c.can_rotate,
            # Gate 1R / P0 safety: a cargo explicitly marked 不可堆码
            # (``可堆码=否`` / ``stackable=no``) must NOT be stacked.  This used
            # to be hard-coded ``True``, so every such declaration was silently
            # discarded and the solver laid the box on top of another one —
            # a physical-safety violation the source sheet had already ruled out.
            #
            # UNKNOWN (the column is absent, ``c.stackable is None``) deliberately
            # keeps the previous behaviour: geometry may stack, but the solver
            # still requires an explicit max_stack_layers / top-load allowance
            # from the customer rule set before it actually does.  Changing that
            # default would alter the production solver's results, which Gate 1R
            # must not do.
            stackable=True if c.stackable is None else bool(c.stackable),
            stackable_known=c.stackable is not None,
            max_top_load_kg=c.declared_top_load_kg,
            # 箱单自己声明的易碎与堆层，过去在 SimplePackage 这一层被丢掉，
            # 于是求解器只看得见客户规则里另写的层数。 客户规则是客户的政策，
            # 优先；箱单是本票的事实，规则没写时用它——两者都有则规则胜出，
            # 不合并、不取严，避免让"按哪个"变成隐性推断。
            fragile=bool(c.fragile),
            remarks=c.remarks,
            p_sales_exact_two_layers=is_p_sales(c.remarks),
            max_stack_layers=con.get("max_layers") or c.max_stack_layers,
            min_stack_layers=con.get("min_layers") or c.min_stack_layers,
            exact_stack_layers=con.get("exact_layers") or c.exact_stack_layers,
            case_id=c.cargo_id,
            color_group=c.color_group,
            package_count_basis=c.package_count_basis,
            source_refs=[c.source_ref],
        )
        out.append(p)
    return out


def _alloc_key(alloc: Allocation) -> tuple:
    """Search-only cache key: group order inside each bin matters to Solver."""
    return tuple(tuple(g.stack_group_id for g in bucket) for bucket in alloc.bins)


def _fill_repair(alloc: Allocation, solved: dict,
                 evaluate: Callable[[Allocation], dict],
                 n_bins: int, *, rounds: int = 3) -> tuple[Allocation, dict, int]:
    """装满优先的收尾修复：把"含未装件的组"整组挪到别的柜再试。

    分柜搜索是在组粒度上做的，ALNS 一轮只挪 1–2 个随机组，容易停在
    "某个柜塞不下、另一个柜还空着地板"的局部解上。这里把**每一组**都试一遍
    （只试确实含未装件的组，规模很小），只接受件数/评分更高的解。

    评分口径不变（件数优先、硬错误否决），因此不会用违规换件数。
    """
    best, best_solved = alloc, solved
    best_score = float(solved.get("score") or 0.0)
    moves = 0
    for _ in range(max(1, rounds)):
        unplaced = {u for b in best_solved.get("per_bin") or []
                    for u in (b.get("unplaced") or [])}
        if not unplaced:
            break
        targets = [(i, g) for i, bucket in enumerate(best.bins) for g in bucket
                   if any(m.cargo_id in unplaced for m in g.members)]
        improved = False
        for src, group in targets:
            if group not in best.bins[src]:
                continue
            for dst in range(n_bins):
                if dst == src:
                    continue
                cand_bins = [list(b) for b in best.bins]
                cand_bins[src].remove(group)
                cand_bins[dst].append(group)
                cand = Allocation(
                    bins=cand_bins, method="fill_repair",
                    signature=tuple(tuple(g.stack_group_id for g in b) for b in cand_bins))
                result = evaluate(cand)
                moves += 1
                if float(result.get("score") or 0.0) > best_score:
                    best_score = float(result["score"])
                    best, best_solved = cand, result
                    improved = True
                    break
            if improved:
                break
        if not improved:
            break
    return best, best_solved, moves


def _solve_allocation(alloc: Allocation, all_packages: list[Any],
                      profile: dict | None, container_codes: list[str],
                      rows: list[dict] | None,
                      slots: list[dict] | None = None,
                      search_restarts: int | None = None,
                      with_coords: bool = False,
                      *,
                      strict_profile: dict | None = None,
                      exception_allowed: set[str] | None = None,
                      prefer_same_name: bool = False,
                      odd_group_mode: str = "pair_only",
                      search_seeds: list[int | None] | None = None) -> dict:
    """按分配顺序把货喂给生产 Solver，返回统计（用于 ALNS 评分）。

    验证永远按**原客户规则**复核；例外预览只影响搜索时的规则副本与评分，
    绝不把违规伪装成合规。坐标只来自 Solver 实际落位，不重算。

    ``search_seeds``：逐柜搜索种子（SEARCH-ONLY）。``None`` 保持历史行为
    （每个柜都用档案默认种子）；给了就按柜位下标取，长度不足则回落到 None。
    它只影响 Solver 内部 seeded restart 的抽样序列，不改任何客户规则。
    """
    from app.services.loading.v32.adapter import solve_candidate, constraints_from_profile

    by_id = {p.cargo_id: p for p in all_packages}
    code_by_slot = container_codes[:len(alloc.bins)]
    occupy = 0.0; placed = 0; total = 0; violations = 0
    mass = 0.0
    allowed = exception_allowed or set()
    whitelisted_codes: set[str] = set()
    for code in allowed:
        whitelisted_codes |= _EXCEPTION_ERROR_CODES.get(code, set())
    exception_codes: set[str] = set()
    blocking_codes: set[str] = set()
    hard_codes: set[str] = set()
    customer_codes: set[str] = set()
    evidence_codes: set[str] = set()
    delivery_ok = True
    per_bin: list[dict] = []
    for idx, bucket in enumerate(alloc.bins):
        ids = [m.cargo_id for g in bucket for m in g.members]
        pkgs = [by_id[i] for i in ids if i in by_id]
        if not pkgs:
            per_bin.append({"slot": idx, "placed": 0, "count": 0, "coords": [],
                            "unplaced": [], "unplaced_detail": []})
            continue
        slot_obj = slots[idx] if slots and idx < len(slots) else None
        seed_for_slot = (search_seeds[idx]
                         if search_seeds and idx < len(search_seeds) else None)
        # triple_first：按配垛层序（底层先、上层后）喂给求解器，让三件垛的
        # 承托意图真正进入构造式落位。这是搜索顺序控制，不改客户规则；
        # pair_only 保持历史顺序，历史结果逐字节不变。
        order_key = None
        if odd_group_mode == "triple_first":
            layer_of: dict[str, int] = {}
            for g in bucket:
                for m in g.members:
                    layer_of[m.cargo_id] = min(layer_of.get(m.cargo_id, m.layer),
                                               m.layer)
            order_key = (lambda p, lo=layer_of: (lo.get(p.cargo_id, 0),
                                                  p.cargo_id))
        cand, _ = solve_candidate(
            name=f"slot-{idx}", method="full_load_alloc",
            packages=pkgs, profile=profile or {},
            container_codes=[code_by_slot[idx] if idx < len(code_by_slot) else "20GP"],
            rows=rows,
            slots=[slot_obj] if isinstance(slot_obj, dict) else None,
            search_restarts=search_restarts,
            search_seeds=([seed_for_slot] if seed_for_slot is not None else None),
            order_key=order_key,
        )
        verification = cand.verify(
            constraints_from_profile(strict_profile if strict_profile is not None else profile),
            stack_trial=True)
        hard = set(verification.hard_error_codes)
        customer = set(verification.customer_error_codes)
        exceptions = customer & whitelisted_codes if whitelisted_codes else set()
        blocking = hard | (customer - exceptions)
        exception_codes |= exceptions
        blocking_codes |= blocking
        hard_codes |= hard
        customer_codes |= customer
        evidence_codes |= set(verification.evidence_codes or [])
        delivery_ok = delivery_ok and bool(verification.delivery_eligible)
        occupy += cand.placed_volume_m3
        placed += cand.placed_count
        total += cand.total_count
        violations += len(hard) + len(customer)
        coords: list[dict] = []
        for container in cand.containers:
            for p in container.get("placements") or []:
                mass += float(p.planning_mass_kg if p.planning_mass_kg is not None
                              else (p.gross_weight_kg or 0))
                if with_coords:
                    # warnings 必须原样带到坐标里：Solver 对「上重下轻但底座更大」
                    # 的层是放行的（OVERSIZE_BASE_OVERRIDE），客户档案要求这类层
                    # 逐层标注「顶面承压无书面证据」。之前只落位不导出，等于把
                    # 无书面证据的覆压层当成普通装载件出运。
                    coords.append({
                        "cargo_id": p.cargo_id,
                        "x": p.x, "y": p.y, "z": p.z,
                        "length_mm": p.length_mm, "width_mm": p.width_mm,
                        "height_mm": p.height_mm,
                        "rotated": bool(p.rotated), "tier": p.tier,
                        "support_below": list(p.support_below or []),
                        "mass_kg": p.planning_mass_kg
                        if p.planning_mass_kg is not None else p.gross_weight_kg,
                        "warnings": list(getattr(p, "warnings", None) or []),
                        "review_flag": next(
                            (w for w in (getattr(p, "warnings", None) or [])
                             if "OVERSIZE_BASE_OVERRIDE" in w), None),
                    })
        # Solver 的 unplaced 列表在少数情形下会与最终 placements 不一致
        # （同一 cargo_id 既进 placements 又留在 unplaced）。报告层以实际
        # 落位坐标为准校正：已落位的件不得再报未装，避免误导用户。
        placed_ids = {c["cargo_id"] for c in coords}
        reported_unplaced = [uid for uid in cand.unplaced_ids if uid not in placed_ids]
        # Gate 10：Solver 原始 unplaced 里带 code/reason，此前拼接时只留 id，
        # 导致"规则不允许"和"空间不足"在界面上长一个样。这里按同一份校正
        # 口径保留明细；``unplaced`` 仍是 id 列表，历史调用方不受影响。
        detail: list[dict] = []
        for container in cand.containers:
            for u in container.get("unplaced") or []:
                cid = u.get("cargo_id")
                if not cid or cid in placed_ids:
                    continue
                if any(d["cargo_id"] == cid for d in detail):
                    continue
                detail.append({
                    "cargo_id": cid,
                    "code": u.get("code"),
                    "reason": u.get("reason"),
                })
        per_bin.append({
            "slot": idx, "placed": cand.placed_count, "count": cand.total_count,
            "volume_m3": round(cand.placed_volume_m3, 4),
            "unplaced": reported_unplaced,
            "unplaced_detail": detail,
            "hard_errors": sorted(hard),
            "customer_errors": sorted(customer),
            "exception_codes": sorted(exceptions),
            "blocking_errors": sorted(blocking),
            "coords": coords if with_coords else [],
        })
    cohesion = _cohesion(alloc) if prefer_same_name else {
        "same_bin_name_pairs": 0, "same_name_stack_pairs": 0,
        "split_name_count": 0, "split_names": [],
    }
    # 分层评分（仅搜索控制）：先件数，再绝对硬约束，再空间利用，最后偏好。
    score = (
        placed * 1e9
        - len(blocking_codes) * 1e12
        + round(occupy, 6) * 1e3
        + cohesion["same_bin_name_pairs"] * 10
        + cohesion["same_name_stack_pairs"] * 5
        - cohesion["split_name_count"] * 20
        - len(exception_codes) * 10
    )
    return {
        "placed": placed, "total": total, "occupy_m3": round(occupy, 4),
        "total_mass_kg": round(mass, 2),
        "violations": violations,
        "blocking_violations": len(blocking_codes),
        "blocking_error_codes": sorted(blocking_codes),
        "hard_error_codes": sorted(hard_codes),
        "customer_error_codes": sorted(customer_codes),
        "evidence_codes": sorted(evidence_codes),
        "delivery_eligible": bool(delivery_ok and not hard_codes and not customer_codes),
        "rule_exception_count": len(exception_codes),
        "exception_codes": sorted(exception_codes),
        "cohesion": cohesion,
        "per_bin": per_bin,
        "score": round(score, 4),
    }


def _usable_volumes(codes: list[str], slots: list[dict] | None) -> list[float]:
    """逐柜**可装体积**（m³）：内长 × 内宽 × min(内高, 门高)。

    必须与 ``space.per_bin[].metrics.volume_utilization`` 同分母，否则同一份结果
    在 Shadow 表里显示 52.37%、在空间卡里显示 54.69%，用户会以为两处算错了。
    门高比内高小时（20GP 2250 < 2350），门以上那一条是进不去的，不该算进分母。
    """
    from app.services.loading.container_specs import apply_overrides, get_profile

    out: list[float] = []
    for idx, code in enumerate(codes):
        try:
            base = get_profile(str(code))
            slot = slots[idx] if slots and idx < len(slots) else None
            overrides = slot.get("overrides") if isinstance(slot, dict) else None
            spec = apply_overrides(base, overrides) if isinstance(overrides, dict) else base
            internal_h = float(spec.internal_height_mm)
            door_h = float(getattr(spec, "door_height_mm", None) or internal_h)
            usable_h = min(internal_h, door_h)
            out.append(float(spec.internal_length_mm) * float(spec.internal_width_mm)
                       * usable_h / 1e9)
        except (KeyError, ValueError, TypeError):
            out.append(float("inf"))
    return out


def _layout_key(solved: dict) -> tuple:
    """落位指纹：逐柜按 cargo_id 排序的 (id, x, y, z, rotated)。

    只用来判断"两条策略是不是真的排出了不同布局"，不参与评分、不参与验证。
    用坐标而不只是件数，否则"同一批货换个摆法"会被当成同一结果合并掉。
    """
    out = []
    for b in solved.get("per_bin") or []:
        rows = sorted(
            ((str(c.get("cargo_id")), float(c.get("x") or 0),
              float(c.get("y") or 0), float(c.get("z") or 0),
              bool(c.get("rotated")))
             for c in (b.get("coords") or [])),
            key=lambda r: r[0])
        out.append(tuple(rows))
    return tuple(out)


def _candidate_summary(record: dict, codes: list[str],
                       capacities: list[float]) -> dict:
    """把一条策略结果压成对外可比对的摘要（字段与任务书 §10.3 对齐）。"""
    per_bin = []
    for b in record.get("per_bin") or []:
        idx = int(b.get("slot") or 0)
        cap = capacities[idx] if idx < len(capacities) else float("inf")
        vol = float(b.get("volume_m3") or 0.0)
        per_bin.append({
            "slot": idx,
            "container_code": codes[idx] if idx < len(codes) else None,
            "placed": int(b.get("placed") or 0),
            "count": int(b.get("count") or 0),
            "volume_m3": round(vol, 4),
            "volume_utilization": round(vol / cap, 4) if cap and cap > 0 else None,
            "unplaced": list(b.get("unplaced") or []),
            "unplaced_detail": [dict(u) for u in (b.get("unplaced_detail") or [])],
            "hard_errors": list(b.get("hard_errors") or []),
            "customer_errors": list(b.get("customer_errors") or []),
            "exception_codes": list(b.get("exception_codes") or []),
        })
    utils = [b["volume_utilization"] for b in per_bin
             if b.get("volume_utilization") is not None]
    unplaced_detail: list[dict] = []
    for b in per_bin:
        for u in b["unplaced_detail"]:
            if all(d["cargo_id"] != u["cargo_id"] for d in unplaced_detail):
                unplaced_detail.append(u)
    return {
        "strategy_id": record.get("strategy_id"),
        "strategy_label": record.get("strategy_label"),
        "order": record.get("order"),
        "slot_mode": record.get("slot_mode"),
        "seed": record.get("seed"),
        "slot_seeds": record.get("slot_seeds"),
        "allocation_source": record.get("allocation_source", "group_level"),
        "fill_mode": record.get("fill_mode", "balance"),
        "reused_production_result": bool(record.get("reused_production_result")),
        "group_integrity": record.get("group_integrity") or {"split_count": 0},
        "placed": int(record.get("placed") or 0),
        "total": int(record.get("total") or 0),
        "volume_m3": round(float(record.get("occupy_m3") or 0.0), 4),
        "per_bin": per_bin,
        "lowest_utilization": round(min(utils), 4) if utils else None,
        "unplaced": sorted({u["cargo_id"] for u in unplaced_detail}) or [
            uid for b in per_bin for uid in b["unplaced"]],
        "unplaced_detail": unplaced_detail,
        "hard_error_codes": list(record.get("hard_error_codes") or []),
        "customer_error_codes": list(record.get("customer_error_codes") or []),
        "blocking_violations": int(record.get("blocking_violations") or 0),
        "evidence_codes": list(record.get("evidence_codes") or []),
        "delivery_eligible": bool(record.get("delivery_eligible")),
        "elapsed_seconds": record.get("elapsed_seconds"),
        "evaluated_allocations": int(record.get("evaluated_allocations") or 0),
        "truncated_by_budget": bool(record.get("truncated_by_budget")),
        "score": record.get("score"),
    }


def _group_split(solved: dict, groups: list[StackGroup]) -> dict:
    """检查有没有"一个配垛组被拆到两个柜"。整组不可拆是配垛的前提。"""
    bin_of: dict[str, int] = {}
    for b in solved.get("per_bin") or []:
        for c in b.get("coords") or []:
            bin_of[str(c.get("cargo_id"))] = int(b.get("slot") or 0)
    split = []
    for g in groups:
        slots = {bin_of.get(m.cargo_id) for m in g.members if m.cargo_id in bin_of}
        if len(slots) > 1:
            split.append({"stack_group_id": g.stack_group_id,
                          "cargo_ids": [m.cargo_id for m in g.members],
                          "slots": sorted(int(s) for s in slots)})
    return {"split_count": len(split), "split_groups": split}


def _account_package_candidate(cand: Any, capacities: list[float]) -> dict:
    """把一次"整票直接交给生产 Solver"的结果记成与组级候选同形状的摘要。

    只用于件级分配族（package-level），不参与生产结果，也不改 ``_solve_allocation``
    的任何既有口径。
    """
    per_bin: list[dict] = []
    hard_codes: set[str] = set()
    customer_codes: set[str] = set()
    evidence: set[str] = set()
    placed = 0
    occupy = 0.0
    mass = 0.0
    for idx, container in enumerate(cand.containers):
        placements = container.get("placements") or []
        vol = sum(float(p.length_mm) * float(p.width_mm) * float(p.height_mm)
                  for p in placements) / 1e9
        for p in placements:
            mass += float(p.planning_mass_kg if p.planning_mass_kg is not None
                          else (p.gross_weight_kg or 0))
        detail = [{"cargo_id": u.get("cargo_id"), "code": u.get("code"),
                   "reason": u.get("reason")}
                  for u in (container.get("unplaced") or []) if u.get("cargo_id")]
        placed += len(placements)
        occupy += vol
        per_bin.append({
            "slot": idx,
            "placed": len(placements),
            "count": len(placements) + len(detail),
            "volume_m3": round(vol, 4),
            "unplaced": [d["cargo_id"] for d in detail],
            "unplaced_detail": detail,
            "coords": [{"cargo_id": p.cargo_id, "x": p.x, "y": p.y, "z": p.z,
                        "rotated": bool(p.rotated)} for p in placements],
        })
    v = cand.verification
    if v is not None:
        hard_codes |= set(v.hard_error_codes or [])
        customer_codes |= set(v.customer_error_codes or [])
        evidence |= set(v.evidence_codes or [])
    blocking = hard_codes | customer_codes
    score = (placed * 1e9 - len(blocking) * 1e12 + round(occupy, 6) * 1e3)
    return {
        "placed": placed, "total": cand.total_count,
        "occupy_m3": round(occupy, 4), "total_mass_kg": round(mass, 2),
        "violations": len(hard_codes) + len(customer_codes),
        "blocking_violations": len(blocking),
        "blocking_error_codes": sorted(blocking),
        "hard_error_codes": sorted(hard_codes),
        "customer_error_codes": sorted(customer_codes),
        "evidence_codes": sorted(evidence),
        "delivery_eligible": bool(v.delivery_eligible) if v is not None else False,
        "rule_exception_count": 0,
        "exception_codes": [],
        "cohesion": {},
        "per_bin": per_bin,
        "score": round(score, 4),
        "evaluated_allocations": len(cand.containers),
        "truncated_by_budget": False,
        "elapsed_seconds": cand.elapsed_seconds,
    }


def _package_level_candidates(*, solver_pkgs: list[Any], solver_profile: dict | None,
                              codes: list[str], rows: list[dict] | None,
                              slots: list[dict] | None, search_restarts: int,
                              strict_profile: dict | None,
                              allowed_exceptions: set[str],
                              groups: list[StackGroup],
                              capacities: list[float],
                              seeds: tuple[int, ...],
                              seconds: float, deadline: float) -> list[dict]:
    """件级分配族：把整票货直接交给生产 Solver 由它自己分柜。

    这是历史 80/80 真正出来的那条路（``v32/portfolio.solve_candidate`` 的全票口径）。
    它与组级分配族是**两种不同的分柜方式**，所以单独成族、单独标注，
    并且必须报告"有没有把配垛组拆开"——拆组是配垛前提的破坏，不能只看件数。
    """
    import time as _time

    from app.services.loading.v32.adapter import (  # noqa: F401
        solve_candidate,
    )
    from app.services.loading.v32.portfolio import _randomized_key

    out: list[dict] = []
    for order_name in ("original", "randomized"):
        for seed in seeds:
            if _time.perf_counter() >= deadline:
                return out
            t1 = _time.perf_counter()
            cand, _ = solve_candidate(
                name=f"P::{order_name}/{seed}", method="full_load_shadow_package_alloc",
                packages=solver_pkgs, profile=solver_profile or {},
                container_codes=codes, rows=rows, slots=slots,
                search_seeds=[int(seed)] * len(codes),
                search_restarts=search_restarts,
                order_key=(_randomized_key(int(seed)) if order_name == "randomized" else None),
                config={"order_strategy": order_name, "seed": int(seed)},
            )
            if cand.verification is None:
                from app.services.loading.v32.adapter import constraints_from_profile
                cand.verify(constraints=constraints_from_profile(
                    strict_profile if strict_profile is not None else solver_profile),
                    stack_trial=True)
            record = _account_package_candidate(cand, capacities)
            record.update({
                "strategy_id": f"P{len(out) + 1}_package_{order_name}_{seed}",
                "strategy_label": ("整票交 Solver 自分配（历史 80/80 的路径），"
                                   "排序 " + order_name),
                "order": order_name,
                "slot_mode": "targeted",
                "seed": int(seed),
                "slot_seeds": [int(seed)] * len(codes),
                "allocation_source": "package_level",
                "reused_production_result": False,
                "elapsed_seconds": round(_time.perf_counter() - t1, 3),
                "allocation": [],
            })
            record["group_integrity"] = _group_split(record, groups)
            out.append(record)
    return out


def _shadow_portfolio(*, groups: list[StackGroup], n_bins: int, codes: list[str],
                      solver_pkgs: list[Any], solver_profile: dict | None,
                      strict_profile: dict | None, rows: list[dict] | None,
                      slots: list[dict] | None, search_restarts: int,
                      capacities: list[float], payloads: list[float],
                      prefer_same_name: bool, odd_group_mode: str,
                      allowed_exceptions: set[str],
                      baseline: dict, baseline_alloc: Allocation,
                      production_elapsed: float, options: dict) -> dict:
    """Gate 10 Shadow：并列跑一组策略组合，不覆盖生产结果。

    生产结果（``baseline``）与它用的柜位分配（``baseline_alloc``）在调用前
    已经算完并写入 ``result``；本函数只返回一份可对比的候选清单。
    第 0 条直接复用生产结果（不重复求解），其余各条每次只动一个搜索轴，
    这样"多装一件"能归因到具体是种子变了还是分配变了。
    """
    opts = options or {}
    shadow_opts = opts.get("shadow") if isinstance(opts.get("shadow"), dict) else {}
    requested_seconds = float(shadow_opts.get("time_budget_seconds",
                                              opts.get("shadow_budget_seconds", 30.0)))
    # 自适应预算：生产段在慢单上要 40s 以上，前端 axios 默认 60s 就断了。
    # 影子段只能吃"剩下的时间"，宁可少试两条，也不能让整次请求超时——
    # 超时会让用户連生产结果都拿不到，那是净损失。
    elapsed_so_far = max(0.0, float(production_elapsed))
    ceiling = float(shadow_opts.get("deadline_seconds",
                                    opts.get("shadow_deadline_seconds", 55.0)))
    # 整段 shadow 共用一个**绝对**截止时刻。此前组级与件级各算各的预算，
    # 40GP×1 实测会叠到 36s、把整次请求顶过 60s——预算必须只有一份。
    deadline = time.perf_counter() + max(0.0, min(requested_seconds,
                                                  ceiling - elapsed_so_far))
    max_specs = int(shadow_opts.get("max_specs", opts.get("shadow_max_specs", 9)))
    raw_seeds = shadow_opts.get("seeds") or opts.get("shadow_seeds")
    seeds = tuple(int(s) for s in raw_seeds) if raw_seeds else None
    specs = default_strategy_specs(seeds, max_specs=max(1, max_specs))
    seconds = max(0.0, deadline - time.perf_counter())

    # 影子阶段自己的缓存：键必须带种子，否则不同种子会命中同一份缓存，
    # 看起来"候选都一样"其实是缓存串了。
    cache: dict[tuple, dict] = {}

    def evaluate(alloc: Allocation, slot_seeds: list[int] | None) -> dict:
        key = (_alloc_key(alloc), tuple(slot_seeds) if slot_seeds else None)
        if key not in cache:
            solved = _solve_allocation(
                alloc, solver_pkgs, solver_profile, codes, rows,
                slots=slots, search_restarts=search_restarts, with_coords=True,
                strict_profile=strict_profile,
                exception_allowed=allowed_exceptions,
                prefer_same_name=prefer_same_name,
                odd_group_mode=odd_group_mode,
                search_seeds=slot_seeds)
            solved["evaluated_allocations"] = len(alloc.bins)
            solved["truncated_by_budget"] = False
            solved["layout_key"] = _layout_key(solved)
            cache[key] = solved
        return cache[key]

    # 生产结果补上 layout_key，才能参与去重（它没有再跑一次 Solver）。
    base_solved = dict(baseline)
    base_solved["layout_key"] = _layout_key(baseline)
    base_solved["evaluated_allocations"] = 1
    base_solved["truncated_by_budget"] = False

    records, report = portfolio_candidates(
        groups, n_bins, evaluate, specs, seconds=seconds,
        bin_capacities=capacities, group_name=_default_name,
        prefer_same_name=prefer_same_name, bin_payloads=payloads,
        baseline_alloc=baseline_alloc, baseline_solved=base_solved)

    # --- 件级分配族：历史 80/80 真正出来的那条路，单独成族 ---
    pkg_candidates: list[dict] = []
    remaining = max(0.0, deadline - time.perf_counter())
    # 只剩不到 6s 就不要再起一次整票求解：那样只会在截止时刻之后多跑一个
    # 完整的 Solver 调用，把超时风险留给用户，换来的候选也用不上。
    if bool(shadow_opts.get("include_package_level", True)) and remaining >= 6.0:
        try:
            pkg_candidates = _package_level_candidates(
                solver_pkgs=solver_pkgs, solver_profile=solver_profile,
                codes=codes, rows=rows, slots=slots,
                search_restarts=search_restarts, strict_profile=strict_profile,
                allowed_exceptions=allowed_exceptions, groups=groups,
                capacities=capacities,
                seeds=(seeds or DEFAULT_PORTFOLIO_SEEDS)[:2],
                seconds=remaining, deadline=deadline)
        except Exception as exc:  # 件级族失败不影响组级族与生产结果
            report["package_level_error"] = f"{type(exc).__name__}: {exc}"
    else:
        report["package_level_skipped"] = ("no_time_budget" if remaining < 6.0
                                           else "disabled")
    # 与组级族按落位指纹去重（两条路可能收敛到同一份摆法）
    for cand in pkg_candidates:
        key = _layout_key(cand)
        if any(_layout_key(r) == key for r in records):
            report["skipped_duplicate"] = int(report.get("skipped_duplicate") or 0) + 1
            continue
        records.append(cand)
    records.sort(key=lambda r: float(r.get("score") or 0.0), reverse=True)
    report["package_level_candidates"] = len(pkg_candidates)
    report["package_level_seconds"] = round(remaining, 2)
    report["budget_requested_seconds"] = requested_seconds
    report["budget_granted_seconds"] = round(seconds, 3)
    report["budget_ceiling_seconds"] = ceiling
    report["production_elapsed_before_shadow"] = round(elapsed_so_far, 3)

    # 分母统一用"可装体积"（门高限制后），与空间卡同一口径
    usable = _usable_volumes(codes, slots)
    candidates = [_candidate_summary(r, codes, usable) for r in records]
    for c in candidates:
        c["integrity"] = ("GROUP_SPLIT"
                          if (c.get("group_integrity") or {}).get("split_count")
                          else "OK")
    baseline_summary = _candidate_summary(
        {"strategy_id": "production_base", "strategy_label": "生产当前口径（optimise）",
         "order": "max_volume_first", "slot_mode": "production", "seed": None,
         "slot_seeds": None, "evaluated_allocations": 1,
         "truncated_by_budget": False, **baseline},
        codes, usable)
    baseline_summary["integrity"] = "OK"

    # 严格候选 = 没有把配垛组拆开的。分组不可拆是配垛的前提，件数再高也不能
    # 让它当"优选方案"，否则等于用拆散托盘换件数——这正是历史 80/80 的真实代价：
    # 4 个配垛组被拆到不同柜（见 group_integrity.split_groups）。
    strict = [c for c in candidates if c["integrity"] == "OK"]
    best_strict = strict[0] if strict else None
    best_any = candidates[0] if candidates else None

    def _delta(c: dict | None) -> dict | None:
        if not c:
            return None
        return {
            "placed": c["placed"] - baseline_summary["placed"],
            "volume_m3": round(c["volume_m3"] - baseline_summary["volume_m3"], 4),
            "blocking_violations": (c["blocking_violations"]
                                    - baseline_summary["blocking_violations"]),
        }

    split_ones = [c for c in candidates if c["integrity"] != "OK"]
    return {
        "enabled": True,
        "purpose": "并列对比，不覆盖生产结果、不写正式 Plan",
        "baseline_result": baseline_summary,
        "portfolio_candidates": candidates,
        "selected_shadow_candidate": best_strict,
        "best_unrestricted_candidate": best_any,
        "delta_vs_baseline": _delta(best_strict),
        "delta_unrestricted": _delta(best_any),
        "integrity_note": (
            "严格候选里最高的就是 production 本身" if best_strict
            and best_strict["strategy_id"] == "S0_baseline_allocation"
            else None),
        "candidates_breaking_stack_groups": [
            {"strategy_id": c["strategy_id"], "placed": c["placed"],
             "split_count": c["group_integrity"]["split_count"],
             "split_groups": c["group_integrity"]["split_groups"]}
            for c in split_ones],
        "report": report,
        "specs": [{"strategy_id": s.strategy_id, "order": s.order,
                   "slot_mode": s.slot_mode, "seed": s.seed,
                   "allocation": s.allocation, "label": s.label} for s in specs],
        "notes": [
            "候选的合法性一律来自该次求解内的生产 Validator；未通过者同样列出，"
            "由 blocking_violations 体现，不因件数高而隐藏。",
            "配垛组被拆开的候选（integrity=GROUP_SPLIT）只作对照，不进"
            " selected_shadow_candidate；拆组会破坏整组不可拆的配垛前提。",
            "选中的 shadow 候选不改变 result 字段，也不写入任何 Plan。",
        ],
    }


def solve_full_load(
    packages: list[dict],
    *,
    profile_id: str = "generic",
    container_codes: list[str] | None = None,
    detected_company: str | None = None,
    profile_confirmed: bool = False,
    options: dict | None = None,
    db_profiles: list[dict] | None = None,
    rows: list[dict] | None = None,
    slots: list[dict] | None = None,
) -> dict:
    """满载寻优主入口。返回完整 Shadow 结果，不落库、不改源数据。"""
    opts = options or {}
    profile_obj = load_profile(profile_id, db_profiles)
    profile = profile_obj["profile"]
    warnings = list(profile_obj["warnings"])

    mismatch = customer_mismatch(profile, detected_company)
    warnings.extend(mismatch)
    if any(w.get("requires_confirmation") for w in mismatch) and not profile_confirmed:
        return {
            "module": MODULE_ID, "rule_version": RULE_VERSION,
            "stopped": True, "reason": "CUSTOMER_PROFILE_MISMATCH_UNCONFIRMED",
            "warnings": warnings, "rule_snapshot": profile_obj["snapshot"],
        }

    defaults = (profile or {}).get("defaults") or {}
    prefixes = defaults.get("group_prefixes") or []
    cargos, cargo_warnings = _cargo_objects(packages, profile, prefixes)
    warnings.extend(cargo_warnings)
    if not cargos:
        return {
            "module": MODULE_ID, "rule_version": RULE_VERSION,
            "stopped": True, "reason": "NO_VALID_CARGO",
            "warnings": warnings, "rule_snapshot": profile_obj["snapshot"],
        }

    if not container_codes and slots:
        container_codes = [str(s.get("code") or s.get("container_code") or "40GP")
                           for s in slots if isinstance(s, dict)]
    codes = container_codes or [defaults.get("container_types", ["40GP"])[0]] * 1
    n_bins = len(codes)
    prefer_same_name = bool(opts.get("prefer_same_container_same_name", True))
    # 奇数件消化策略：pair_only=历史行为；triple_first=允许真三层垛+落单件消化。
    # 搜索偏好，不改客户规则；默认保持历史行为。
    odd_group_mode = str(opts.get("odd_group_mode", "pair_only") or "pair_only")
    if odd_group_mode not in ("pair_only", "triple_first"):
        odd_group_mode = "pair_only"
    exception_mode = str(opts.get("exception_mode", "off") or "off")
    raw_allowed = opts.get("allowed_exceptions") or []
    allowed_exceptions = {
        str(x) for x in raw_allowed if str(x) in EXCEPTION_WHITELIST
    } if exception_mode == "preview" else set()
    solver_profile, exception_meta = _relaxed_profile(profile, allowed_exceptions)
    solver_cargos = cargos
    if "P_LAYER" in allowed_exceptions:
        # 仅在预览副本里去掉 P 标记，原件 remarks/来源/报告全部保留。
        solver_cargos = [replace(c, remarks=None) if c.remarks else c for c in cargos]
        exception_meta["p_layer_preview"] = (
            "预览副本移除 P（双层）备注以测试其它摆法；原箱单备注未改动")
    combos = build_groups(
        solver_cargos, solver_profile, prefer_same_name=prefer_same_name,
        voluntary_same_name_pairs=prefer_same_name,
        odd_group_mode=odd_group_mode)
    solver_pkgs = _to_solver_packages(solver_cargos, solver_profile, combos)
    # 严格规则快照始终保留，供逐件例外识别使用。
    strict_combos = (build_groups(
        cargos, profile, prefer_same_name=prefer_same_name,
        voluntary_same_name_pairs=prefer_same_name,
        odd_group_mode=odd_group_mode)
        if allowed_exceptions else combos)
    capacities = _container_capacities(codes, slots)
    payloads = _container_payloads(codes, slots)

    t0 = time.perf_counter()
    # The production Solver is the expensive part (one full solve per bin).
    # ``search_restarts`` is a SEARCH control only: it never changes a customer
    # rule, container spec or placement rule.  Caching each evaluated allocation
    # also removes the redundant final re-solve that used to double the runtime.
    search_restarts = max(0, int(opts.get("search_restarts", 800)))
    cache: dict[tuple, dict] = {}

    def solve_fn(a: Allocation) -> dict:
        key = _alloc_key(a)
        if key not in cache:
            cache[key] = _solve_allocation(
                a, solver_pkgs, solver_profile, codes, rows,
                slots=slots, search_restarts=search_restarts, with_coords=True,
                strict_profile=profile, exception_allowed=allowed_exceptions,
                prefer_same_name=prefer_same_name,
                odd_group_mode=odd_group_mode)
        return cache[key]

    def eval_fn(a: Allocation) -> float:
        return solve_fn(a)["score"]

    search_options = {
        "multistart_starts": int(opts.get("multistart_starts", 3)),
        "alns_iterations": int(opts.get("alns_iterations", 12)),
        "alns_seconds": float(opts.get("alns_seconds", 10.0)),
        "time_budget_seconds": float(opts.get("time_budget_seconds", 35.0)),
        "alns_seed": int(opts.get("alns_seed", 20261121)),
    }
    alloc, search_report = optimise(
        combos["group_objects"], n_bins, eval_fn, search_options,
        bin_capacities=capacities, group_name=_default_name,
        prefer_same_name=prefer_same_name, bin_payloads=payloads)
    final_key = _alloc_key(alloc)
    final = cache.get(final_key)
    if final is None:
        final = _solve_allocation(
            alloc, solver_pkgs, solver_profile, codes, rows,
            slots=slots, search_restarts=search_restarts, with_coords=True,
            strict_profile=profile, exception_allowed=allowed_exceptions,
            prefer_same_name=prefer_same_name,
            odd_group_mode=odd_group_mode)
    if bool(opts.get("fill_repair", True)):
        alloc, final, repair_moves = _fill_repair(alloc, final, solve_fn, n_bins)
        search_report["fill_repair"] = {
            "enabled": True, "moves_tried": repair_moves,
            "placed_after": sum(int(b.get("placed") or 0)
                                for b in final.get("per_bin") or []),
        }
    search_report["search_restarts"] = search_restarts
    search_report["evaluated_allocations"] = len(cache)
    search_report["prefer_same_container_same_name"] = prefer_same_name
    search_report["odd_group_mode"] = odd_group_mode
    search_report["absorbed_singles"] = combos.get("absorbed_singles") or []

    result = {
        "module": MODULE_ID,
        "rule_version": RULE_VERSION,
        "result_id": f"FULLLOAD-{uuid.uuid4().hex[:10]}",
        "stopped": False,
        "profile": {
            "profile_id": profile_id,
            "name": (profile or {}).get("name") or "通用规则",
        },
        "rule_snapshot": profile_obj["snapshot"],
        "warnings": warnings,
        "request": {
            "container_codes": codes,
            "container_slots": slots or [],
            "detected_company": detected_company,
            "profile_confirmed": profile_confirmed,
            "options": opts,
        },
        "cargo_count": len(cargos),
        "exception_preview": exception_meta,
        "combos": {
            "groups": combos["groups"],
            "singles": combos["singles"],
            "hard_height_limit_mm": combos["hard_height_limit_mm"],
            # 例外预览时这里仍是原客户规则，用来逐件识别违规，不展示放宽后的口径。
            "constraints": {
                k: {kk: vv for kk, vv in v.items() if kk != "rule_ids"}
                for k, v in strict_combos["constraints"].items()
            },
        },
        "allocation": {
            "bins": [
                {"slot": i, "container_code": codes[i] if i < len(codes) else None,
                 "stack_group_ids": [g.stack_group_id for g in b],
                 "cargo_ids": [m.cargo_id for g in b for m in g.members]}
                for i, b in enumerate(alloc.bins)
            ],
            "search_report": search_report,
        },
        "result": final,
        "delivery_eligible": False,
        "notes": [
            "Shadow 研究模式，未写正式 Plan、未改客户档案与生产 Base。",
            "承托关系来自 Solver 实际落位；规则例外按原客户档案识别，不因预览而消失。",
            "证据缺口（如顶载声明）不会被规则评分消除，delivery_eligible 恒为 false。",
        ],
        "elapsed_seconds": round(time.perf_counter() - t0, 3),
    }
    from .arrangement import analyze_container_space, build_full_arrangement
    result["arrangement"] = build_full_arrangement(result, cargos, profile)
    result["space"] = analyze_container_space(result, codes, slots, cargos=cargos)

    # --- Gate 10 Shadow：并列多策略候选，绝不覆盖上面的生产结果 ---
    raw_shadow = opts.get("shadow")
    if isinstance(raw_shadow, dict):
        shadow_on = bool(raw_shadow.get("enabled", True))
    elif raw_shadow is None:
        shadow_on = bool(opts.get("shadow_enabled", True))
    else:
        shadow_on = bool(raw_shadow)
    if shadow_on:
        t_shadow = time.perf_counter()
        try:
            result["shadow"] = _shadow_portfolio(
                groups=combos["group_objects"], n_bins=n_bins, codes=codes,
                solver_pkgs=solver_pkgs, solver_profile=solver_profile,
                strict_profile=profile, rows=rows, slots=slots,
                search_restarts=search_restarts, capacities=capacities,
                payloads=payloads, prefer_same_name=prefer_same_name,
                odd_group_mode=odd_group_mode,
                allowed_exceptions=allowed_exceptions,
                baseline=final, baseline_alloc=alloc, options=opts,
                production_elapsed=time.perf_counter() - t0)
        except Exception as exc:  # 影子阶段失败不得影响生产结果
            result["shadow"] = {
                "enabled": True, "failed": True,
                "reason": f"{type(exc).__name__}: {exc}",
                "baseline_result": None, "portfolio_candidates": [],
                "selected_shadow_candidate": None,
            }
            warnings.append({
                "code": "SHADOW_PORTFOLIO_FAILED", "severity": "warning",
                "message": f"多策略 Shadow 未完成（生产结果不受影响）：{exc}",
            })
        result["shadow"]["elapsed_seconds"] = round(time.perf_counter() - t_shadow, 3)
        result["notes"].append(
            "shadow 为并列对比候选，不代表正式结论；选中项不覆盖 result。")
    else:
        result["shadow"] = {"enabled": False,
                            "reason": "shadow disabled by options"}

    if allowed_exceptions:
        warnings.append({
            "code": "RULE_EXCEPTION_PREVIEW",
            "severity": "warning",
            "message": (
                "例外预览按显式白名单停用部分客户规则，仅展示几何可装的摆法；"
                "原规则、来源与例外清单均保留，不代表批准或可出运。"),
        })
        result["notes"].append("例外预览不是合规方案，不得据此出运或修改客户规则。")
    return result


def list_rule_profiles(db_rows: list[dict] | None = None) -> list[dict]:
    return list_profiles(db_rows)
