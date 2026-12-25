"""Rule Center V2 — domain taxonomy, severity and baseline rule catalog.

The catalog is deliberately explicit about implementation status: a rule being
listed here does NOT mean the solver/validator can enforce it.  Only
``implementation_status == "IMPLEMENTED"`` rules are seeded as APPROVED and
fire during evaluation; others stay PROPOSED / CATALOG_ONLY until their
evidence and enforcement path exist.

References are generic public-domain frameworks (CTU Code, ISO packaging and
stacking practice, trade loading conventions) and are NOT copied from any
third-party software.  Any rule not backed by a verified source remains a
candidate, never a silent HARD constraint.
"""
from __future__ import annotations

RULE_DOMAINS: tuple[str, ...] = (
    "cargo_properties",
    "stacking_load_bearing",
    "weight_balance",
    "spatial_geometry",
    "loading_operations",
    "customer_expert_knowledge",
)

DOMAIN_LABELS: dict[str, str] = {
    "cargo_properties": "货物属性",
    "stacking_load_bearing": "堆码与承载",
    "weight_balance": "重量与重心",
    "spatial_geometry": "空间与几何",
    "loading_operations": "装卸作业",
    "customer_expert_knowledge": "客户与经验知识",
}

SEVERITIES: tuple[str, ...] = ("HARD", "CONDITIONAL", "SOFT", "ADVISORY")
SEVERITY_RANK = {name: i for i, name in enumerate(SEVERITIES)}

STATUSES: tuple[str, ...] = ("DRAFT", "PROPOSED", "VALIDATED", "APPROVED", "DEPRECATED")
ALLOWED_TRANSITIONS: dict[str, tuple[str, ...]] = {
    "DRAFT": ("PROPOSED", "DEPRECATED"),
    "PROPOSED": ("VALIDATED", "DRAFT", "DEPRECATED"),
    "VALIDATED": ("APPROVED", "PROPOSED", "DEPRECATED"),
    "APPROVED": ("DEPRECATED",),
    "DEPRECATED": (),
}

SOURCE_TYPES: tuple[str, ...] = (
    "REGULATION", "STANDARD", "INDUSTRY_PRACTICE", "CUSTOMER", "EXPERT",
    "CASE_EVIDENCE", "INTERNAL_SPEC", "UNSPECIFIED",
)

IMPLEMENTATION_STATUSES: tuple[str, ...] = (
    "IMPLEMENTED",        # enforced in solver/validator via existing paths
    "PARTIAL",            # some enforcement exists; gaps are documented
    "CATALOG_ONLY",       # catalogued knowledge; not enforced yet
)


def _rule(
    rule_id: str,
    rule_name: str,
    domain: str,
    severity: str,
    implementation_status: str,
    effect_key: str,
    effect_value,
    message: str,
    *,
    applicability: dict | None = None,
    preconditions: list | None = None,
    parameters: dict | None = None,
    source_type: str = "STANDARD",
    source_reference: str = "",
    evidence: list | None = None,
    forbidden_when: list | None = None,
    objective_direction: str | None = None,
    objective_weight: float | None = None,
    override_policy: dict | None = None,
) -> dict:
    definition: dict = {
        "effect_key": effect_key,
        "effect_value": effect_value,
        "message": message,
    }
    if forbidden_when:
        definition["forbidden_when"] = forbidden_when
    if objective_direction:
        definition["objective_direction"] = objective_direction
    if objective_weight is not None:
        definition["objective_weight"] = objective_weight
    return {
        "rule_id": rule_id,
        "rule_name": rule_name,
        "rule_domain": domain,
        "severity": severity,
        "implementation_status": implementation_status,
        # Only implemented + verified baseline rules start APPROVED.  Catalog-only
        # knowledge is PROPOSED so evaluation never pretends it is enforced.
        "status": "APPROVED" if implementation_status == "IMPLEMENTED" else "PROPOSED",
        "approval_status": "APPROVED" if implementation_status == "IMPLEMENTED" else "PENDING_REVIEW",
        "applicability": applicability or {},
        "preconditions": preconditions or [],
        "parameters": parameters or {},
        "definition": definition,
        "source_type": source_type,
        "source_reference": source_reference,
        "evidence": evidence or [],
        "jurisdiction": None,
        "customer_scope": None,
        "override_policy": override_policy or {
            "hard_cannot_be_overridden": True,
            "customer_may_tighten": True,
            "customer_may_relax": False,
        },
    }


def baseline_catalog() -> list[dict]:
    """First-batch catalog (six domains, ~30 rules)."""
    return [
        # ------------------------------------------------------------------ cargo
        _rule(
            "RC2-CARGO-001", "不允许旋转", "cargo_properties", "HARD", "IMPLEMENTED",
            "rotation.allowed", False,
            "货物声明不可旋转：只能按申报朝向放置",
            applicability={"cargo_fields": [{"field": "can_rotate_90", "op": "eq", "value": False}]},
            source_reference="包装运输标志（运输包装指示标志：不得翻转/旋转）",
            evidence=[{"type": "STANDARD", "ref": "GB/T 191 包装储运图示标志"}],
        ),
        _rule(
            "RC2-CARGO-002", "不允许侧放（仅允许正立）", "cargo_properties", "HARD", "IMPLEMENTED",
            "orientation.upright_only", True,
            "货物仅允许正立放置，禁止侧放或倒置",
            applicability={"cargo_fields": [{"field": "upright_only", "op": "eq", "value": True}]},
            source_reference="包装储运图示标志（向上）",
            evidence=[{"type": "STANDARD", "ref": "GB/T 191 包装储运图示标志"}],
        ),
        _rule(
            "RC2-CARGO-003", "指定朝向", "cargo_properties", "CONDITIONAL", "CATALOG_ONLY",
            "orientation.required", None,
            "客户指定朝向时需核对实际摆放方向",
            applicability={"cargo_fields": [{"field": "required_orientation", "op": "exists"}]},
            source_type="CUSTOMER",
            source_reference="客户装箱要求（需逐票确认）",
        ),
        _rule(
            "RC2-CARGO-004", "易碎货物禁止在其上方堆码", "cargo_properties", "CONDITIONAL", "IMPLEMENTED",
            "stacking.top_allowed", False,
            "易碎货物上方默认不得压载；如确需堆码须有经确认的例外/隔板证据",
            applicability={"cargo_fields": [{"field": "fragile", "op": "eq", "value": True}]},
            forbidden_when=[{"field": "stackable", "op": "eq", "value": True}],
            source_reference="包装储运图示标志（易碎物品）",
            evidence=[{"type": "STANDARD", "ref": "GB/T 191 包装储运图示标志"}],
        ),
        _rule(
            "RC2-CARGO-005", "防潮要求提示", "cargo_properties", "ADVISORY", "CATALOG_ONLY",
            "handling.keep_dry", True,
            "货物怕潮：建议远离柜门/渗水风险位置并做好防潮隔离",
            applicability={"cargo_fields": [{"field": "moisture_sensitive", "op": "eq", "value": True}]},
            source_reference="包装储运图示标志（怕雨）",
        ),
        _rule(
            "RC2-CARGO-006", "货物兼容性隔离", "cargo_properties", "CONDITIONAL", "CATALOG_ONLY",
            "compatibility.pair_allowed", None,
            "存在气味/化学品/食品等兼容性要求时需核查相邻货物",
            applicability={"cargo_fields": [{"field": "incompatible_with", "op": "exists"}]},
            source_reference="客户或承运人兼容性规定（需逐票确认）",
        ),
        # ------------------------------------------------------------------ stacking
        _rule(
            "RC2-STACK-001", "最大堆码层数", "stacking_load_bearing", "HARD", "IMPLEMENTED",
            "stacking.max_layers", None,
            "不得超过货物申报的最大堆码层数",
            applicability={"cargo_fields": [{"field": "max_stack_layers", "op": "exists"}]},
            evidence=[{"type": "SPEC", "ref": "包装件标注 / 客户装箱要求"}],
        ),
        _rule(
            "RC2-STACK-002", "不可堆码货物承重要求", "stacking_load_bearing", "HARD", "IMPLEMENTED",
            "stacking.may_support_load", False,
            "声明不可堆码的货物上方不得放置其他货物",
            applicability={"cargo_fields": [{"field": "stackable", "op": "eq", "value": False},
                                           {"field": "stackable_known", "op": "eq", "value": True}]},
            evidence=[{"type": "SPEC", "ref": "包装件堆码标志"}],
        ),
        _rule(
            "RC2-STACK-003", "顶部允许承载重量", "stacking_load_bearing", "HARD", "IMPLEMENTED",
            "stacking.max_top_load_kg", None,
            "上方货物重量不得超过申报顶部承载能力",
            applicability={"cargo_fields": [{"field": "max_top_load_kg", "op": "exists"}]},
            evidence=[{"type": "SPEC", "ref": "包装件堆码强度说明"}],
        ),
        _rule(
            "RC2-STACK-004", "接触面积与支撑比例", "stacking_load_bearing", "CONDITIONAL", "PARTIAL",
            "stacking.min_support_ratio", 0.75,
            "上层货物底面应有足够比例被有效支撑；比例不足需调整或加垫板",
            applicability={"cargo_fields": [{"field": "required_support_ratio", "op": "exists"}]},
            parameters={"default_support_ratio": 0.75},
            source_reference="堆码稳定性与接触面工程实践",
        ),
        _rule(
            "RC2-STACK-005", "重货在下、轻货在上", "stacking_load_bearing", "SOFT", "PARTIAL",
            "stacking.prefer_heavy_lower", True,
            "优化目标：较重货物优先放到底层",
            objective_direction="maximize", objective_weight=1.0,
            source_reference="装载作业通行实践",
        ),
        _rule(
            "RC2-STACK-006", "指定承重区域", "stacking_load_bearing", "CONDITIONAL", "CATALOG_ONLY",
            "stacking.bearing_zones", None,
            "仅允许在货物/木箱顶部指定承重区域内压载",
            applicability={"cargo_fields": [{"field": "top_load_zones", "op": "exists"}]},
            source_reference="大型木箱/设备底托承重结构说明（需补充证据）",
        ),
        _rule(
            "RC2-STACK-007", "垫板与荷载分散", "stacking_load_bearing", "ADVISORY", "CATALOG_ONLY",
            "stacking.dunnage_required", None,
            "存在集中载荷或顶面承载不均时建议加垫板分散荷载",
            source_reference="装载加固通行实践",
        ),
        _rule(
            "RC2-STACK-008", "禁止堆放于特定货物顶部", "stacking_load_bearing", "HARD", "IMPLEMENTED",
            "stacking.forbid_top_of", None,
            "禁止将本货物放置在指定货物上方",
            applicability={"cargo_fields": [{"field": "forbid_stacked_on", "op": "exists"}]},
            evidence=[{"type": "SPEC", "ref": "客户装箱禁忌说明"}],
        ),
        # ------------------------------------------------------------------ weight
        _rule(
            "RC2-WEIGHT-001", "集装箱总载重上限", "weight_balance", "HARD", "IMPLEMENTED",
            "weight.max_payload_kg", None,
            "装载总重不得超过柜型最大载重",
            source_reference="集装箱箱体铭牌 / 箱型规格",
            evidence=[{"type": "STANDARD", "ref": "ISO 668 集装箱外部尺寸与额定质量"}],
        ),
        _rule(
            "RC2-WEIGHT-002", "局部载荷限制", "weight_balance", "CONDITIONAL", "CATALOG_ONLY",
            "weight.local_point_load_kg", None,
            "集中载荷需核查柜底局部承载能力",
            source_reference="柜底局部承载能力说明（需柜型证据）",
        ),
        _rule(
            "RC2-WEIGHT-003", "地板承载限制", "weight_balance", "CONDITIONAL", "CATALOG_ONLY",
            "weight.floor_load_kg_per_m2", None,
            "单位面积载荷不得超过柜底地板允许值",
            source_reference="箱型技术规范",
        ),
        _rule(
            "RC2-WEIGHT-004", "纵向重心优化", "weight_balance", "SOFT", "PARTIAL",
            "balance.longitudinal", True,
            "优化目标：纵向重心尽量接近柜体中心",
            parameters={"tolerance_mm": 600},
            objective_direction="maximize", objective_weight=1.0,
            source_reference="装载配载实践",
        ),
        _rule(
            "RC2-WEIGHT-005", "横向偏载控制", "weight_balance", "SOFT", "PARTIAL",
            "balance.lateral", True,
            "优化目标：左右重量分布均衡",
            objective_direction="maximize", objective_weight=0.8,
            source_reference="装载配载实践",
        ),
        _rule(
            "RC2-WEIGHT-006", "重量分布优化", "weight_balance", "SOFT", "PARTIAL",
            "balance.distribution", True,
            "优化目标：重量沿柜长均匀分布，避免端部集中",
            objective_direction="maximize", objective_weight=0.6,
            source_reference="装载配载实践",
        ),
        # ------------------------------------------------------------------ spatial
        _rule(
            "RC2-SPACE-001", "柜体内部尺寸约束", "spatial_geometry", "HARD", "IMPLEMENTED",
            "spatial.container_envelope", True,
            "所有货物必须位于柜体有效内部尺寸之内",
            source_reference="箱型规格（权威表）",
            evidence=[{"type": "STANDARD", "ref": "ISO 668 / 箱型规格表"}],
        ),
        _rule(
            "RC2-SPACE-002", "柜门净空约束", "spatial_geometry", "HARD", "IMPLEMENTED",
            "spatial.door_clearance", True,
            "货物及装柜路径不得超出柜门净空",
            source_reference="箱型规格（门洞尺寸）",
            evidence=[{"type": "STANDARD", "ref": "ISO 668 / 箱型规格表"}],
        ),
        _rule(
            "RC2-SPACE-003", "边界与超出禁止", "spatial_geometry", "HARD", "IMPLEMENTED",
            "spatial.boundary", True,
            "货物不得越过柜体边界（含堆码高度上限）",
            evidence=[{"type": "STANDARD", "ref": "箱型规格表"}],
        ),
        _rule(
            "RC2-SPACE-004", "货物间距要求", "spatial_geometry", "SOFT", "PARTIAL",
            "spatial.min_gap_mm", 0,
            "优化目标：按需要保留操作/通风间隙",
            parameters={"default_min_gap_mm": 0},
            objective_direction="minimize", objective_weight=0.3,
            source_reference="装卸操作需要",
        ),
        _rule(
            "RC2-SPACE-005", "区域限制（客户分区）", "spatial_geometry", "CONDITIONAL", "CATALOG_ONLY",
            "spatial.zone_restriction", None,
            "货物仅允许放置在指定柜内区域",
            applicability={"cargo_fields": [{"field": "allowed_zones", "op": "exists"}]},
            source_type="CUSTOMER",
            source_reference="客户分区要求（需逐票确认）",
        ),
        # ------------------------------------------------------------------ operations
        _rule(
            "RC2-OPS-001", "装卸优先级", "loading_operations", "SOFT", "PARTIAL",
            "ops.loading_priority", True,
            "优化目标：按装卸优先级安排先后",
            objective_direction="maximize", objective_weight=0.4,
            source_reference="客户装卸顺序要求",
        ),
        _rule(
            "RC2-OPS-002", "卸货顺序（后进先出可及性）", "loading_operations", "SOFT", "PARTIAL",
            "ops.unload_order", True,
            "优化目标：后卸货物不阻挡先卸货物",
            parameters={"unload_sequence": []},
            objective_direction="maximize", objective_weight=0.5,
            source_reference="客户送货顺序",
        ),
        _rule(
            "RC2-OPS-003", "叉车/吊装作业空间", "loading_operations", "ADVISORY", "CATALOG_ONLY",
            "ops.equipment_clearance", None,
            "重件作业需预留叉车/吊具操作空间",
            source_reference="现场装卸作业规范",
        ),
        _rule(
            "RC2-OPS-004", "客户分区（装卸便利）", "loading_operations", "CONDITIONAL", "CATALOG_ONLY",
            "ops.customer_zone", None,
            "同一客户/目的地的货物应集中于同一区域",
            source_type="CUSTOMER",
            source_reference="客户送货分区要求",
        ),
        # ------------------------------------------------------------------ customer/expert
        _rule(
            "RC2-CUST-001", "客户额外限制（只能更严格）", "customer_expert_knowledge", "HARD", "IMPLEMENTED",
            "customer.extra_constraints", None,
            "客户规则可加严装载要求，不得放宽更高层级的安全限制",
            source_type="CUSTOMER",
            source_reference="客户规则档案",
            override_policy={"hard_cannot_be_overridden": True,
                             "customer_may_tighten": True, "customer_may_relax": False},
        ),
        _rule(
            "RC2-CUST-002", "企业作业规范", "customer_expert_knowledge", "SOFT", "PARTIAL",
            "enterprise.work_standard", True,
            "企业作业规范作为软约束参与方案排序与提示",
            source_type="INTERNAL_SPEC",
            source_reference="企业装箱作业规范",
        ),
        _rule(
            "RC2-EXPERT-001", "已验证师傅经验（仅建议/软约束）", "customer_expert_knowledge", "ADVISORY", "PARTIAL",
            "expert.advisory", None,
            "经审核的经验仅作操作建议或软偏好，不得作为硬性安全约束",
            source_type="EXPERT",
            source_reference="Expert Knowledge Library（需审核记录）",
            override_policy={"hard_cannot_be_overridden": False,
                             "max_severity_without_formal_validation": "ADVISORY",
                             "customer_may_tighten": False, "customer_may_relax": False},
        ),
    ]


def catalog_by_id() -> dict[str, dict]:
    return {row["rule_id"]: row for row in baseline_catalog()}
