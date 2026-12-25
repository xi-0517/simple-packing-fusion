"""客户规则解析（只读，不修改规则档案）。

把 profile.rules 的条件/动作与安全档 defaults 合并成每件的层数与相容约束。
遵循 customer_rules.py 的合并策略：min 取最严上界、max 取最严下界、exact must_agree。
本模块不导入 loading.customer_rules 以避免与基础模块隔离测试冲突；
只读取 JSON 数据本身，规则语义在此复刻最小必要子集。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any


@dataclass
class ParsedCargo:
    cargo_id: str
    source_ref: dict
    category: str
    length_mm: float
    width_mm: float
    height_mm: float
    weight_kg: float | None = None
    declared_top_load_kg: float | None = None
    remarks: str | None = None
    #: 品名（来自箱单 description/cargo_name）与颜色分组，仅用于排版偏好与
    #: 例外识别；绝不改写客户规则或 Solver 的物理约束。
    name: str | None = None
    color_group: str | None = None
    can_rotate: bool = True
    stackable: bool | None = None
    #: 箱单自己的易碎与堆层声明。 下游 CargoPackage 有这些字段，但在这条链路
    #: 上必须有人接住，否则客户规则没写层数时，箱单写了也等于没写。
    fragile: bool = False
    max_stack_layers: int | None = None
    min_stack_layers: int | None = None
    exact_stack_layers: int | None = None
    package_count_basis: str = "declared"
    issues: list[dict] = field(default_factory=list)

    @property
    def volume_m3(self) -> float:
        return self.length_mm * self.width_mm * self.height_mm / 1e9


_P_SALES_RE = re.compile(r"p\(双层\)", re.I)


def is_p_sales(remarks: Any) -> bool:
    text = re.sub(r"\s+", "", str(remarks or ""))
    text = text.replace("（", "(").replace("）", ")")
    return bool(_P_SALES_RE.search(text))


def cargo_name_of(cargo: ParsedCargo) -> str:
    """同名判定口径：箱单品名去首尾空白；缺失时退回物理件号，不猜测。"""
    return str(cargo.name or cargo.cargo_id).strip()


def category_of(cargo_id: str, group_prefixes: list[str] | None = None) -> str:
    """取最长匹配前缀；未匹配返回 UNKNOWN，不猜测。"""
    prefixes = sorted(group_prefixes or ["ZZ", "ZY", "XY", "JS", "LS", "DLLS", "LSS"],
                      key=len, reverse=True)
    for p in prefixes:
        if cargo_id.startswith(p):
            return p
    return "UNKNOWN"


def _rule_matches(rule: dict, cargo: ParsedCargo, category: str) -> bool:
    cond = rule.get("conditions") or {}
    if not cond:
        return True
    if "all" in cond:
        return all(_rule_matches({**rule, "conditions": x}, cargo, category)
                   for x in cond["all"])
    if "any" in cond:
        return any(_rule_matches({**rule, "conditions": x}, cargo, category)
                   for x in cond["any"])
    field_name = cond.get("field"); op = cond.get("op", "equals")
    value = cond.get("value")
    if field_name == "p_sales_exact_two_layers":
        actual = is_p_sales(cargo.remarks)
    elif field_name in ("case_id", "cargo_id"):
        actual = cargo.cargo_id
    elif field_name == "remarks":
        actual = cargo.remarks or ""
    else:
        return False
    if op == "equals":
        if isinstance(value, bool):
            return actual is value
        return str(actual) == str(value)
    if op == "starts_with":
        return str(actual).startswith(str(value))
    if op == "contains":
        return str(value) in str(actual)
    return False


def merge_layer_rules(cargo: ParsedCargo, compat: dict,
                      profile_rules: list[dict]) -> dict:
    """返回 {min_layers, max_layers, exact_layers, allowed_with, rule_ids, ...}。"""
    cat = cargo.category
    base = compat.get(cat) or {}
    min_layers = base.get("min_layers")
    max_layers = base.get("max_layers")
    exact = base.get("exact_layers")
    allowed = set(base.get("allowed_with") or [])
    rule_ids: list[str] = []

    for rule in sorted(profile_rules, key=lambda r: float(r.get("priority") or 0),
                       reverse=True):
        # 显式停用（仅例外预览的副本会置位）的规则不再贡献约束；原档案不动。
        if rule.get("enabled", True) is False:
            continue
        if not _rule_matches(rule, cargo, cat):
            continue
        rid = rule.get("rule_id")
        if rid:
            rule_ids.append(rid)
        for action in rule.get("actions") or []:
            name = action.get("action"); value = action.get("value")
            if name == "set_min_layers":
                min_layers = max(int(value), int(min_layers or 0))
            elif name == "set_max_layers":
                max_layers = min(int(value), int(max_layers or 1e9))
            elif name == "set_exact_layers":
                if exact is not None and int(exact) != int(value):
                    cargo.issues.append({"code": "EXACT_LAYERS_CONFLICT",
                                         "detail": f"{exact} vs {value}"})
                exact = int(value)
            elif name == "set_allowed_with":
                allowed &= set(value or [])
            elif name == "prohibit_stack":
                max_layers = 1
            elif name == "force_stack":
                min_layers = max(2, int(min_layers or 0))

    if is_p_sales(cargo.remarks):
        exact = 2
        min_layers = max(2, int(min_layers or 0))
        max_layers = 2 if max_layers is None else min(2, int(max_layers))

    return {
        "category": cat,
        "min_layers": min_layers,
        "max_layers": max_layers,
        "exact_layers": exact,
        "allowed_with": sorted(allowed),
        "rule_ids": sorted(set(rule_ids)),
        "four_layer_only_height_mm": base.get("four_layer_only_height_mm"),
    }
