"""V4 Phase B5 — the nine-way unplaced-reason taxonomy (A..I).

The solver used to report almost everything as ``NO_SPACE``.  That single label
conflates "geometrically impossible", "customer rule forbade it", "support was
insufficient", "the search never found a spot", "the budget ran out" and "the
Validator rejected it".  An operator cannot act on "NO_SPACE", and an engineer
cannot tell an algorithm defect from a data defect.

This module is an *additive* classification layer.  It never changes which
cargo was placed — it only maps a solver reason plus the surrounding context
onto the nine defensible categories and states whether the decision can be
adjusted or retried.  The legacy ``reason`` code stays on the API verbatim.

FINAL-POLISH CLOSEOUT V1.0 / F-02
---------------------------------
This module is now the SINGLE AUTHORITY for unplaced-reason classification.
``multi_plan._categorise_unplaced`` and ``annotate`` (used by the engineering
PDF) both resolve through :func:`resolve_reason`, so the same machine code can
no longer be "customer rule" in one outlet and "unidentified" in another.
The A..I taxonomy stays the canonical output; a ``multi_plan_category`` alias
is carried alongside so the multi-plan outlet keeps its existing labels.
Legacy fields (``reason``, ``message``, ``reason_category``, ``retryable`` …)
are preserved verbatim — new fields are additive only.
"""
from __future__ import annotations

from typing import Any

# The nine categories, with the code emitted on each unplaced entry.
A_GEOMETRY = "A_GEOMETRY_IMPOSSIBLE"
B_FRAGMENT = "B_SPACE_FRAGMENTATION"
C_FLOOR_CAVITY = "C_FLOOR_OR_CAVITY_MISMATCH"
D_CUSTOMER_RULE = "D_CUSTOMER_RULE_BLOCKED"
E_SUPPORT_LOAD = "E_SUPPORT_OR_LOAD_BLOCKED"
F_SEARCH_MISS = "F_SEARCH_FOUND_NO_POSITION"
G_BUDGET = "G_SEARCH_BUDGET_EXHAUSTED"
H_DATA = "H_DATA_INCOMPLETE"
I_VALIDATOR = "I_VALIDATOR_REJECTED"

#: F-02: honest "unknown" bucket.  Never guessed from fuzzy Chinese text.
UNIDENTIFIED = "UNIDENTIFIED"

CATEGORY_LABELS: dict[str, str] = {
    A_GEOMETRY: "货物几何尺寸确实无法放入（柜体/门洞/高度）",
    B_FRAGMENT: "柜内空间碎片导致当前方案放不下（存在理论空间但不连续）",
    C_FLOOR_CAVITY: "地坪面积或连续空腔与该货物尺寸不匹配",
    D_CUSTOMER_RULE: "客户规则阻止放置",
    E_SUPPORT_LOAD: "支撑条件或承重限制阻止放置",
    F_SEARCH_MISS: "求解器未找到可行位置（不等于几何上不可能）",
    G_BUDGET: "搜索预算耗尽（未穷尽搜索）",
    H_DATA: "货物数据不完整或不合法（缺尺寸/重量/单位）",
    I_VALIDATOR: "最终生产 Validator 阻断",
    UNIDENTIFIED: "原因未识别（保留原值，不猜测）",
}

#: V5.6 / A2 — evidence-based, non-definitive handling advice.  Never names a
#: specific blocking cargo or claims a cause that was not measured.
CATEGORY_SUGGESTION: dict[str, str] = {
    A_GEOMETRY: "核对柜型/门洞净高与货物实测尺寸；可能需要换柜型或拆包。",
    B_FRAGMENT: "可能是排样顺序造成的空间碎片；可尝试调整排列方式或多柜授权，需人工复核。",
    C_FLOOR_CAVITY: "地坪连续空腔与该货物尺寸不匹配；可调整货盘组合或换柜型。",
    D_CUSTOMER_RULE: "核对客户规则版本与生效状态；需业务确认是否调整授权。",
    E_SUPPORT_LOAD: "核对下层支撑与顶载/承重证据；缺少证据时不得人工放行。",
    F_SEARCH_MISS: "求解器未找到可行位置，不等于几何上不可能；需要人工检查或调整搜索策略。",
    G_BUDGET: "搜索预算耗尽且未穷尽搜索；可申请更高预算后重试。",
    H_DATA: "补齐尺寸、重量、单位与堆码/顶载证据后重新解析，勿自动补造数据。",
    I_VALIDATOR: "以生产 Validator 返回的硬错误码为准逐项核对，勿放宽验证标准。",
    UNIDENTIFIED: "原因未识别，需要人工检查原始求解原因与上下文，禁止猜测具体阻塞货物。",
}

# Stage in which each category was decided — useful for routing the fix.
CATEGORY_STAGE: dict[str, str] = {
    A_GEOMETRY: "input_geometry",
    B_FRAGMENT: "space_search",
    C_FLOOR_CAVITY: "space_search",
    D_CUSTOMER_RULE: "customer_rule",
    E_SUPPORT_LOAD: "physics",
    F_SEARCH_MISS: "space_search",
    G_BUDGET: "search_budget",
    H_DATA: "input_validation",
    I_VALIDATOR: "validator",
    UNIDENTIFIED: "unknown",
}

# Legacy solver reason -> category.  Only reasons whose meaning is unambiguous
# are mapped here; NO_SPACE is deliberately left to the context-aware helper
# because it may be fragmentation, cavity mismatch or a plain search miss.
_REASON_MAP: dict[str, str] = {
    "TOO_TALL": A_GEOMETRY,
    "TOO_WIDE_FOR_DOOR": A_GEOMETRY,
    "MISSING_DIMENSION": H_DATA,
    "MISSING_WEIGHT": H_DATA,
    "UNKNOWN_WEIGHT": H_DATA,
    "OVER_PAYLOAD": E_SUPPORT_LOAD,
    "SINGLE_SUPPORT_ONLY": E_SUPPORT_LOAD,
    "NO_POSITION": F_SEARCH_MISS,
    "SOLVER_NO_POSITION": F_SEARCH_MISS,
    "BUDGET_EXHAUSTED": G_BUDGET,
    "CUSTOMER_RULE_BLOCKED": D_CUSTOMER_RULE,
    "VALIDATOR_REJECTED": I_VALIDATOR,
}

#: Default multi_plan category for each A..I category.  Specific machine codes
#: override this (e.g. layer codes stay ``LAYERS`` rather than generic ``RULE``).
AI_TO_MP: dict[str, str] = {
    A_GEOMETRY: "GEOMETRY",
    B_FRAGMENT: "SPACE_FLOOR",
    C_FLOOR_CAVITY: "SPACE_FLOOR",
    D_CUSTOMER_RULE: "RULE",
    E_SUPPORT_LOAD: "SUPPORT",
    F_SEARCH_MISS: "SEARCH_MISS",
    G_BUDGET: "SEARCH_BUDGET",
    H_DATA: "DATA",
    I_VALIDATOR: "RULE",
    UNIDENTIFIED: "UNIDENTIFIED",
}

#: SINGLE AUTHORITY: stable machine code -> (A..I category, multi_plan category,
#: Chinese label, evidence source).  This table is the one place where a code
#: acquires its meaning; both the multi-plan outlet and the PDF outlet read it.
_UNIFIED_CODE_MAP: dict[str, tuple[str, str, str, str]] = {
    # --- 客户规则 / 层数 ---------------------------------------------------
    "PACKAGE_PAIR_NOT_FOUND": (D_CUSTOMER_RULE, "LAYERS", "要求配对层数但找不到合法配对件", "validator"),
    "EXACT_LAYERS_UNMET": (D_CUSTOMER_RULE, "LAYERS", "精确层数规则未满足", "validator"),
    "MIN_LAYERS_UNMET": (D_CUSTOMER_RULE, "LAYERS", "最少层数规则未满足", "validator"),
    "CUSTOMER_LAYER_LIMIT_EXCEEDED": (D_CUSTOMER_RULE, "LAYERS", "超出客户层数上限", "validator"),
    "CUSTOMER_EXACT_LAYERS_VIOLATED": (D_CUSTOMER_RULE, "LAYERS", "不符合客户精确层数规则", "validator"),
    "CUSTOMER_MIN_LAYERS_VIOLATED": (D_CUSTOMER_RULE, "LAYERS", "低于客户最少层数", "validator"),
    "P_SALES_LAYER_REQUIREMENT_VIOLATED": (D_CUSTOMER_RULE, "LAYERS", "P（双层）双层要求未满足", "validator"),
    "CUSTOMER_RULE_BLOCKED": (D_CUSTOMER_RULE, "RULE", "客户规则阻止放置", "validator"),
    "ORIENTATION_MISMATCH": (D_CUSTOMER_RULE, "RULE", "朝向不符合要求", "validator"),
    "ROTATION_NOT_ALLOWED": (D_CUSTOMER_RULE, "RULE", "不允许旋转", "validator"),
    "SAME_SIZE_ONLY_VIOLATED": (D_CUSTOMER_RULE, "RULE", "同规格混装违规", "validator"),
    "RESERVE_VIOLATION": (D_CUSTOMER_RULE, "RULE", "预留区被占用", "validator"),
    # --- 数据问题 ---------------------------------------------------------
    "MISSING_DIMENSION": (H_DATA, "DATA", "缺少尺寸", "validator"),
    "MISSING_PLACEMENT": (H_DATA, "DATA", "货物无落位记录", "validator"),
    "UNKNOWN_PLACEMENT": (H_DATA, "DATA", "落位记录不可识别", "validator"),
    "DUPLICATE_PLACEMENT": (H_DATA, "DATA", "同一货物重复落位", "validator"),
    "MISSING_MASS": (H_DATA, "WEIGHT_EVIDENCE", "缺少重量数据", "validator"),
    "NO_KNOWN_MASS": (H_DATA, "WEIGHT_EVIDENCE", "无任何可用重量", "validator"),
    "MISSING_WEIGHT": (H_DATA, "WEIGHT_EVIDENCE", "缺少毛重", "solver"),
    "UNKNOWN_WEIGHT": (H_DATA, "WEIGHT_EVIDENCE", "重量未知", "solver"),
    "NET_ONLY_WEIGHT": (H_DATA, "WEIGHT_EVIDENCE", "只有净重，不可作承重依据", "validator"),
    "ESTIMATED_WEIGHT": (H_DATA, "WEIGHT_EVIDENCE", "重量为估算值", "validator"),
    # --- 几何约束 ---------------------------------------------------------
    "HEIGHT_OVERFLOW": (A_GEOMETRY, "GEOMETRY", "货物高度超出柜内净高", "validator"),
    "LENGTH_OVERFLOW": (A_GEOMETRY, "GEOMETRY", "货物长度超出柜内净长", "validator"),
    "OVERLAP": (A_GEOMETRY, "GEOMETRY", "落位相互重叠", "validator"),
    "TOO_TALL": (A_GEOMETRY, "GEOMETRY", "货物过高", "solver"),
    "DOOR_WIDTH_EXCEEDED": (A_GEOMETRY, "DOOR_LIMIT", "货物宽度无法通过柜门", "validator"),
    "DOOR_HEIGHT_EXCEEDED": (A_GEOMETRY, "DOOR_LIMIT", "货物高度无法通过柜门", "validator"),
    "TOO_WIDE_FOR_DOOR": (A_GEOMETRY, "DOOR_LIMIT", "货物宽度无法通过柜门", "solver"),
    # --- 支撑 / 承重 -------------------------------------------------------
    "INSUFFICIENT_SUPPORT": (E_SUPPORT_LOAD, "SUPPORT", "支撑面积不足", "validator"),
    "SUPPORT_GAP": (E_SUPPORT_LOAD, "SUPPORT", "支撑间隙异常", "validator"),
    "SUPPORT_HEIGHT_MISMATCH": (E_SUPPORT_LOAD, "SUPPORT", "支撑面高度不一致", "validator"),
    "FLOATING_PACKAGE": (E_SUPPORT_LOAD, "SUPPORT", "货物悬空", "validator"),
    "STACK_HEIGHT_LIMIT_EXCEEDED": (E_SUPPORT_LOAD, "SUPPORT", "堆码高度超限", "validator"),
    "SINGLE_SUPPORT_ONLY": (E_SUPPORT_LOAD, "SUPPORT", "只有单点支撑", "solver"),
    "TOP_LOAD_EXCEEDED": (E_SUPPORT_LOAD, "TOP_LOAD", "顶面承压超限", "validator"),
    "TOP_LOAD_UNVERIFIED": (E_SUPPORT_LOAD, "TOP_LOAD", "顶面承压无书面证据", "validator"),
    "PAYLOAD_EXCEEDED": (E_SUPPORT_LOAD, "WEIGHT_PAYLOAD", "超出柜体最大载重", "validator"),
    "FLOOR_LOAD_EXCEEDED": (E_SUPPORT_LOAD, "WEIGHT_FLOOR", "地坪载荷超限", "validator"),
    "LOCAL_FLOOR_LOAD_EXCEEDED": (E_SUPPORT_LOAD, "WEIGHT_FLOOR", "局部地坪载荷超限", "validator"),
    "OVER_PAYLOAD": (E_SUPPORT_LOAD, "WEIGHT_PAYLOAD", "超出柜体最大载重", "solver"),
    "CG_HEIGHT_LIMIT_EXCEEDED": (E_SUPPORT_LOAD, "WEIGHT_BALANCE", "重心高度超限", "validator"),
    "CG_X_LIMIT_EXCEEDED": (E_SUPPORT_LOAD, "WEIGHT_BALANCE", "前后偏载超限", "validator"),
    "CG_Y_LIMIT_EXCEEDED": (E_SUPPORT_LOAD, "WEIGHT_BALANCE", "左右偏载超限", "validator"),
    "CENTER_OF_MASS_UNSUPPORTED": (E_SUPPORT_LOAD, "WEIGHT_BALANCE", "重心无支撑依据", "validator"),
    # --- 真实搜索未找到位置 -------------------------------------------------
    "NO_POSITION": (F_SEARCH_MISS, "SEARCH_MISS", "求解器未找到可行位置", "solver"),
    "SOLVER_NO_POSITION": (F_SEARCH_MISS, "SEARCH_MISS", "求解器未找到可行位置", "solver"),
    "NO_SPACE": (F_SEARCH_MISS, "SEARCH_MISS", "未找到可行位置", "solver"),
    # --- 预算 --------------------------------------------------------------
    "BUDGET_EXHAUSTED": (G_BUDGET, "SEARCH_BUDGET", "搜索预算耗尽", "solver"),
    "SEARCH_BUDGET_EXHAUSTED": (G_BUDGET, "SEARCH_BUDGET", "搜索预算耗尽（未穷尽）", "multi_plan"),
    "VALIDATOR_REJECTED": (I_VALIDATOR, "RULE", "最终生产 Validator 阻断", "validator"),
}

#: 受控文本规则：仅用于确实没有机器码的 solver/n_layer 兜底文案。
#: 每条 = (关键词组, A..I 类别, multi_plan 类别, 说明, source, 稳定虚拟码)。
#: 每一条都必须注明源头，禁止用模糊匹配掩盖未知原因。
_UNIFIED_TEXT_RULES: list[tuple[tuple[str, ...], str, str, str, str, str]] = [
    (("找不到不重叠的位置", "找不到不重叠位置", "未找到不重叠位置"),
     F_SEARCH_MISS, "SEARCH_MISS", "求解器在允许旋转后仍未找到不重叠位置", "solver",
     "SOLVER_NO_OVERLAP_POSITION"),
    (("底层空间不足", "底层空间", "地面空间不足"),
     C_FLOOR_CAVITY, "SPACE_FLOOR", "底层/地坪空间不足，未能放置", "n_layer",
     "NLAYER_FLOOR_SPACE_INSUFFICIENT"),
    (("高度超过箱体", "高度超过柜", "超出箱体", "超出柜内", "超出内尺寸", "高过柜顶"),
     A_GEOMETRY, "GEOMETRY", "货物高度或尺寸超出柜内净空", "n_layer",
     "GEOMETRY_OVERFLOW"),
    (("柜门", "门洞"),
     A_GEOMETRY, "DOOR_LIMIT", "货物无法通过柜门", "solver",
     "DOOR_LIMIT_TEXT"),
    (("缺少尺寸", "缺少毛重", "没有毛重", "缺少重量"),
     H_DATA, "DATA", "货物数据不完整", "solver",
     "DATA_INCOMPLETE_TEXT"),
    (("支撑条件", "堆码许可", "未确认可堆码", "顶载荷"),
     E_SUPPORT_LOAD, "SUPPORT", "支撑/堆码条件不成立", "solver",
     "SUPPORT_BLOCKED_TEXT"),
]

#: 没有机器码、也没有受控文本命中时的既有口径。裸 NO_SPACE 在 V4 B5 中
#: 明确定义为"搜索未找到位置"，不是"未知"；这里保持该契约不破坏老调用方。
_NO_CODE_SEARCH_MISS = {"", "NO_SPACE", "SOLVER_NO_POSITION", "NONE", "UNKNOWN"}


def _flag_category(**flags: Any) -> str | None:
    """Context flags in the documented precedence order (shared by both APIs)."""
    if flags.get("validator_rejected"):
        return I_VALIDATOR
    if flags.get("data_incomplete"):
        return H_DATA
    if flags.get("customer_rule_blocked"):
        return D_CUSTOMER_RULE
    if flags.get("geometry_impossible"):
        return A_GEOMETRY
    if flags.get("support_or_load_blocked"):
        return E_SUPPORT_LOAD
    if flags.get("search_budget_exhausted"):
        return G_BUDGET
    if flags.get("floor_or_cavity_mismatch"):
        return C_FLOOR_CAVITY
    if flags.get("fragmentation"):
        return B_FRAGMENT
    return None


def classify(reason: str | None,
             *, geometry_impossible: bool = False,
             fragmentation: bool = False,
             floor_or_cavity_mismatch: bool = False,
             customer_rule_blocked: bool = False,
             support_or_load_blocked: bool = False,
             search_budget_exhausted: bool = False,
             validator_rejected: bool = False,
             data_incomplete: bool = False) -> str:
    """Map one legacy solver reason + context flags onto exactly one A..I category.

    Kept unchanged for backward compatibility (see ``test_v4_b5_unplaced_reasons``).
    New callers should use :func:`resolve_reason` so the machine code is the
    primary signal and the category is identical in every outlet.
    """
    flagged = _flag_category(
        geometry_impossible=geometry_impossible,
        fragmentation=fragmentation,
        floor_or_cavity_mismatch=floor_or_cavity_mismatch,
        customer_rule_blocked=customer_rule_blocked,
        support_or_load_blocked=support_or_load_blocked,
        search_budget_exhausted=search_budget_exhausted,
        validator_rejected=validator_rejected,
        data_incomplete=data_incomplete,
    )
    if flagged:
        return flagged
    code = str(reason or "").strip()
    if code in _REASON_MAP:
        return _REASON_MAP[code]
    # NO_SPACE and any unknown code: honest "no position found", never a claim
    # about physical impossibility.
    return F_SEARCH_MISS


def _result(code: str | None, category: str, mp_category: str, label: str,
            source: str, reason: Any) -> dict[str, Any]:
    return {
        "code": code,
        "category": category,
        "multi_plan_category": mp_category,
        "label": label,
        "source": source,
        "reason": reason,
        # legacy aliases — same value, kept so no outlet breaks
        "reason_category": category,
        "reason_category_label": CATEGORY_LABELS[category],
        "reason_stage": CATEGORY_STAGE[category],
        "suggestion": CATEGORY_SUGGESTION[category],
    }


def _unknown(token: str | None, source: str, reason: Any) -> dict[str, Any]:
    return _result(token or None, UNIDENTIFIED, "UNIDENTIFIED",
                   CATEGORY_LABELS[UNIDENTIFIED], source, reason)


def resolve_reason(code: Any = None, reason: Any = None, **flags: Any) -> dict[str, Any]:
    """SINGLE AUTHORITY — resolve one unplaced entry to a stable category.

    Resolution order (deliberate — never fuzzy-guess an unknown cause):
      1. explicit context flags measured by the caller;
      2. stable machine code via :data:`_UNIFIED_CODE_MAP` (virtual codes fall
         back to the legacy ``_REASON_MAP``);
      3. controlled text rules for solver/n_layer fallbacks that truly have no
         code (each rule names its source and emits a stable virtual code);
      4. bare ``NO_SPACE``/empty keeps the V4 B5 "search miss" meaning;
      5. anything else -> ``UNIDENTIFIED`` with the original value preserved.
    """
    key = str(code or "").strip().upper()
    text = str(reason or "").strip()

    flagged = _flag_category(**flags)
    if flagged:
        return _result(key or None, flagged, AI_TO_MP[flagged],
                       CATEGORY_LABELS[flagged], "context", reason)

    if key:
        hit = _UNIFIED_CODE_MAP.get(key)
        if hit:
            category, mp, label, source = hit
            return _result(key, category, mp, label, source, reason)
        legacy = _REASON_MAP.get(key)
        if legacy:
            return _result(key, legacy, AI_TO_MP[legacy],
                           CATEGORY_LABELS[legacy], "legacy_code", reason)
        return _unknown(key, "validator", reason)

    if text:
        upper = text.upper()
        # A machine code may arrive in the `reason` field (legacy callers /
        # PDF snapshots without a separate `code`).  Exact code match must
        # precede the controlled text rules — never fuzzy-match a known code.
        exact = _UNIFIED_CODE_MAP.get(upper)
        if exact:
            category, mp, label, source = exact
            return _result(upper, category, mp, label, source, reason)
        for keywords, category, mp, label, source, virtual_code in _UNIFIED_TEXT_RULES:
            if any(k in text for k in keywords):
                return _result(virtual_code, category, mp, label, source, reason)
        if upper in _REASON_MAP:
            category = _REASON_MAP[upper]
            return _result(upper, category, AI_TO_MP[category],
                           CATEGORY_LABELS[category], "solver", reason)
        if upper in _NO_CODE_SEARCH_MISS:
            return _result(text.upper() or None, F_SEARCH_MISS,
                           AI_TO_MP[F_SEARCH_MISS], CATEGORY_LABELS[F_SEARCH_MISS],
                           "solver", reason)
        return _unknown(text[:120], "text", reason)

    return _result(None, F_SEARCH_MISS, AI_TO_MP[F_SEARCH_MISS],
                   CATEGORY_LABELS[F_SEARCH_MISS], "solver", reason)


def classify_unplaced(code: Any = None, reason: Any = None, **flags: Any) -> str:
    """A..I category from the single authority (code first, text only as fallback)."""
    return resolve_reason(code, reason, **flags)["category"]


def annotate(entry: dict[str, Any], **context: Any) -> dict[str, Any]:
    """Add unified classification fields to one unplaced entry.

    The original ``reason``/``message`` fields are preserved verbatim; this is
    an augmentation, not a rewrite, so existing clients keep working.  F-02
    adds ``code``, ``category``, ``multi_plan_category`` and ``source`` while
    keeping ``reason_category``/``retryable``/``adjustable`` unchanged.
    """
    out = dict(entry)
    resolved = resolve_reason(entry.get("code"), entry.get("reason"), **context)
    category = resolved["category"]
    out["code"] = entry.get("code") or resolved["code"]
    out["category"] = category
    out["multi_plan_category"] = resolved["multi_plan_category"]
    out["source"] = resolved["source"]
    out["reason_category"] = category
    out["reason_category_label"] = CATEGORY_LABELS[category]
    out["reason_stage"] = CATEGORY_STAGE[category]
    # V5.6 / A2: expose the evidence-based, non-definitive handling advice on
    # the single classification path too.  Additive only; original reason and
    # message are never rewritten.
    out["suggestion"] = CATEGORY_SUGGESTION[category]
    # Whether the operator can do something about it without changing the
    # customer's goods: geometry/data need source change, rules need approval,
    # search/fragmentation/cavity can be retried or manually placed.
    out["retryable"] = category in {
        B_FRAGMENT, C_FLOOR_CAVITY, F_SEARCH_MISS, G_BUDGET,
    }
    out["adjustable"] = category in {
        D_CUSTOMER_RULE, E_SUPPORT_LOAD, I_VALIDATOR,
    }
    return out
