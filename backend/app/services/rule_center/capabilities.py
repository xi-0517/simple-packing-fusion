"""Unified rule capability matrix for the V4.4 rule centre.

Four questions are answered separately for every rule effect:

* can the frontend configure it?
* can the Rule Compiler translate it into an authority input?
* can the current solver(s) execute it (existing 2D vs independent 3D)?
* can the authoritative Validator adjudicate it?

A rule is only marked ACTIVE when the compiler actually emits an authority
input and the execution conditions for its severity are complete.  Unsupported
or partial HARD rules stay REVIEW/UNSUPPORTED and are never shown as active.
"""
from __future__ import annotations

from typing import Any

from app.services.loading.customer_rules import ACTIONS, OPERATORS
from app.services.rule_compiler.capabilities import (
    ACTION_EFFECT, CAPABILITY_MATRIX, KNOWN_CONDITION_FIELDS,
    PARTIAL, SUPPORTED, UNKNOWN, UNSUPPORTED, VALIDATOR_ONLY,
)
from app.services.rule_center.preferences import PREF_EFFECTS, PREF_TAG_LABELS, RULE_BLOCKS

#: Rule Center block actions outside the legacy production customer_rules vocabulary.
#: They are PREFERENCE-only and compile to Hybrid candidate-scoring inputs.
PREFERENCE_BLOCK_ACTIONS = frozenset(
    b.action for b in RULE_BLOCKS if b.action not in ACTIONS
)

#: Effects the independent 3D solver prototype can honestly enforce.
SOLVER_3D_SUPPORT: dict[str, str] = {
    "container_bounds": SUPPORTED,
    "no_overlap": SUPPORTED,
    "door_clearance": SUPPORTED,
    "payload_limit": SUPPORTED,
    "hard_height_limit_mm": SUPPORTED,
    "preferred_height_mm": SUPPORTED,
    "min_support_ratio": SUPPORTED,
    "stack_compatibility": SUPPORTED,
    "group_prefixes": SUPPORTED,
    "max_stack_layers": PARTIAL,
    "min_stack_layers": PARTIAL,
    "exact_stack_layers": PARTIAL,
    "customer_specific_rules": PARTIAL,
    "top_load": PARTIAL,
    "max_stack_height_mm": PARTIAL,
    "allow_rotation": PARTIAL,
    "no_upside_down": UNSUPPORTED,
    "heavy_at_bottom": UNSUPPORTED,
    "color_group": UNSUPPORTED,
    "container_preference": UNSUPPORTED,
    "priority": UNSUPPORTED,
    "pair_with": UNSUPPORTED,
    "prohibit_cross_container_split": UNSUPPORTED,
    "set_warning": UNSUPPORTED,
    "require_manual_confirmation": UNSUPPORTED,
    "odd_group_mode": UNSUPPORTED,
    "exception_mode": UNSUPPORTED,
    "unknown_attribute_constraints": UNSUPPORTED,
    "unknown_action": UNSUPPORTED,
    # V5.2: executed by the Hybrid 3D candidate ranker (P2.5), NOT by validate().
    **{effect: SUPPORTED for effect in PREF_EFFECTS},
}

#: effect -> validator constraint / solver option keys that prove emission.
EFFECT_INPUT_KEYS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    # effect: (validator constraint keys, solver option keys)
    "hard_height_limit_mm": (("hard_height_limit_mm",), ()),
    "preferred_height_mm": (("preferred_height_mm",), ()),
    "max_stack_layers": (("stack_compatibility", "group_prefixes"), ()),
    "min_stack_layers": (("stack_compatibility", "group_prefixes"), ()),
    "exact_stack_layers": (("stack_compatibility", "group_prefixes", "enforce_exact_layers"), ()),
    "container_preference": ((), ("prefer_same_container_same_name",)),
    "color_group": ((), ("prefer_same_container_same_name",)),
    "priority": ((), ()),
    "stack_compatibility": (("stack_compatibility", "group_prefixes"), ()),
    **{effect: ((), ("preference_rules",)) for effect in PREF_EFFECTS},
}

#: Actions the structured frontend editor can configure.
FRONTEND_ACTIONS: dict[str, dict[str, Any]] = {
    "force_stack": {"value": "none", "label": "强制双层/多层"},
    "allow_stack": {"value": "none", "label": "允许堆叠"},
    "prohibit_stack": {"value": "none", "label": "禁止堆叠"},
    "set_max_layers": {"value": "number", "label": "设置最大层数"},
    "set_min_layers": {"value": "number", "label": "设置最小层数"},
    "set_exact_layers": {"value": "number", "label": "设置恰好层数"},
    "set_preferred_layers": {"value": "number", "label": "设置优选层数"},
    "set_preferred_height_mm": {"value": "number", "label": "设置优选高度(mm)"},
    "set_hard_height_limit_mm": {"value": "number", "label": "设置硬高度上限(mm)"},
    "set_allow_rotation": {"value": "boolean", "label": "设置可旋转"},
    "set_color_group": {"value": "text", "label": "设置颜色组"},
    "set_preferred_container_group": {"value": "text", "label": "设置优选柜组"},
    "set_container_preference": {"value": "text", "label": "设置箱型偏好"},
    "set_priority": {"value": "number", "label": "设置优先级"},
    "require_manual_confirmation": {"value": "none", "label": "要求人工确认"},
    "set_warning": {"value": "text", "label": "增加警告文本"},
    "prohibit_cross_container_split": {"value": "none", "label": "禁止跨柜拆分"},
    "set_pair_with": {"value": "text", "label": "要求配对货物"},
    "set_allowed_with": {"value": "list", "label": "允许与指定组同垛"},
    "set_prohibited_with": {"value": "list", "label": "禁止与指定组同垛"},
    "set_max_stack_height_mm": {"value": "number", "label": "设置最大垛高(mm)"},
    "set_min_support_ratio": {"value": "number", "label": "设置最小支撑比例"},
    "prefer_dense_packing": {"value": "none", "label": "密集排列（偏好）"},
    "prefer_heavy_at_bottom": {"value": "none", "label": "重物在下（偏好）"},
    "prefer_fragile_on_top": {"value": "none", "label": "易碎品在上（偏好）"},
    "prefer_group_together": {"value": "none", "label": "同组聚拢（偏好）"},
    "prefer_wall_hugging": {"value": "none", "label": "贴墙优先（偏好）"},
    "prefer_weight_balance": {"value": "none", "label": "偏载均衡（偏好）"},
    "prefer_low_handling": {"value": "none", "label": "少层易装卸（偏好）"},
}

# V6: pref_* actions that come from the generic tag library are all editable in
# the structured editor (value-less preference switches) — generated from the
# single ACTION_EFFECT / PREF_EFFECTS source so the two cannot drift apart.
FRONTEND_ACTIONS.update({
    name: {"value": "none", "label": f"{PREF_TAG_LABELS.get(effect, effect)}（偏好）"}
    for name, effect in ACTION_EFFECT.items()
    if effect in PREF_EFFECTS and name not in FRONTEND_ACTIONS
})

FRONTEND_FIELDS: list[dict[str, str]] = [
    {"value": "case_id", "label": "CASE No."},
    {"value": "cargo_id", "label": "货物编号"},
    {"value": "cargo_name", "label": "品名"},
    {"value": "description", "label": "描述"},
    {"value": "remarks", "label": "REMARKS"},
    {"value": "category", "label": "货物类别"},
    {"value": "supplier", "label": "供应商"},
    {"value": "color_group", "label": "颜色组"},
    {"value": "package_type", "label": "包装类型"},
    {"value": "length_mm", "label": "长度(mm)"},
    {"value": "width_mm", "label": "宽度(mm)"},
    {"value": "height_mm", "label": "高度(mm)"},
    {"value": "gross_weight_kg", "label": "毛重(kg)"},
    {"value": "net_weight_kg", "label": "净重(kg)"},
    {"value": "quantity", "label": "数量"},
    {"value": "package_count", "label": "包装件数"},
    {"value": "stackable", "label": "可堆码"},
    {"value": "fragile", "label": "易碎"},
    {"value": "max_stack_layers", "label": "最大堆码层数"},
    {"value": "min_stack_layers", "label": "最小堆码层数"},
    {"value": "exact_stack_layers", "label": "恰好堆码层数"},
    {"value": "declared_top_load_kg", "label": "允许顶载(kg)"},
    {"value": "p_sales_exact_two_layers", "label": "P（双层）精确双层"},
]

OPERATOR_OPTIONS: list[dict[str, str]] = [
    {"value": "equals", "label": "等于"},
    {"value": "not_equals", "label": "不等于"},
    {"value": "contains", "label": "包含"},
    {"value": "starts_with", "label": "前缀为"},
    {"value": "ends_with", "label": "后缀为"},
    {"value": "in", "label": "属于(逗号分隔)"},
    {"value": "not_in", "label": "不属于(逗号分隔)"},
    {"value": "greater_than", "label": "大于"},
    {"value": "greater_equal", "label": "大于等于"},
    {"value": "less_than", "label": "小于"},
    {"value": "less_equal", "label": "小于等于"},
    {"value": "is_empty", "label": "为空"},
    {"value": "is_not_empty", "label": "不为空"},
    {"value": "fill_color_equals", "label": "颜色等于"},
]


def action_capability(action: str) -> dict[str, Any]:
    name = str(action or "")
    effect = ACTION_EFFECT.get(name, "unknown_action")
    entry = CAPABILITY_MATRIX.get(effect) or {
        "solver_support": UNKNOWN,
        "validator_support": UNKNOWN,
        "notes": "未在封闭能力矩阵中登记的效果，按 UNKNOWN 处理。",
    }
    known = name in ACTIONS or name in PREFERENCE_BLOCK_ACTIONS
    configured = name in FRONTEND_ACTIONS and known
    return {
        "action": name,
        "effect": effect,
        "frontend_configurable": configured,
        "frontend_label": FRONTEND_ACTIONS.get(name, {}).get("label", name),
        "value_kind": FRONTEND_ACTIONS.get(name, {}).get("value", "text"),
        "compiler_supported": effect in CAPABILITY_MATRIX and known,
        "solver_2d_support": entry["solver_support"],
        "solver_3d_support": SOLVER_3D_SUPPORT.get(effect, UNKNOWN),
        "validator_support": entry["validator_support"],
        "notes": entry["notes"],
    }


def matrix_snapshot() -> dict[str, Any]:
    actions = {name: action_capability(name) for name in sorted(ACTIONS)}
    effects = {}
    for effect, entry in sorted(CAPABILITY_MATRIX.items()):
        effects[effect] = {
            "compiler_supported": True,
            "solver_2d_support": entry["solver_support"],
            "solver_3d_support": SOLVER_3D_SUPPORT.get(effect, UNKNOWN),
            "validator_support": entry["validator_support"],
            "notes": entry["notes"],
        }
    return {
        "capability_version": "v4.4-rule-capability-1",
        "verdicts": [SUPPORTED, PARTIAL, VALIDATOR_ONLY, UNSUPPORTED, UNKNOWN],
        "actions": actions,
        "effects": effects,
        "frontend": {
            "fields": FRONTEND_FIELDS,
            "operators": OPERATOR_OPTIONS,
            "actions": [
                {"value": name, **meta} for name, meta in FRONTEND_ACTIONS.items()
            ],
            "condition_groups": ["AND", "OR"],
            "severities": [
                {"value": "HARD", "label": "HARD 硬约束"},
                {"value": "SOFT", "label": "SOFT 软约束"},
                {"value": "PREFERENCE", "label": "优化偏好"},
            ],
            "fields_known": sorted(KNOWN_CONDITION_FIELDS),
            "operators_known": sorted(OPERATORS),
        },
        "policy": {
            "hard_requires": ["frontend_configurable", "compiler_emitted",
                              "solver_supported", "validator_supported"],
            "soft_or_preference_scope": "只能影响合法候选方案的选择，不能覆盖 HARD",
            "preference_execution_scope": (
                "pref_* 效果只进入 Hybrid 3D 候选评分（P2.5 层，位于 P0 合法性与 P1 装载件数之后）；"
                "正式 2D 求解器与 Validator 不消费该键，不得宣称 HARD 生效。"
            ),
            "unknown_fails_closed": True,
        },
    }
