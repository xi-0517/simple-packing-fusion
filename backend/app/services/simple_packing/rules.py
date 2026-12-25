"""Rule constants and status vocabulary for the simple packing module.

Every number here is either supplied by the business or is a *reporting* label.
No balance tolerance is defined: the module has no approved operating threshold,
so it reports offsets and refuses to call a load "balanced" on its own.
"""

from __future__ import annotations

MODULE_ID = "SIMPLE_PACKING"
RULE_VERSION = "simple-packing-2026-11-19"

#: 用户指定规则（2026-11-19）：
#: 上方全部货物累计重量，不得比下方承压货物自身重量多出 25 kg 以上。
#: 绝对重量差，不是百分比。
UPPER_LOAD_TOLERANCE_KG = 25.0

#: Floating point guard.  A difference of exactly 25.00 kg is allowed; 25.01 kg
#: must be refused, so the guard is tiny on purpose and never rounds the gap.
EPS = 1e-9

#: Candidate orderings tried when looking for a loading plan.  Each variant is a
#: deterministic sort of the whole stacks; the resulting plans are compared by
#: loaded package count first and balance second.
ORDER_VARIANTS = (
    "footprint_desc",
    "length_desc",
    "weight_desc",
    "height_desc",
    "fill_from_door",
)

# ---------------------------------------------------------------- status codes
#: The one-line verdict of the whole run.
STATUS_GEOMETRY_FEASIBLE = "GEOMETRY_FEASIBLE"
STATUS_CONDITIONAL = "CONDITIONAL"
STATUS_INFEASIBLE = "INFEASIBLE"

# --------------------------------------------------- Gate 1B safety assessment
#: A finer-grained, mutually exclusive safety verdict.  This is *additive*: the
#: legacy ``status.primary`` vocabulary above is kept unchanged for API clients.
#: Precedence (highest first): GEOMETRY_FAILED > HARD_RULE_FAILED > CONDITIONAL
#: > STATIC_RULES_PASS.  "static" means the static 25 kg / declared-top-load /
#: coverage checks pass; it says nothing about sea-fastening or packaging.
SAFETY_GEOMETRY_FAILED = "GEOMETRY_FAILED"
SAFETY_HARD_RULE_FAILED = "HARD_RULE_FAILED"
SAFETY_CONDITIONAL = "CONDITIONAL"
SAFETY_STATIC_PASS = "STATIC_RULES_PASS"

#: Fill verdict.
FILL_COMPLETE = "FILL_COMPLETE"
FILL_PARTIAL = "UNPLACED"

#: Balance verdict.  ``WEIGHT_BALANCED`` is only ever emitted when a container
#: profile carries an approved offset limit *and* the load is inside it.
BALANCE_OK = "WEIGHT_BALANCED"
BALANCE_THRESHOLD_UNSET = "BALANCE_THRESHOLD_UNSET"
BALANCE_IMBALANCED = "WEIGHT_IMBALANCED"
BALANCE_UNKNOWN_WEIGHT = "UNKNOWN_WEIGHT"

#: Stacking-weight verdict for the 25 kg rule.
STACK_LIMIT_OK = "STACKING_WEIGHT_LIMIT_OK"
STACK_LIMIT_BLOCKED = "STACKING_WEIGHT_LIMIT_BLOCKED"

# ---------------------------------------------------------------- reason codes
PACKAGE_REASONS = {
    "MISSING_DIMENSION": "缺少长/宽/高，无法参与精确三维排布",
    "MISSING_WEIGHT": "缺少可用重量（或重量单位不明），不参与配重与承压计算",
    "UNKNOWN_WEIGHT": "重量来源未标明毛重/净重，只能按不高于毛重的口径试排",
    "OVER_PAYLOAD": "装入后超过集装箱最大载重",
    "NO_SPACE": "柜内剩余空间放不下该货物的整垛外廓",
    "TOO_TALL": "货物高度超过本模块采用的可用高度上限（内高与门高取小）",
    "TOO_WIDE_FOR_DOOR": "货物外廓最小边超过门洞宽度，无法进门",
    "SINGLE_SUPPORT_ONLY": "需要两件以上下层共同承托，简易算法不按面积分摊，待人工确认",
}

# ---------------------------------------------------------------- evidence
SUPPORT_EVIDENCE_DECLARED = "declared_stackable"
SUPPORT_EVIDENCE_DIMENSION = "dimension_only"
SUPPORT_EVIDENCE_NONE = "none"
