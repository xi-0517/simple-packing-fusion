"""Gate Z6 · 多装箱方案生成（B+ 多方案候选层）。

这一层刻意**只做编排**：候选的几何、规则与验证全部来自生产链路
（``solve_full_load`` → ``_solve_allocation`` → ``cand.verify`` → 生产
Validator）。本模块不重新定义任何客户规则、不改柜型权威尺寸、不写正式
Plan、不修改生产 Solver。

因此它的正确性边界很清晰：
  * 一个候选 = 一次独立的 ``solve_full_load`` 调用（独立柜型组合）；
  * 每个候选的合法性来自该次调用内的生产 Validator，不是自评；
  * 候选之间用**落位指纹**去重，避免"只换种子"的重复方案；
  * 评分只做排序，原始指标全部保留，不做不可解释的单一分数。

三个约束语义（任务书 Z6-1 §4.2）：
  * ``FIXED``     用户指定柜型柜量为硬约束，只求解这一种；失败时给出建议
                  但**明确标记未应用**（``suggestions_only``）。
  * ``PREFERRED`` 优先用户组合，允许在授权范围内扩展，差异必须标注。
  * ``FLEXIBLE``  在授权范围内搜索柜型/柜量/混合组合。
"""
from __future__ import annotations

import hashlib
import itertools
import time
from dataclasses import dataclass, field
from typing import Any, Iterable

MODULE_ID = "simple_packing.multi_plan"
MODULE_VERSION = "Z6-1"

MODE_FIXED = "FIXED"
MODE_PREFERRED = "PREFERRED"
MODE_FLEXIBLE = "FLEXIBLE"
_MODES = (MODE_FIXED, MODE_PREFERRED, MODE_FLEXIBLE)


class MultiPlanConstraintError(ValueError):
    """约束语义非法（例如 FIXED 却要求搜索其它柜型）。调用方应转 422。"""


# --------------------------------------------------------------------------- #
# 约束语义
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class PlanConstraint:
    """用户对柜型/柜量的授权语义。

    ``fixed_codes`` 是用户**原始**选择的柜型序列（含顺序与重复），PREFERRED /
    FLEXIBLE 下的替代组合只能出现在 ``allowed_codes`` 内，且柜量不得超过
    ``max_count``。``allow_add_count=False`` 时连一个柜都不许加。
    """

    mode: str = MODE_FIXED
    fixed_codes: tuple[str, ...] = ()
    allowed_codes: tuple[str, ...] = ()
    min_count: int | None = None
    max_count: int | None = None
    allow_mix: bool = False
    allow_add_count: bool = True
    max_candidates: int = 8

    def __post_init__(self) -> None:
        mode = str(self.mode or MODE_FIXED).upper()
        if mode not in _MODES:
            raise MultiPlanConstraintError(
                f"未知的配置语义 {self.mode!r}；只接受 FIXED / PREFERRED / FLEXIBLE。")
        object.__setattr__(self, "mode", mode)
        codes = tuple(str(c).strip().upper() for c in (self.fixed_codes or ()) if str(c).strip())
        if not codes:
            raise MultiPlanConstraintError("必须给出至少一个原始柜型（fixed_codes 为空）。")
        object.__setattr__(self, "fixed_codes", codes)
        allowed = tuple(str(c).strip().upper() for c in (self.allowed_codes or ()) if str(c).strip())
        if mode == MODE_FIXED:
            # FIXED 下即使传了 allowed_codes 也不使用——不让"顺手多给一个列表"
            # 悄悄把严格配置变成可搜索配置。
            object.__setattr__(self, "allowed_codes", ())
        else:
            if not allowed:
                raise MultiPlanConstraintError(
                    f"{mode} 模式必须给出允许柜型列表（allowed_codes）。")
            unknown = [c for c in allowed if c not in codes and not _known(c)]
            if unknown:
                raise MultiPlanConstraintError(f"允许柜型不在权威配置中：{unknown}")
            object.__setattr__(self, "allowed_codes", allowed)
        fixed_n = len(codes)
        lo = self.min_count if self.min_count is not None else fixed_n
        hi = self.max_count if self.max_count is not None else fixed_n
        if lo < 1:
            raise MultiPlanConstraintError("min_count 不能小于 1。")
        if hi < lo:
            raise MultiPlanConstraintError(f"max_count({hi}) 不能小于 min_count({lo})。")
        if mode == MODE_FIXED and (lo != fixed_n or hi != fixed_n):
            raise MultiPlanConstraintError(
                "FIXED 模式的柜量区间必须等于原始柜量；需要调整柜量请改用 PREFERRED/FLEXIBLE。")
        if not self.allow_add_count and hi > fixed_n:
            raise MultiPlanConstraintError(
                "allow_add_count=False 时 max_count 不得超过原始柜量。")
        if mode != MODE_FIXED and hi > fixed_n and not self.allow_add_count:
            raise MultiPlanConstraintError("柜量上限超过原始柜量但未授权加柜。")
        object.__setattr__(self, "min_count", lo)
        object.__setattr__(self, "max_count", hi)
        object.__setattr__(self, "max_candidates", max(1, min(int(self.max_candidates or 8), 12)))

    @property
    def strict_only(self) -> bool:
        return self.mode == MODE_FIXED

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "fixed_codes": list(self.fixed_codes),
            "allowed_codes": list(self.allowed_codes),
            "min_count": self.min_count,
            "max_count": self.max_count,
            "allow_mix": bool(self.allow_mix),
            "allow_add_count": bool(self.allow_add_count),
            "max_candidates": self.max_candidates,
        }


def _known(code: str) -> bool:
    from app.services.loading.container_specs import get_profile
    try:
        get_profile(code)
        return True
    except Exception:  # noqa: BLE001 - 未知柜型只是"不允许"，不是异常路径
        return False


# --------------------------------------------------------------------------- #
# 柜型组合枚举
# --------------------------------------------------------------------------- #
def _volume_rank(code: str) -> float:
    """按权威内体积给出**序位**（0=最小），仅用于"偏离原始组合多少"的启发式代价。

    用序位而不是 m³：混用体积会让"换柜型"的代价（几十）压过"加一个柜"
    （十），于是搜索永远先试换柜型、从不试加柜量——而加柜量恰恰是最常见的
    真实解法。
    """
    from app.services.loading.container_specs import get_profile
    order = ["20GP", "40GP", "40HC"]
    try:
        get_profile(code)
    except Exception:  # noqa: BLE001
        return float(len(order))
    key = code.upper()
    if key in order:
        return float(order.index(key))
    # 未在序列里的合法柜型按内体积插入序位，保持可比
    try:
        p = get_profile(code)
        vol = (p.internal_length_mm * p.internal_width_mm * p.internal_height_mm) / 1e9
    except Exception:  # noqa: BLE001
        return float(len(order))
    from app.services.loading.container_specs import get_profile as gp
    ref = []
    for c in order:
        q = gp(c)
        ref.append((q.internal_length_mm * q.internal_width_mm * q.internal_height_mm) / 1e9)
    return float(sum(1 for v in ref if v < vol))


def _deviation_cost(composition: tuple[str, ...], fixed: tuple[str, ...]) -> float:
    """组合与用户原始选择的偏离代价（仅排序用，越小越接近原意）。

    只回答"改了多少"，不回答"好不好"——后者必须由真实求解结果决定。
    """
    count_cost = 10.0 * abs(len(composition) - len(fixed))
    comp_rank = sorted((_volume_rank(c) for c in composition), reverse=True)
    fixed_rank = sorted((_volume_rank(c) for c in fixed), reverse=True)
    rank_cost = 5.0 * sum(abs(a - b) for a, b in itertools.zip_longest(
        comp_rank, fixed_rank, fillvalue=0.0))
    distinct_extra = len(set(composition)) - len(set(fixed))
    mix_cost = 3.0 * max(0, distinct_extra)
    return round(count_cost + rank_cost + mix_cost, 3)


def enumerate_compositions(constraint: PlanConstraint) -> list[dict[str, Any]]:
    """按**分层优先级**给出候选柜型组合（原始组合恒为第一条）。

    分层顺序是按"真实修复路径"排的，不是按数学上的组合大小：
      T0 用户原始组合；
      T1 同柜型加柜量（+1、+2…）——最常见的真实解法，必须最先试；
      T2 换柜型、柜量不变；
      T3 换柜型并加柜量；
      T4 混合柜型（仅在授权混合时）。
    这样即使候选上限很小，也不会出现"3×40GP 恰好是第 7 条、永远没被评估"
    ——那会让系统对一个只需加柜的箱子回答"没有可行组合"。
    """
    fixed = constraint.fixed_codes
    original = {
        "codes": list(fixed),
        "is_original": True,
        "deviation_cost": 0.0,
        "label": _label(fixed),
        "tier": "T0_original",
    }
    if constraint.strict_only:
        return [original]

    pool = list(dict.fromkeys(constraint.allowed_codes))
    lo, hi = int(constraint.min_count or len(fixed)), int(constraint.max_count or len(fixed))
    fixed_n = len(fixed)
    tiers: list[tuple[str, list[tuple[str, ...]]]] = []

    # T1：同柜型（原始柜型，含混装原始组合里的主类型）加柜量
    t1_codes: list[tuple[str, ...]] = []
    for code in dict.fromkeys(fixed):
        for n in range(fixed_n + 1, hi + 1):
            t1_codes.append(tuple([code] * n))
    tiers.append(("T1_add_count_same_type", t1_codes))

    # T2：换柜型、柜量不变（仅当原始柜量落在授权区间内）
    t2_codes: list[tuple[str, ...]] = []
    if lo <= fixed_n <= hi:
        for code in pool:
            t2_codes.append(tuple([code] * fixed_n))
    tiers.append(("T2_change_type_same_count", t2_codes))

    # T3：换柜型并加柜量
    t3_codes: list[tuple[str, ...]] = []
    for code in pool:
        for n in range(max(lo, fixed_n + 1), hi + 1):
            t3_codes.append(tuple([code] * n))
    tiers.append(("T3_change_type_add_count", t3_codes))

    # T4：混合组合（两类型计数组合；三类型仅在柜量允许时）
    t4_codes: list[tuple[str, ...]] = []
    if constraint.allow_mix and len(pool) >= 2:
        for a, b in itertools.combinations(pool, 2):
            for na in range(1, hi):
                for nb in range(1, hi - na + 1):
                    if lo <= na + nb <= hi:
                        t4_codes.append(tuple([a] * na + [b] * nb))
        if len(pool) >= 3 and hi >= 3:
            for trio in itertools.combinations(pool, 3):
                for counts in itertools.product(range(1, hi), repeat=3):
                    if lo <= sum(counts) <= hi:
                        t4_codes.append(tuple(c for c, n in zip(trio, counts)
                                              for _ in range(n)))
    tiers.append(("T4_mixed", t4_codes))

    seen: set[tuple[str, ...]] = {tuple(fixed)}
    out = [original]
    budget = max(0, constraint.max_candidates - 1)
    for tier_name, comps in tiers:
        ordered = sorted(
            {tuple(sorted(c, key=lambda x: (-_volume_rank(x), x))) for c in comps} - seen,
            key=lambda comp: (_deviation_cost(comp, fixed), len(comp), comp))
        for comp in ordered:
            if len(out) - 1 >= budget:
                return out
            if comp in seen:
                continue
            seen.add(comp)
            out.append({
                "codes": list(comp),
                "is_original": False,
                "deviation_cost": _deviation_cost(comp, fixed),
                "label": _label(comp),
                "tier": tier_name,
            })
    return out


def _label(codes: tuple[str, ...] | list[str]) -> str:
    counts: dict[str, int] = {}
    order: list[str] = []
    for c in codes:
        if c not in counts:
            counts[c] = 0
            order.append(c)
        counts[c] += 1
    return " + ".join(f"{c}×{counts[c]}" for c in order)


# --------------------------------------------------------------------------- #
# 指纹与去重
# --------------------------------------------------------------------------- #
def placement_signature(per_bin: list[dict], codes: list[str]) -> str:
    """落位指纹：柜型组合 + 每件货的 (柜位, x, y, z, 朝向)。

    不包含 cargo 顺序、不包含耗时、不包含候选名 —— 因此"只换随机种子但摆法
    完全一样"的两条候选会得到同一个指纹，被去重掉。
    """
    rows: list[str] = []
    for b in per_bin or []:
        slot = b.get("slot")
        for c in b.get("coords") or []:
            rows.append("|".join([
                str(slot), str(c.get("cargo_id")),
                f"{float(c.get('x') or 0):.0f}", f"{float(c.get('y') or 0):.0f}",
                f"{float(c.get('z') or 0):.0f}", "1" if c.get("rotated") else "0",
            ]))
    rows.sort()
    payload = "\n".join(["codes=" + ",".join(codes)] + rows)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


def allocation_signature(per_bin: list[dict], codes: list[str]) -> str:
    """分配指纹：柜型组合 + 每柜装了哪些 cargo_id（不考虑坐标）。"""
    rows = []
    for b in per_bin or []:
        ids = sorted(str(c.get("cargo_id")) for c in (b.get("coords") or []))
        rows.append(f"{b.get('slot')}:" + ",".join(ids))
    rows.sort()
    payload = "\n".join(["codes=" + ",".join(codes)] + rows)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


# --------------------------------------------------------------------------- #
# 失败原因分类
# --------------------------------------------------------------------------- #
#: 生产 Validator 代码 → (大类, 中文解释)。只映射有确定含义的代码，
#: 未列出的原样上报，绝不猜测。
_VALIDATOR_CATEGORY: dict[str, tuple[str, str]] = {
    "PAYLOAD_EXCEEDED": ("WEIGHT_PAYLOAD", "超出柜体最大载重"),
    "FLOOR_LOAD_EXCEEDED": ("WEIGHT_FLOOR", "地坪载荷超限"),
    "LOCAL_FLOOR_LOAD_EXCEEDED": ("WEIGHT_FLOOR", "局部地坪载荷超限"),
    "CG_HEIGHT_LIMIT_EXCEEDED": ("WEIGHT_BALANCE", "重心高度超限"),
    "CG_X_LIMIT_EXCEEDED": ("WEIGHT_BALANCE", "前后偏载超限"),
    "CG_Y_LIMIT_EXCEEDED": ("WEIGHT_BALANCE", "左右偏载超限"),
    "CENTER_OF_MASS_UNSUPPORTED": ("WEIGHT_BALANCE", "重心无支撑依据"),
    "DOOR_WIDTH_EXCEEDED": ("DOOR_LIMIT", "货物宽度无法通过柜门"),
    "DOOR_HEIGHT_EXCEEDED": ("DOOR_LIMIT", "货物高度无法通过柜门"),
    "HEIGHT_OVERFLOW": ("GEOMETRY", "货物高度超出柜内净高"),
    "LENGTH_OVERFLOW": ("GEOMETRY", "货物长度超出柜内净长"),
    "OVERLAP": ("GEOMETRY", "落位相互重叠"),
    "INSUFFICIENT_SUPPORT": ("SUPPORT", "支撑面积不足"),
    "SUPPORT_GAP": ("SUPPORT", "支撑间隙异常"),
    "SUPPORT_HEIGHT_MISMATCH": ("SUPPORT", "支撑面高度不一致"),
    "FLOATING_PACKAGE": ("SUPPORT", "货物悬空"),
    "STACK_HEIGHT_LIMIT_EXCEEDED": ("SUPPORT", "堆码高度超限"),
    "STACK_LAYERS_EXCEEDED": ("LAYERS", "堆码层数超限"),
    "TOP_LOAD_EXCEEDED": ("TOP_LOAD", "顶面承压超限"),
    "TOP_LOAD_UNVERIFIED": ("TOP_LOAD", "顶面承压无书面证据"),
    "MISSING_MASS": ("WEIGHT_EVIDENCE", "缺少重量数据"),
    "NO_KNOWN_MASS": ("WEIGHT_EVIDENCE", "无任何可用重量"),
    "NET_ONLY_WEIGHT": ("WEIGHT_EVIDENCE", "只有净重，不可作承重依据"),
    "ESTIMATED_WEIGHT": ("WEIGHT_EVIDENCE", "重量为估算值"),
    "MISSING_DIMENSION": ("DATA", "缺少尺寸"),
    "MISSING_PLACEMENT": ("DATA", "货物无落位记录"),
    "UNKNOWN_PLACEMENT": ("DATA", "落位记录不可识别"),
    "ORIENTATION_MISMATCH": ("RULE", "朝向不符合要求"),
    "ROTATION_NOT_ALLOWED": ("RULE", "不允许旋转"),
    "CUSTOMER_LAYER_LIMIT_EXCEEDED": ("RULE", "超出客户层数规则"),
    "CUSTOMER_EXACT_LAYERS_VIOLATED": ("RULE", "不符合客户精确层数规则"),
    "CUSTOMER_MIN_LAYERS_VIOLATED": ("RULE", "低于客户最少层数"),
    "P_SALES_LAYER_REQUIREMENT_VIOLATED": ("RULE", "P（双层）双层要求未满足"),
    "SAME_SIZE_ONLY_VIOLATED": ("RULE", "同规格混装违规"),
    "RESERVE_VIOLATION": ("RULE", "预留区被占用"),
    "DUPLICATE_PLACEMENT": ("DATA", "同一货物重复落位"),
    "PACKAGE_PAIR_NOT_FOUND": ("LAYERS", "要求配对层数但找不到合法配对件"),
    "EXACT_LAYERS_UNMET": ("LAYERS", "精确层数规则未满足"),
    "MIN_LAYERS_UNMET": ("LAYERS", "最少层数规则未满足"),
}

#: 求解器只给中文说明、不给机器码的那几条（``n_layer`` 的默认兜底与
#: ``solver`` 的单层失败说明）。按关键词归类，全部给的是"为什么不进去"，
#: 不推断"换柜就能进去"。
_TEXT_REASON_RULES: list[tuple[tuple[str, ...], str]] = [
    (("底层空间不足",), "SPACE_FLOOR"),
    (("柜门", "门洞"), "DOOR_LIMIT"),
    (("缺少毛重", "没有毛重"), "WEIGHT_EVIDENCE"),
    (("易碎", "未确认可堆码", "堆码许可", "顶载荷", "支撑条件"), "SUPPORT"),
    (("超出箱体", "超出柜内", "超出内尺寸"), "GEOMETRY"),
]

CATEGORY_LABELS: dict[str, str] = {
    "SPACE_VOLUME": "配置容积理论上不足（体积维度）",
    "SPACE_FLOOR": "地坪/底层空间被占满（不是体积不足，是底面积与空腔不匹配）",
    "GEOMETRY": "几何上放不进（高度/长度/重叠）",
    "DOOR_LIMIT": "货物无法通过柜门",
    "SUPPORT": "支撑/堆码结构不成立",
    "LAYERS": "堆码层数受限",
    "WEIGHT_PAYLOAD": "柜体最大载重不足",
    "WEIGHT_FLOOR": "地坪载荷不足",
    "WEIGHT_BALANCE": "偏载/重心不达标",
    "WEIGHT_EVIDENCE": "重量依据缺失（不得用 N.W. 代替 G.W.）",
    "TOP_LOAD": "顶载证据或承压不足",
    "RULE": "客户规则阻止",
    "DATA": "货物数据不完整",
    "SEARCH_MISS": "求解器未找到可行位置（不等于几何上不可能）",
    "SEARCH_BUDGET": "搜索预算耗尽（未穷尽）",
    "UNIDENTIFIED": "原因未识别",
}


def _categorise_unplaced(code: str | None, reason: str | None) -> str:
    """未装原因的 multi_plan 类目出口（F-02 统一分类）。

    机器码优先：先经 ``unplaced_reasons.resolve_reason``（全系统单一权威，
    PDF 出口也走它）拿 multi_plan 别名；仅当该权威尚未收录某码时，回退到本
    模块既有的 ``_VALIDATOR_CATEGORY``，保证老码语义零回归。确实没有机器码
    的 solver/n_layer 中文兜底文案由权威里的受控文本规则处理，未知一律
    UNIDENTIFIED，绝不猜测。
    """
    from app.services.simple_packing import unplaced_reasons as ur

    info = ur.resolve_reason(code, reason)
    mp = info["multi_plan_category"]
    if info["code"] and mp != "UNIDENTIFIED":
        return mp
    key = (code or "").strip().upper()
    if key in _VALIDATOR_CATEGORY:
        return _VALIDATOR_CATEGORY[key][0]
    return mp


def classify_failures(blocking_codes: Iterable[str],
                      unplaced_detail: list[dict] | None,
                      *,
                      truncated: bool = False,
                      volume_exceeded: bool = False,
                      budget_status: str | None = None) -> dict[str, Any]:
    """把一次候选的阻断码与未装明细收敛成可执行的原因清单。

    规则：只做归类与计数，不推断未出现的原因；查不到的代码归 ``UNIDENTIFIED``
    并原样保留，绝不编造。
    """
    buckets: dict[str, list[str]] = {}
    for code in blocking_codes or ():
        cat = _VALIDATOR_CATEGORY.get(str(code), ("UNIDENTIFIED", str(code)))[0]
        buckets.setdefault(cat, []).append(str(code))
    if volume_exceeded:
        buckets.setdefault("SPACE_VOLUME", []).append("VOLUME_GT_CAPACITY")
    if truncated:
        buckets.setdefault("SEARCH_BUDGET", []).append("TRUNCATED_BY_BUDGET")
    detail_codes: list[str] = []
    for d in unplaced_detail or ():
        code = str(d.get("code") or "").strip()
        reason = str(d.get("reason") or "").strip()
        label = code.upper() or reason
        if not label:
            continue
        detail_codes.append(label)
        cat = _categorise_unplaced(code, reason)
        # 中文说明本身不是机器码；保留原文，报告里才能逐条回指。
        buckets.setdefault(cat, []).append(label[:120])
    return {
        "categories": [
            {"category": k,
             "label": CATEGORY_LABELS.get(k, k),
             "codes": sorted(set(v))}
            for k, v in sorted(buckets.items(),
                               key=lambda kv: (-len(kv[1]), kv[0]))
        ],
        "blocking_codes": sorted(set(str(c) for c in (blocking_codes or ()))),
        "unplaced_codes": sorted(set(detail_codes)),
        "truncated": bool(truncated),
        # F-03: three-state budget truth.  Kept additive; `truncated` remains a
        # plain bool for old clients while `budget_status` says COMPLETED /
        # TRUNCATED / UNKNOWN explicitly.
        "budget_status": budget_status or ("TRUNCATED" if truncated else "UNKNOWN"),
        "skipped_by_budget": False,
    }


# --------------------------------------------------------------------------- #
# 预算真值（F-03）
# --------------------------------------------------------------------------- #
def _budget_signal(res: Any) -> tuple[bool, str]:
    """Read the REAL truncation signal from a solve result, never a pre-call estimate.

    ``generate_multi_plan`` used to set ``truncated = remaining <
    per_candidate_seconds`` before calling ``solve_full_load``; that is only a
    "budget might be tight" guess.  The authoritative signal is the solver's
    own ``allocation.search_report.truncated_by_budget``.  Missing or malformed
    reports are UNKNOWN — not fabricated True/False.
    """
    if not isinstance(res, dict):
        return False, "UNKNOWN"
    allocation = res.get("allocation") or {}
    if not isinstance(allocation, dict):
        return False, "UNKNOWN"
    report = allocation.get("search_report")
    if not isinstance(report, dict) or "truncated_by_budget" not in report:
        return False, "UNKNOWN"
    value = report["truncated_by_budget"]
    if value is None:
        return False, "UNKNOWN"
    return bool(value), ("TRUNCATED" if value else "COMPLETED")


# --------------------------------------------------------------------------- #
# 单个候选
# --------------------------------------------------------------------------- #
def _summarise(res: dict, *, composition: dict, elapsed: float,
               truncated: bool, container_volume_m3: float,
               budget_status: str | None = None) -> dict[str, Any]:
    body = res.get("result") or {}
    per_bin = body.get("per_bin") or []
    codes = list(composition["codes"])
    placed = int(body.get("placed") or 0)
    total = int(body.get("total") or 0)
    occupy = float(body.get("occupy_m3") or 0.0)
    blocking = list(body.get("blocking_error_codes") or [])
    unplaced_detail: list[dict] = []
    for b in per_bin:
        for u in b.get("unplaced_detail") or ():
            unplaced_detail.append({**u, "slot": b.get("slot")})
    volume_exceeded = bool(container_volume_m3 and occupy > container_volume_m3 + 1e-6)
    failures = classify_failures(blocking, unplaced_detail,
                                 truncated=truncated,
                                 volume_exceeded=volume_exceeded,
                                 budget_status=budget_status)
    per_bin_summary = [{
        "slot": b.get("slot"),
        "code": codes[b.get("slot")] if isinstance(b.get("slot"), int) and b["slot"] < len(codes) else None,
        "placed": b.get("placed"),
        "count": b.get("count"),
        "volume_m3": b.get("volume_m3"),
        "unplaced": len(b.get("unplaced") or []),
        "blocking_errors": b.get("blocking_errors") or [],
    } for b in per_bin]
    allocation = allocation_signature(per_bin, codes)
    placement = placement_signature(per_bin, codes)
    util = round(occupy / container_volume_m3 * 100, 2) if container_volume_m3 else None
    return {
        "composition": {"codes": codes, "label": composition["label"],
                        "is_original": bool(composition["is_original"]),
                        "deviation_cost": composition["deviation_cost"]},
        "container_count": len(codes),
        "placed": placed,
        "total": total,
        "unplaced": max(0, total - placed),
        "completeness": round(placed / total, 4) if total else None,
        "occupy_m3": occupy,
        "container_volume_m3": round(container_volume_m3, 3) if container_volume_m3 else None,
        "volume_utilisation_pct": util,
        "total_mass_kg": body.get("total_mass_kg"),
        "blocking_violations": int(body.get("blocking_violations") or 0),
        "hard_error_codes": body.get("hard_error_codes") or [],
        "customer_error_codes": body.get("customer_error_codes") or [],
        "evidence_codes": body.get("evidence_codes") or [],
        "delivery_eligible": bool(body.get("delivery_eligible")),
        "validator_passed": not blocking,
        "allocation_signature": allocation,
        "placement_signature": placement,
        "per_bin": per_bin_summary,
        "unplaced_detail": unplaced_detail[:200],
        "failures": failures,
        "truncated_by_budget": bool(truncated),
        "budget_status": budget_status or ("TRUNCATED" if truncated else "UNKNOWN"),
        "budget_source": "search_report",
        "skipped_by_budget": False,
        "elapsed_seconds": round(elapsed, 3),
    }


def _candidate_payload(res: dict) -> dict[str, Any]:
    """抽出前端"选中该候选后用作当前方案"所需的最小完整快照。

    只搬运服务端已经算出来的字段，不重算坐标、不补造未装。``arrangement`` /
    ``space`` 一并带上，否则选择候选后 B+ 面板的配垛与空间卡会空一片。
    """
    keep = ("result_id", "cargo_count", "delivery_eligible", "rule_snapshot",
            "profile", "warnings", "notes", "exception_preview", "elapsed_seconds")
    out = {k: res.get(k) for k in keep if k in res}
    out["result"] = res.get("result") or {}
    out["space"] = res.get("space")
    out["arrangement"] = res.get("arrangement")
    combos = res.get("combos") or {}
    out["combos"] = {k: combos.get(k) for k in ("groups", "singles",
                                                "hard_height_limit_mm", "constraints")
                     if k in combos}
    out["request"] = {"container_codes": (res.get("request") or {}).get("container_codes")}
    return out


def _score(cand: dict[str, Any]) -> dict[str, Any]:
    """透明子分项 + 排序键；不输出不可解释的综合分。

    排序优先级（任务书 §5.5）：硬约束 → 完整装载 → Validator → 柜量 →
    均衡 → 空间利用 → 对原配置改动最小。
    """
    bins = [b for b in cand["per_bin"] if (b.get("count") or 0) > 0]
    fill = [float(b.get("placed") or 0) / max(1, int(b.get("count") or 1)) for b in bins]
    imbalance = round(max(fill) - min(fill), 4) if len(fill) > 1 else 0.0
    parts = {
        "validator_passed": 1 if cand["validator_passed"] else 0,
        "completeness": cand["completeness"] or 0.0,
        "container_count": -cand["container_count"],
        "imbalance": -imbalance,
        "volume_utilisation": (cand["volume_utilisation_pct"] or 0.0) / 100.0,
        "deviation": -float(cand["composition"]["deviation_cost"]),
    }
    key = (
        0 if cand["validator_passed"] else 1,
        -(cand["completeness"] or 0.0),
        cand["blocking_violations"],
        cand["container_count"],
        imbalance,
        # 偏离原始配置越小越靠前（正号 = 升序偏好小代价）；
        # 写成 -deviation 会让"改得最多的组合"排第一，那等于反着推荐。
        float(cand["composition"]["deviation_cost"]),
        -(cand["volume_utilisation_pct"] or 0.0),
    )
    return {
        "parts": parts,
        "imbalance": imbalance,
        "sort_key": list(key),
        "rationale": _rationale(cand, imbalance),
    }


def _rationale(cand: dict[str, Any], imbalance: float) -> str:
    bits: list[str] = []
    if cand["validator_passed"]:
        bits.append("生产 Validator 无阻断")
    else:
        bits.append(f"Validator 阻断 {cand['blocking_violations']} 项")
    bits.append(f"装载 {cand['placed']}/{cand['total']}")
    if cand["unplaced"]:
        bits.append(f"未装 {cand['unplaced']} 件")
    if cand["container_count"] > 1:
        bits.append(f"{cand['container_count']} 柜，柜间差 {imbalance:.2f}")
    if cand["composition"]["is_original"]:
        bits.append("与用户原始配置一致")
    else:
        bits.append(f"偏离原始配置 {cand['composition']['deviation_cost']:.1f}")
    if cand.get("budget_status") == "TRUNCATED" or cand["truncated_by_budget"]:
        bits.append("搜索预算耗尽（search_report 确认）")
    return "；".join(bits)


# --------------------------------------------------------------------------- #
# 主入口
# --------------------------------------------------------------------------- #
DEFAULT_SOLVE_OPTIONS: dict[str, Any] = {
    # 候选枚举阶段刻意用较轻的搜索预算：一个组合一次整票求解，重预算会把
    # 多方案总耗时推到不可用。真实生产单方案仍由 B+ 自己那份预算跑。
    "multistart_starts": 1,
    "alns_iterations": 3,
    "alns_seconds": 3.0,
    "time_budget_seconds": 8.0,
    "search_restarts": 40,
    "fill_repair": False,
    "shadow_enabled": False,
}


def _container_volume(codes: list[str], slots: list[dict] | None) -> float:
    total = 0.0
    for i, code in enumerate(codes):
        vol = None
        if slots and i < len(slots) and isinstance(slots[i], dict):
            s = slots[i]
            try:
                vol = (float(s.get("internal_length_mm") or 0)
                       * float(s.get("internal_width_mm") or 0)
                       * float(s.get("internal_height_mm") or 0)) / 1e9
            except (TypeError, ValueError):
                vol = None
        if not vol:
            from app.services.loading.container_specs import get_profile
            try:
                p = get_profile(code)
                vol = (p.internal_length_mm * p.internal_width_mm * p.internal_height_mm) / 1e9
            except Exception:  # noqa: BLE001
                vol = 0.0
        total += float(vol)
    return round(total, 4)


def generate_multi_plan(
    packages: list[dict],
    constraint: PlanConstraint,
    *,
    profile_id: str = "generic",
    detected_company: str | None = None,
    profile_confirmed: bool = False,
    rows: list[dict] | None = None,
    slots: list[dict] | None = None,
    db_profiles: list[dict] | None = None,
    solve_options: dict | None = None,
    deadline_seconds: float = 60.0,
    per_candidate_seconds: float = 20.0,
) -> dict[str, Any]:
    """生成多套候选方案。不写 Plan、不改源数据、不缓存跨请求状态。

    调用方必须已经完成数据核对与质量门禁；本函数只回答"在给定授权范围内，
    真实求解能给出哪些不同方案"。
    """
    from app.services.simple_packing.full_load import solve_full_load

    t0 = time.perf_counter()
    deadline = t0 + max(1.0, float(deadline_seconds))
    compositions = enumerate_compositions(constraint)
    base_options = dict(DEFAULT_SOLVE_OPTIONS)
    base_options.update(solve_options or {})
    base_options["shadow_enabled"] = False
    base_options.pop("shadow", None)

    candidates: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    seen_placement: dict[str, str] = {}
    duplicates: list[dict[str, Any]] = []

    for comp in compositions:
        remaining = deadline - time.perf_counter()
        if remaining <= 1.5:
            skipped.append({"codes": comp["codes"], "label": comp["label"],
                            "reason": "SEARCH_BUDGET_EXHAUSTED"})
            continue
        opts = dict(base_options)
        opts["time_budget_seconds"] = round(
            min(float(opts.get("time_budget_seconds") or 8.0),
                max(2.0, min(per_candidate_seconds, remaining))), 2)
        opts["alns_seconds"] = min(float(opts.get("alns_seconds") or 3.0),
                                   max(1.0, opts["time_budget_seconds"] / 2))
        t1 = time.perf_counter()
        # F-03: no pre-call estimate.  `truncated` is derived ONLY from the
        # solver's own allocation.search_report after the call returns.
        try:
            res = solve_full_load(
                packages, profile_id=profile_id, container_codes=comp["codes"],
                slots=slots, detected_company=detected_company,
                profile_confirmed=profile_confirmed, options=opts,
                rows=rows, db_profiles=db_profiles,
            )
        except Exception as exc:  # noqa: BLE001 - 单组合失败不得中断整批
            candidates.append({
                "candidate_id": None,
                "composition": {"codes": comp["codes"], "label": comp["label"],
                                "is_original": comp["is_original"],
                                "deviation_cost": comp["deviation_cost"]},
                "container_count": len(comp["codes"]),
                "placed": 0, "total": len(packages), "unplaced": len(packages),
                "completeness": 0.0, "validator_passed": False,
                "error": f"{type(exc).__name__}: {exc}",
                "failures": {"categories": [{"category": "UNIDENTIFIED",
                                             "label": CATEGORY_LABELS["UNIDENTIFIED"],
                                             "codes": [f"SOLVE_EXCEPTION:{type(exc).__name__}"]}],
                             "blocking_codes": [], "unplaced_codes": [],
                             "truncated": False, "budget_status": "UNKNOWN",
                             "skipped_by_budget": False},
                "truncated_by_budget": False,
                "budget_status": "UNKNOWN",
                "budget_source": "unavailable",
                "skipped_by_budget": False,
                "elapsed_seconds": round(time.perf_counter() - t1, 3),
                "volume_utilisation_pct": None, "container_volume_m3": None,
                "blocking_violations": 0,
                "per_bin": [], "unplaced_detail": [],
                "allocation_signature": None, "placement_signature": None,
            })
            continue
        elapsed = time.perf_counter() - t1
        if res.get("stopped"):
            candidates.append({
                "candidate_id": None,
                "composition": {"codes": comp["codes"], "label": comp["label"],
                                "is_original": comp["is_original"],
                                "deviation_cost": comp["deviation_cost"]},
                "container_count": len(comp["codes"]),
                "placed": 0, "total": len(packages), "unplaced": len(packages),
                "completeness": 0.0, "validator_passed": False,
                "stopped": True, "stop_reason": res.get("reason"),
                "warnings": res.get("warnings") or [],
                "failures": {"categories": [], "blocking_codes": [],
                             "unplaced_codes": [], "truncated": False,
                             "budget_status": "UNKNOWN", "skipped_by_budget": False},
                "truncated_by_budget": False,
                "budget_status": "UNKNOWN",
                "budget_source": "unavailable",
                "skipped_by_budget": False,
                "elapsed_seconds": round(elapsed, 3),
                "volume_utilisation_pct": None, "container_volume_m3": None,
                "blocking_violations": 0,
                "per_bin": [], "unplaced_detail": [],
                "allocation_signature": None, "placement_signature": None,
            })
            continue
        vol = _container_volume(comp["codes"], slots)
        truncated, budget_status = _budget_signal(res)
        cand = _summarise(res, composition=comp, elapsed=elapsed,
                          truncated=truncated, container_volume_m3=vol,
                          budget_status=budget_status)
        cand["candidate_id"] = f"MP-{len(candidates) + 1:02d}"
        # 原始组合的结果同时是"严格方案"，必须保留，即使被去重也不能删。
        sig = cand["placement_signature"]
        if sig in seen_placement and not comp["is_original"]:
            duplicates.append({"codes": comp["codes"], "label": comp["label"],
                               "duplicate_of": seen_placement[sig]})
            continue
        seen_placement.setdefault(sig, cand["candidate_id"])
        cand["payload"] = _candidate_payload(res)
        candidates.append(cand)

    # 评分与排序（原始组合不因排序被丢弃；它只是可能不是第一）
    for cand in candidates:
        if "completeness" in cand:
            cand["score"] = _score(cand)
    ranked = sorted(
        [c for c in candidates if "completeness" in c],
        key=lambda c: tuple((c.get("score") or {}).get("sort_key") or [9]))
    failed = [c for c in candidates if "completeness" not in c]

    for idx, cand in enumerate(ranked, 1):
        cand["rank"] = idx
    summary = _portfolio_summary(ranked, constraint)
    # F-03: report the three budget states separately; a candidate skipped for
    # deadline is NOT "truncated", and an absent search_report is NOT "false".
    budget_status_counts = {
        state: sum(1 for c in candidates if c.get("budget_status") == state)
        for state in ("COMPLETED", "TRUNCATED", "UNKNOWN")
    }
    truncated_candidate_ids = [c.get("candidate_id") for c in candidates
                               if c.get("truncated_by_budget")]

    return {
        "module": MODULE_ID,
        "module_version": MODULE_VERSION,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "constraint": constraint.to_dict(),
        "search": {
            "deadline_seconds": round(deadline_seconds, 2),
            "per_candidate_seconds": per_candidate_seconds,
            "solve_options": base_options,
            "compositions_planned": len(compositions),
            "compositions_evaluated": len([c for c in candidates if "completeness" in c]),
            "skipped_by_budget": skipped,
            "duplicates_removed": duplicates,
            "budget_exhausted": bool(skipped),
            "budget_status_counts": budget_status_counts,
            "truncated_candidate_ids": truncated_candidate_ids,
            "elapsed_seconds": round(time.perf_counter() - t0, 3),
        },
        "strict_candidate": next((c for c in ranked
                                  if c["composition"]["is_original"]), None),
        "candidates": ranked,
        "failed_candidates": failed,
        "summary": summary,
        "notes": [
            "每个候选都是一次独立的 solve_full_load 调用；合法性来自该次调用内的生产 Validator。",
            "候选不写正式 Plan，不覆盖 B+ 生产结果；只有用户显式选择后才进入工作台。",
            "FIXED 模式下 alternatives_allowed=False，strict_candidate 即唯一合法方案。",
            "去重按落位指纹；只换随机种子但摆法一致者被移除并记录在 duplicates_removed。",
            "truncated_by_budget 只取 solve 结果里的 allocation.search_report；"
            "deadline 前未启动的组合记为 skipped_by_budget，不冒充截断；"
            "search_report 缺失或异常/停止记为 UNKNOWN，不虚构 true/false。",
        ],
    }


def _portfolio_summary(ranked: list[dict], constraint: PlanConstraint) -> dict[str, Any]:
    strict = next((c for c in ranked if c["composition"]["is_original"]), None)
    # 两种"最好"必须分开：排序第一（硬约束优先）不等于装得最多。只给一个
    # "best" 会让 39/98 通过 Validator 的方案盖掉 98/98 但超重的方案，用户会
    # 以为系统推荐了明显更差的配置。
    best_ranking = ranked[0] if ranked else None
    best_by_placement = (max(ranked, key=lambda c: (c["placed"], -c["container_count"]))
                         if ranked else None)
    strict_complete = bool(strict and strict["total"] and strict["placed"] >= strict["total"])
    binding = _binding_bottleneck(ranked, constraint)
    return {
        "strict_complete": strict_complete,
        "strict_placed": (strict or {}).get("placed"),
        "strict_total": (strict or {}).get("total"),
        "strict_unplaced": (strict or {}).get("unplaced"),
        "strict_failure_categories": [
            c["category"] for c in ((strict or {}).get("failures") or {}).get("categories") or []
        ],
        "alternatives_allowed": constraint.mode != MODE_FIXED,
        "candidate_count": len(ranked),
        "validated_candidate_count": len([c for c in ranked if c.get("validator_passed")]),
        "complete_candidate_count": len([c for c in ranked
                                         if c["total"] and c["placed"] >= c["total"]]),
        # 件数装满 ≠ 可交付：40GP×2 把 98 件全塞进去但仍然超重。
        # 只有"装满且 Validator 无阻断"才算真正可用的完整方案。
        "complete_validated_candidate_count": len([
            c for c in ranked
            if c["total"] and c["placed"] >= c["total"] and c.get("validator_passed")]),
        "best_candidate_id": (best_ranking or {}).get("candidate_id"),
        "best_by_placement_id": (best_by_placement or {}).get("candidate_id"),
        "best_by_placement_placed": (best_by_placement or {}).get("placed"),
        "binding_bottleneck": binding,
        "recommendation": _recommendation(constraint, strict, best_ranking, ranked,
                                          best_by_placement, binding),
        "requires_user_confirmation": bool(
            best_ranking and strict
            and best_ranking["candidate_id"] != strict["candidate_id"]
            and constraint.mode != MODE_FIXED),
    }


#: 与柜量无关的阻断类别：加柜不会消除，必须按各自方向处理。
_COUNT_INDEPENDENT = {"WEIGHT_EVIDENCE", "TOP_LOAD", "RULE", "DATA",
                      "LAYERS", "WEIGHT_BALANCE", "SUPPORT"}


def _binding_bottleneck(ranked: list[dict],
                        constraint: PlanConstraint) -> dict[str, Any] | None:
    """判断"再加柜也解决不了"的瓶颈（只做统计，不猜因果）。

    只在能站得住时才给结论：
      * 与柜量无关的类别（重量依据/顶载/客户规则/数据/层数/偏载/支撑）——
        在几乎所有候选上重复出现即可判定；
      * ``WEIGHT_PAYLOAD``（载重）**与柜量有关**，只有在候选已触及授权柜量
        上限、仍然全部超重时才敢说"在本授权范围内加柜也无效"。否则只能说
        "当前授权上限内都超重"，不能断言加柜无解。
    """
    if not ranked:
        return None
    tally: dict[str, int] = {}
    for c in ranked:
        for cat in {x["category"] for x in (c.get("failures") or {}).get("categories") or []}:
            tally[cat] = tally.get(cat, 0) + 1
    if not tally:
        return None
    # 只考虑"可执行"的类别：SPACE_FLOOR / UNIDENTIFIED 这类往往是结果的
    # 表象，拿它去解释"加柜没用"会误导。按出现次数从高到低挑第一个可执行类别。
    actionable = {k: v for k, v in tally.items()
                  if k in _COUNT_INDEPENDENT or k == "WEIGHT_PAYLOAD"}
    if not actionable:
        return None
    cat, hits = max(actionable.items(), key=lambda kv: kv[1])
    if hits < max(2, len(ranked) - 1):
        return None
    counts = sorted({c["container_count"] for c in ranked})
    ceiling = int(constraint.max_count or len(constraint.fixed_codes))
    reached_ceiling = max(counts) >= ceiling
    if cat in ("UNIDENTIFIED", "SPACE_FLOOR", "SPACE_VOLUME", "GEOMETRY"):
        return None
    if cat in _COUNT_INDEPENDENT:
        message = (f"{CATEGORY_LABELS.get(cat, cat)} 在 {hits}/{len(ranked)} 个候选上重复出现，"
                   "且候选柜量并不相同——增加柜量不能消除该约束，"
                   "需按对应方向处理（重量依据 / 顶载凭证 / 客户规则）。")
    elif cat == "WEIGHT_PAYLOAD" and reached_ceiling:
        message = (f"柜体最大载重不足在 {hits}/{len(ranked)} 个候选上重复出现，"
                   f"且已触及授权柜量上限（{ceiling} 柜）——在本授权范围内加柜无效；"
                   "应先核实总毛重与单柜载重上限，再决定是否提高柜量授权。")
    elif cat == "WEIGHT_PAYLOAD":
        message = (f"柜体最大载重不足在 {hits}/{len(ranked)} 个候选上重复出现；"
                   f"当前授权柜量上限为 {ceiling} 柜，尚未穷尽更高柜量，"
                   "不能断言加柜无效。")
    else:
        return None
    return {
        "category": cat,
        "label": CATEGORY_LABELS.get(cat, cat),
        "appeared_in_candidates": hits,
        "candidate_count": len(ranked),
        "distinct_container_counts": counts,
        "authorised_max_count": ceiling,
        "reached_authorised_ceiling": reached_ceiling,
        "message": message,
    }


def _recommendation(constraint: PlanConstraint, strict: dict | None,
                    best: dict | None, ranked: list[dict],
                    best_by_placement: dict | None,
                    binding: dict[str, Any] | None) -> dict[str, Any]:
    if not ranked:
        return {"code": "NO_CANDIDATE",
                "message": "在授权范围内未产生任何可评估的候选方案。"}
    if constraint.mode == MODE_FIXED:
        if strict and strict["total"] and strict["placed"] >= strict["total"]:
            return {"code": "FIXED_OK",
                    "message": "用户指定配置在严格语义下已全部装入，不产生替代建议。"}
        return {"code": "FIXED_SHORT",
                "message": ("用户指定配置（严格语义）无法全部装入；系统不会自动加柜或换柜型。"
                            "如需替代组合，请显式切换为「优先配置」或「灵活配置」。")}
    if best and best["total"] and best["placed"] >= best["total"] and best.get("validator_passed"):
        if strict and strict["placed"] == best["placed"]:
            return {"code": "PREFERRED_UNCHANGED",
                    "message": "原配置已能满足，替代组合未带来更好结果。"}
        return {"code": "ALTERNATIVE_BETTER",
                "message": f"{best['composition']['label']} 可完整装入且通过生产 Validator；"
                           "应用前需用户确认。"}
    top = best_by_placement or best
    if top and top["placed"] > (strict or {}).get("placed", 0):
        gap = top["placed"] - (strict or {}).get("placed", 0)
        msg = (f"{top['composition']['label']} 比原配置多装 {gap} 件"
               f"（{top['placed']}/{top['total']}），但仍未装完。")
        if not top.get("validator_passed"):
            codes = "、".join((top.get("failures") or {}).get("blocking_codes") or []) or "未标注"
            msg += f" 该候选存在阻断项：{codes}，不能作为可交付方案。"
        if binding:
            msg += " " + binding["message"]
        return {"code": "ALTERNATIVE_PARTIAL", "message": msg}
    msg = "在授权范围内没有比原配置更好的可行组合；请检查数据与业务条件。"
    if binding:
        msg += " " + binding["message"]
    return {"code": "NO_IMPROVEMENT", "message": msg}
