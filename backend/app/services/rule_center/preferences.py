"""V5.2 · Selectable rule blocks and Hybrid candidate-preference scoring.

Design contract
---------------
* Rule blocks are *templates* that compile through the existing Rule Compiler
  and Rule Center; they never bypass ``compile_content``.
* ``PREFERENCE`` blocks are real, measurable Hybrid candidate-scoring objectives.
  They are evaluated only among candidates that already passed P0 (hard
  legality) and P1 (placed count / business priority): a preference can NEVER
  override a HARD rule or the authoritative Validator.
* Unsupported HARD ideas (e.g. ``heavy_at_bottom`` as a legality constraint)
  are NOT offered as HARD blocks. They are offered explicitly as PREFERENCE
  blocks with an honest scope note, so the UI never claims a fake hard rule.
* This module is additive. It does not touch ``n_layer.py``, ``validator.py``,
  Canonical Plan core or any production customer rule profile.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Mapping

PREFERENCE_RANKING_VERSION = "v5.2-preference-ranking-1"
BLOCK_CATALOG_VERSION = "v5.2-rule-blocks-1"

PREF_EFFECTS = frozenset({
    "pref_dense_packing",
    "pref_heavy_at_bottom",
    "pref_fragile_on_top",
    "pref_group_together",
    "pref_wall_hugging",
    "pref_weight_balance",
    "pref_low_handling",
    # --- 通用规则标签库（V6 扩展，全部由 Hybrid 候选评分执行）--------------
    "pref_one_side",
    "pref_center_channel",
    "pref_corner_first",
    "pref_door_clear",
    "pref_front_clear",
    "pref_floor_first",
    "pref_compact_footprint",
    "pref_aligned_rows",
    "pref_low_door_side_height",
    "pref_big_heavy_low",
    "pref_big_inside_small_door",
    "pref_heavy_front",
    "pref_heavy_door",
    "pref_lateral_balance",
    "pref_longitudinal_balance",
    "pref_dense_bottom",
    "pref_light_on_top",
    "pref_no_press_fragile",
    "pref_same_size_tower",
    "pref_large_on_floor",
    "pref_equal_layers",
    "pref_category_cluster",
    "pref_priority_door",
    "pref_tall_wall",
    "pref_supported_full",
    "pref_heavy_bottom_half",
    "pref_uniform_tier_height",
    "pref_big_to_wall",
    "pref_stack_same_group",
    "pref_avoid_tall_front",
    "pref_quadrant_balance",
    "pref_heavy_not_top",
})

#: 中文小标签（用于规则中心标签云展示），由 block_id / effect 推导。
PREF_TAG_LABELS: dict[str, str] = {
    "pref_dense_packing": "密集满装",
    "pref_heavy_at_bottom": "重货在下",
    "pref_fragile_on_top": "易碎在上",
    "pref_group_together": "同组聚拢",
    "pref_wall_hugging": "贴壁优先",
    "pref_weight_balance": "重心居中",
    "pref_low_handling": "低层易卸",
    "pref_one_side": "贴紧一侧排布",
    "pref_center_channel": "中央留通道",
    "pref_corner_first": "优先靠角",
    "pref_door_clear": "柜门端留空",
    "pref_front_clear": "柜头端留空",
    "pref_floor_first": "满铺地坪",
    "pref_compact_footprint": "占长最短",
    "pref_aligned_rows": "成排对齐",
    "pref_low_door_side_height": "门口低矮",
    "pref_big_heavy_low": "大体积重货在下",
    "pref_big_inside_small_door": "大件靠内小件靠门",
    "pref_heavy_front": "重货靠柜头",
    "pref_heavy_door": "重货靠柜门",
    "pref_lateral_balance": "左右均衡",
    "pref_longitudinal_balance": "前后均衡",
    "pref_dense_bottom": "密度大者在下",
    "pref_light_on_top": "上轻下重",
    "pref_no_press_fragile": "不压易碎",
    "pref_same_size_tower": "同尺寸叠放",
    "pref_large_on_floor": "大件落地",
    "pref_equal_layers": "各层均衡",
    "pref_category_cluster": "同品类集中",
    "pref_priority_door": "优先货靠门",
    "pref_tall_wall": "高货靠壁",
    "pref_supported_full": "满支撑落位",
    "pref_heavy_bottom_half": "重货落地",
    "pref_uniform_tier_height": "垛顶平齐",
    "pref_big_to_wall": "大件贴壁",
    "pref_stack_same_group": "同组同垛",
    "pref_avoid_tall_front": "高货靠内",
    "pref_quadrant_balance": "四区均衡",
    "pref_heavy_not_top": "重货不置顶",
}

#: 标签分组（仅用于规则中心 UI 分组，不影响评分）。
TAG_GROUP_ORDER: tuple[str, ...] = (
    "空间利用", "承重与重心", "承重与重心", "作业组织", "货损防护", "安全与合规",
)


@dataclass(frozen=True)
class RuleBlock:
    block_id: str
    label: str
    description: str
    severity: str
    action: str
    category: str
    support_note: str
    scope: str
    value: Any = None
    condition: dict[str, Any] | None = None
    priority: int = 50
    default_selected: bool = False
    capabilities: dict[str, str] = field(default_factory=dict)
    #: 规则中心"小标签"展示与识别：短标签 + 检索关键词。
    tags: tuple[str, ...] = ()
    #: 诚实执行口径：PREFERENCE_SOLVER（Hybrid 候选评分）/ SOLVER_CONSTRAINT（求解器约束）
    #: / REVIEW_PARTIAL（能力矩阵部分支持，须人工复核）。
    enforcement: str = "PREFERENCE_SOLVER"

    def to_rule(self, index: int = 0) -> dict[str, Any]:
        rid = f"BLK-{self.block_id.upper()}"
        act: dict[str, Any] = {"action": self.action}
        if self.value is not None:
            act["value"] = self.value
        return {
            "rule_id": rid,
            "name": self.label,
            "description": self.description,
            "severity": self.severity,
            "priority": self.priority,
            "enabled": True,
            "version": "1",
            "condition": dict(self.condition) if self.condition else None,
            "actions": [act],
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "block_id": self.block_id,
            "label": self.label,
            "description": self.description,
            "severity": self.severity,
            "action": self.action,
            "value": self.value,
            "condition": self.condition,
            "category": self.category,
            "priority": self.priority,
            "default_selected": self.default_selected,
            "scope": self.scope,
            "support_note": self.support_note,
            "capabilities": dict(self.capabilities),
            "tags": list(self.tags),
            "enforcement": self.enforcement,
            "sample_rule": self.to_rule(),
        }


_PREF_CAP = {
    "solver_2d_support": "partial",
    "solver_3d_support": "supported",
    "validator_support": "unsupported",
}


def _pref_block(block_id: str, label: str, description: str, action: str,
                category: str, support_note: str, *, default_selected: bool = False,
                priority: int = 50, tags: tuple[str, ...] = (),
                enforcement: str = "PREFERENCE_SOLVER") -> RuleBlock:
    return RuleBlock(
        block_id=block_id, label=label, description=description,
        severity="PREFERENCE", action=action, category=category,
        scope="SELECTION_PREFERENCE_ONLY", support_note=support_note,
        priority=priority, default_selected=default_selected,
        capabilities=dict(_PREF_CAP), tags=tags, enforcement=enforcement,
    )


RULE_BLOCKS: tuple[RuleBlock, ...] = (
    _pref_block(
        "dense_packing", "密集排列",
        "在合法且装载件数相同的候选中，优先地坪与体积利用率更高的紧凑布局。",
        "prefer_dense_packing", "空间利用",
        "Hybrid 3D 候选评分偏好（P2 层）；不作为 HARD 约束，Validator 不校验紧凑度。",
        default_selected=True, priority=80,
        tags=('密集', '满装', '利用率'),
    ),
    _pref_block(
        "heavy_at_bottom", "重物在下",
        "在合法候选间优先质量加权重心更低的布局（重货尽量落于低层）。",
        "prefer_heavy_at_bottom", "承重与重心",
        "仅作 PREFERENCE 候选评分：原 heavy_at_bottom 在能力矩阵为 unsupported，"
        "不成立为 HARD 合法性约束；无毛重证据时保持中性不伪造效果。",
        default_selected=True, priority=75,
        tags=('重货', '在下', '重心'),
    ),
    _pref_block(
        "fragile_on_top", "易碎品在上",
        "优先易碎标记货物平均高度更高、且上方受压更少的候选。",
        "prefer_fragile_on_top", "货损防护",
        "Hybrid 3D 候选评分偏好；依赖箱单 fragile 标记，无标记时中性。",
        priority=70,
        tags=('易碎', '在上', '货损'),
    ),
    _pref_block(
        "group_together", "同组聚拢",
        "同颜色组/同品类的货物在平面内更集中，便于分票装卸与清点。",
        "prefer_group_together", "作业组织",
        "Hybrid 3D 候选评分偏好；不改变客户禁止混垛的 HARD 规则。",
        priority=60,
        tags=('同组', '聚拢', '分票'),
    ),
    _pref_block(
        "wall_hugging", "贴墙优先",
        "优先更多货件贴靠柜壁或角落，腾出中央通道与后续装货空间。",
        "prefer_wall_hugging", "空间利用",
        "Hybrid 3D 候选评分偏好；不覆盖任何几何或承压约束。",
        priority=58,
        tags=('贴壁', '靠边', '通道'),
    ),
    _pref_block(
        "weight_balance", "偏载均衡",
        "优先质量加权 XY 质心更接近柜体中心的候选，降低偏载风险。",
        "prefer_weight_balance", "承重与重心",
        "Hybrid 3D 候选评分偏好；不替代柜体最大载重 HARD 校验。",
        priority=65,
        tags=('偏载', '均衡', '重心'),
    ),
    _pref_block(
        "low_handling", "少层易装卸",
        "优先层数更少、最大高度更低的候选，减少现场搬运与登高作业。",
        "prefer_low_handling", "作业组织",
        "Hybrid 3D 候选评分偏好；作用于 P3 层且不覆盖 P0/P1。",
        priority=50,
        tags=('低层', '易卸', '作业'),
    ),
    RuleBlock(
        block_id="hard_height_2250", label="硬高度上限 2250mm",
        description="将 2250mm 作为 HARD 高度上限下发 Validator（常见 20GP 门口净高）。",
        severity="HARD", action="set_hard_height_limit_mm", value=2250,
        category="安全与合规", priority=90, default_selected=False,
        scope="HARD_VALIDATOR_CONSTRAINT",
        support_note="3D Solver / Validator 均支持；会严格拒收超高候选。",
        capabilities={
            "solver_2d_support": "partial", "solver_3d_support": "supported",
            "validator_support": "supported",
        },
        tags=("限高", "2250", "合规"), enforcement="SOLVER_CONSTRAINT",
    ),
    RuleBlock(
        block_id="allow_rotation_off", label="禁止水平旋转",
        description="禁止 90° 水平旋转，按箱单原始长宽落位。",
        severity="SOFT", action="set_allow_rotation", value=False,
        category="作业组织", priority=40, default_selected=False,
        scope="SOFT_ORIENTATION_PREFERENCE",
        support_note="Validator 支持方向裁决；2D/3D 求解器按部分支持处理。",
        capabilities={
            "solver_2d_support": "partial", "solver_3d_support": "partial",
            "validator_support": "supported",
        },
        tags=("方向", "不旋转", "定向"), enforcement="SOLVER_CONSTRAINT",
    ),
    RuleBlock(
        block_id="no_stack", label="禁止堆叠（单层）",
        description="要求所有货物单层平铺，不产生任何二层及以上落位。",
        severity="HARD", action="prohibit_stack",
        category="安全与合规", priority=85, default_selected=False,
        scope="REVIEW_PARTIAL_UNTIL_VALIDATOR_ENFORCED",
        support_note="能力矩阵为 partial：无 case_id/cargo_id 前缀条件时 Compiler 会留空不下发，"
                     "不得宣称已严格生效；建议作为 REVIEW 人工核对。",
        capabilities={
            "solver_2d_support": "partial", "solver_3d_support": "partial",
            "validator_support": "partial",
        },
        tags=("单层", "不堆叠", "平铺"), enforcement="REVIEW_PARTIAL",
    ),
    # ======================================================================
    # 通用规则标签库（V6 · 30+ 可组合小标签）
    #
    # 每个标签都是一条独立、可识别、可多选组合的通用规则：经 Rule Compiler
    # 编译后在 solver_options['preference_rules'] 中生成 pref_* 偏好，由
    # Hybrid 候选评分（P2.5，位于硬合法性 P0 与装载件数 P1 之后）真实参与
    # 排序——代价更低（更接近 0）的合法候选排在前面。缺必要证据（质量/易碎
    # 标记/堆叠关系）时按"中性 0.5"处理并记录 reason，绝不伪造效果。
    # ======================================================================
    # ---- 空间利用 ----------------------------------------------------------
    _pref_block(
        "one_side", "贴紧一侧排布",
        "所有货物尽量收拢在同一侧宽度带内，减少左右分散，腾出另一侧操作/通风空间。",
        "prefer_one_side", "空间利用",
        "Hybrid 候选评分偏好：按实际占用横向带宽计分；不替代几何/承压约束。",
        priority=62, tags=("空间", "贴边", "单侧", "通道"),
    ),
    _pref_block(
        "center_channel", "中央留通道",
        "尽量少占用柜体横向中部区域，为装卸与检查留出中央通道。",
        "prefer_center_channel", "空间利用",
        "Hybrid 候选评分偏好：按中央 30% 宽度带的覆盖比例计分。",
        priority=55, tags=("通道", "中部", "作业面"),
    ),
    _pref_block(
        "corner_first", "优先靠角",
        "优先把货物放在同时贴靠两面柜壁的角落位置，先占四角再铺中间。",
        "prefer_corner_first", "空间利用",
        "Hybrid 候选评分偏好：按同时贴靠两面壁的货件占比计分。",
        priority=52, tags=("角落", "贴壁", "先占位"),
    ),
    _pref_block(
        "door_clear", "柜门端留空",
        "在靠近柜门的一端（最后 10% 柜长）尽量不堆货，方便关门与预留检查位。",
        "prefer_door_clear", "空间利用",
        "Hybrid 候选评分偏好：按柜门端区域占用率计分。",
        priority=58, tags=("柜门", "留空", "预留"),
    ),
    _pref_block(
        "front_clear", "柜头端留空",
        "在柜头一端（最前 10% 柜长）尽量不堆货，预留缓冲或加固空间。",
        "prefer_front_clear", "空间利用",
        "Hybrid 候选评分偏好：按柜头端区域占用率计分。",
        priority=56, tags=("柜头", "留空", "缓冲"),
    ),
    _pref_block(
        "floor_first", "满铺地坪优先",
        "优先把地坪铺满再向上叠，提升地坪与体积利用率、降低整体重心。",
        "prefer_floor_first", "空间利用",
        "Hybrid 候选评分偏好：按地坪利用率计分（已有 dense_packing 的补充视角）。",
        priority=64, tags=("地坪", "满铺", "利用率"),
    ),
    _pref_block(
        "compact_footprint", "占长最短",
        "本柜内货物沿柜长方向尽量紧凑，尾部留出更多可用空间给下一票。",
        "prefer_compact_footprint", "空间利用",
        "Hybrid 候选评分偏好：按已占柜长比例计分。",
        priority=60, tags=("占长", "尾部留空", "紧凑"),
    ),
    _pref_block(
        "aligned_rows", "成排对齐",
        "货件边线尽量与相邻货件对齐，形成整齐排面，便于清点与卸货。",
        "prefer_aligned_rows", "空间利用",
        "Hybrid 候选评分偏好：按边线对齐货件占比计分。",
        priority=45, tags=("对齐", "整齐", "排面"),
    ),
    _pref_block(
        "low_door_side_height", "门口一侧低矮",
        "靠近柜门一侧的货物堆高尽量低，保证开门视线与卸货顺畅。",
        "prefer_low_door_side_height", "空间利用",
        "Hybrid 候选评分偏好：按柜门半区最高堆高计分。",
        priority=54, tags=("柜门", "低矮", "视线"),
    ),
    _pref_block(
        "big_to_wall", "大件贴壁",
        "体积较大的货件优先贴着柜壁摆放，稳定重心并腾出中部空间。",
        "prefer_big_to_wall", "空间利用",
        "Hybrid 候选评分偏好：按大件贴壁的体量占比计分。",
        priority=53, tags=("大件", "贴壁", "稳定"),
    ),
    _pref_block(
        "avoid_tall_front", "高货靠内",
        "较高的货件尽量放在柜内深处，靠近柜门一侧保持较低垛形。",
        "prefer_avoid_tall_front", "空间利用",
        "Hybrid 候选评分偏好：按高度与柜长位置的加权乘积计分。",
        priority=46, tags=("高货", "靠内", "垛形"),
    ),
    # ---- 承重与重心 --------------------------------------------------------
    _pref_block(
        "big_heavy_low", "大体积重货在下",
        "按体积与重量加权，让大体积重货尽量落在低层，小件轻货在上。",
        "prefer_big_heavy_low", "承重与重心",
        "Hybrid 候选评分偏好：按体积×质量加权的重心高度计分；无质量证据时中性。",
        priority=70, tags=("重货", "大件", "在下", "低重心", "体积"),
    ),
    _pref_block(
        "heavy_not_top", "重货不置顶",
        "较重的货件尽量不放在最高层，避免顶部载荷集中和取放不便。",
        "prefer_heavy_not_top", "承重与重心",
        "Hybrid 候选评分偏好：按重货位于最高层的比例计分；无质量证据时中性。",
        priority=65, tags=("重货", "顶层", "防超载"),
    ),
    _pref_block(
        "dense_bottom", "密度大者在下",
        "密度（质量/体积）较大的货件尽量放低层，提升整体稳定性。",
        "prefer_dense_bottom", "承重与重心",
        "Hybrid 候选评分偏好：按密度加权的重心高度计分；无质量证据时中性。",
        priority=66, tags=("密度", "低层", "稳定"),
    ),
    _pref_block(
        "light_on_top", "上轻下重",
        "校验每对上下相邻货件，尽量让上面的货件不比下面的更重。",
        "prefer_light_on_top", "承重与重心",
        "Hybrid 候选评分偏好：按上下相邻堆叠中'上重下轻'的对数占比计分。",
        priority=67, tags=("上轻", "下重", "相邻", "堆叠"),
    ),
    _pref_block(
        "heavy_bottom_half", "重货落地",
        "尽可能让较重的货件落在地面层而不是叠放在其他货件上。",
        "prefer_heavy_bottom_half", "承重与重心",
        "Hybrid 候选评分偏好：按离地（z>0）货件的质量占比计分。",
        priority=69, tags=("重货", "落地", "地面层"),
    ),
    _pref_block(
        "large_on_floor", "大件落地",
        "体积较大的货件尽量直接落地，不放在其他货件之上。",
        "prefer_large_on_floor", "承重与重心",
        "Hybrid 候选评分偏好：按大件位于地面层的比例计分。",
        priority=61, tags=("大件", "落地", "地面层"),
    ),
    _pref_block(
        "same_size_tower", "同尺寸叠放",
        "向上叠放时尽量让上下件长宽一致，形成规整同尺寸垛。",
        "prefer_same_size_tower", "承重与重心",
        "Hybrid 候选评分偏好：按上下叠放件长宽一致的比例计分。",
        priority=57, tags=("同尺寸", "叠放", "规整"),
    ),
    _pref_block(
        "equal_layers", "各层均衡",
        "各层承重尽量均衡，避免某一层集中了大部分重量。",
        "prefer_equal_layers", "承重与重心",
        "Hybrid 候选评分偏好：按层间质量分布离散度计分；少于两层或无质量证据时中性。",
        priority=48, tags=("层间", "均衡", "承重"),
    ),
    _pref_block(
        "uniform_tier_height", "垛顶平齐",
        "各垛顶面高度尽量接近，形成平整顶面便于加固与上层利用。",
        "prefer_uniform_tier_height", "承重与重心",
        "Hybrid 候选评分偏好：按垛顶离地高度离散度计分。",
        priority=44, tags=("垛顶", "平齐", "顶面"),
    ),
    _pref_block(
        "big_inside_small_door", "大件靠内小件靠门",
        "大件深放靠柜头，小件放在靠门一侧，便于先卸小件与检查。",
        "prefer_big_inside_small_door", "承重与重心",
        "Hybrid 候选评分偏好：按体积加权中心距柜头距离计分。",
        priority=59, tags=("大件", "靠内", "小件", "靠门"),
    ),
    _pref_block(
        "tall_wall", "高货靠壁",
        "较高的货件尽量靠柜壁摆放，避免立在中部形成孤立高垛。",
        "prefer_tall_wall", "承重与重心",
        "Hybrid 候选评分偏好：按高货贴壁比例计分。",
        priority=49, tags=("高货", "靠壁", "稳定"),
    ),
    _pref_block(
        "supported_full", "满支撑落位",
        "离地货件底部应被下层货件充分托住（支撑面积≥底面 75%）。",
        "prefer_supported_full", "承重与重心",
        "Hybrid 候选评分偏好：按离地件支撑面积不足的比例计分；非硬约束。",
        priority=68, tags=("支撑", "满托", "离地"),
    ),
    _pref_block(
        "stack_same_group", "同组同垛",
        "同一颜色组/品类/品名的货件优先叠在同一垛上，便于分票。",
        "prefer_stack_same_group", "承重与重心",
        "Hybrid 候选评分偏好：按上下叠放件同组比例计分。",
        priority=51, tags=("同组", "同垛", "分票"),
    ),
    # ---- 承重与重心 --------------------------------------------------------
    _pref_block(
        "heavy_front", "重货靠柜头",
        "重货尽量放在柜体前部（柜头一侧），让重心前移、尾部空间更轻。",
        "prefer_heavy_front", "承重与重心",
        "Hybrid 候选评分偏好：按质量加权重心距柜头距离计分；无质量证据时中性。",
        priority=63, tags=("重货", "柜头", "重心"),
    ),
    _pref_block(
        "heavy_door", "重货靠柜门",
        "重货尽量放在靠柜门一侧（便于叉车直接作业或按业务需要后置）。",
        "prefer_heavy_door", "承重与重心",
        "Hybrid 候选评分偏好：按质量加权重心靠近柜门的程度计分。",
        priority=63, tags=("重货", "柜门", "叉车"),
    ),
    _pref_block(
        "lateral_balance", "左右均衡",
        "质量在柜体宽度方向尽量居中，降低左右偏载风险。",
        "prefer_lateral_balance", "承重与重心",
        "Hybrid 候选评分偏好：按质量加权横向重心偏移计分。",
        priority=64, tags=("左右", "横倾", "均衡"),
    ),
    _pref_block(
        "longitudinal_balance", "前后均衡",
        "质量在柜体长度方向尽量居中，避免前后端集中。",
        "prefer_longitudinal_balance", "承重与重心",
        "Hybrid 候选评分偏好：按质量加权纵向重心偏移计分。",
        priority=64, tags=("前后", "纵向", "均衡"),
    ),
    _pref_block(
        "quadrant_balance", "四区均衡",
        "柜底四个象限内的重量分布尽量均匀，避免某角过重。",
        "prefer_quadrant_balance", "承重与重心",
        "Hybrid 候选评分偏好：按四象限质量份额极差计分；无质量证据时按件数份额。",
        priority=47, tags=("四象限", "分布", "均衡"),
    ),
    # ---- 作业组织 --------------------------------------------------------
    _pref_block(
        "category_cluster", "同品类集中",
        "相同品类/品名的货件尽量聚在同一片区域，方便现场分票与清点。",
        "prefer_category_cluster", "作业组织",
        "Hybrid 候选评分偏好：按同品类货件平面分散度计分。",
        priority=56, tags=("品类", "集中", "清点"),
    ),
    _pref_block(
        "priority_door", "优先货靠门",
        "带优先级/卸货顺序标记的货件尽量靠近柜门，先卸先取。",
        "prefer_priority_door", "作业组织",
        "Hybrid 候选评分偏好：按优先级加权的靠门程度计分；无优先级字段时中性。",
        priority=60, tags=("优先", "靠门", "先卸"),
    ),
    # ---- 货损防护 ----------------------------------------------------------
    _pref_block(
        "no_press_fragile", "不压易碎",
        "已标记易碎的货件上方尽量不叠放其他货物。",
        "prefer_no_press_fragile", "货损防护",
        "Hybrid 候选评分偏好：按易碎件被压比例计分；无易碎标记时中性。",
        priority=72, tags=("易碎", "禁压", "货损"),
    ),
    # ---- 参数化通用约束块（走真实求解器/Validator 路径）--------------------
    RuleBlock(
        block_id="preferred_height_2150", label="目标堆高 2150mm",
        description="把 2150mm 作为软性目标堆高下发给求解器与 Validator 参考。",
        severity="SOFT", action="set_preferred_height_mm", value=2150,
        category="空间利用", priority=42, default_selected=False,
        scope="SOFT_HEIGHT_PREFERENCE",
        support_note="Validator 读取 preferred_height_mm；求解器按 profile 偏好近似执行，partial。",
        capabilities={
            "solver_2d_support": "partial", "solver_3d_support": "partial",
            "validator_support": "supported",
        },
        tags=("堆高", "限高", "2150"), enforcement="SOLVER_CONSTRAINT",
    ),
    RuleBlock(
        block_id="min_support_75", label="最小支撑 75%",
        description="离地货件底面至少 75% 被下层托住（部分求解器路径生效）。",
        severity="SOFT", action="set_min_support_ratio", value=0.75,
        category="承重与重心", priority=46, default_selected=False,
        scope="SOFT_SOLVER_PREFERENCE",
        support_note="求解器 profile 携带 min_support_ratio（partial）；Validator 不复算该输入。",
        capabilities={
            "solver_2d_support": "partial", "solver_3d_support": "partial",
            "validator_support": "partial",
        },
        tags=("支撑", "承托", "面积"), enforcement="REVIEW_PARTIAL",
    ),
    RuleBlock(
        block_id="min_support_100", label="满支撑 100%",
        description="离地货件必须被下层完全托住（支撑面积 100%）。",
        severity="SOFT", action="set_min_support_ratio", value=1.0,
        category="承重与重心", priority=47, default_selected=False,
        scope="SOFT_SOLVER_PREFERENCE",
        support_note="求解器 profile 携带 min_support_ratio（partial）；Validator 不复算该输入。",
        capabilities={
            "solver_2d_support": "partial", "solver_3d_support": "partial",
            "validator_support": "partial",
        },
        tags=("支撑", "满托", "100%"), enforcement="REVIEW_PARTIAL",
    ),
)

BLOCK_BY_ID: dict[str, RuleBlock] = {b.block_id: b for b in RULE_BLOCKS}


def block_catalog() -> dict[str, Any]:
    return {
        "block_catalog_version": BLOCK_CATALOG_VERSION,
        "preference_ranking_version": PREFERENCE_RANKING_VERSION,
        "preference_effects": sorted(PREF_EFFECTS),
        "blocks": [b.to_dict() for b in RULE_BLOCKS],
        "authority_note": (
            "规则块只是模板，必须经规则中心编译后方可执行。PREFERENCE 块仅影响合法候选的选择，"
            "不能覆盖 HARD 规则或 Validator；HARD 块按统一能力矩阵如实标注 partial/supported。"
        ),
    }


def rules_from_blocks(block_ids: list[str], *, severity_override: dict[str, str] | None = None) -> list[dict[str, Any]]:
    """Build real RuleDraft payloads from selected block ids."""
    out: list[dict[str, Any]] = []
    for bid in block_ids:
        blk = BLOCK_BY_ID.get(str(bid))
        if blk is None:
            raise ValueError(f"unknown rule block: {bid}")
        rule = blk.to_rule(len(out))
        if severity_override and bid in severity_override:
            rule["severity"] = str(severity_override[bid]).upper()
        out.append(rule)
    return out


def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


def _row_mass(row: Mapping[str, Any] | None) -> float | None:
    if not row:
        return None
    for key in ("planning_mass_kg", "gross_weight_kg", "net_weight_kg"):
        raw = row.get(key)
        if raw not in (None, ""):
            try:
                val = float(raw)
                if val > 0:
                    return val
            except (TypeError, ValueError):
                continue
    return None


def _row_group(row: Mapping[str, Any] | None, cid: str) -> str:
    if not row:
        return f"__cargo__{cid}"
    for key in ("color_group", "category", "cargo_name", "description"):
        val = row.get(key)
        if val not in (None, ""):
            return f"{key}:{val}"
    return f"__cargo__{cid}"


def _is_fragile(row: Mapping[str, Any] | None) -> bool | None:
    if not row or "fragile" not in row or row["fragile"] is None:
        return None
    val = row["fragile"]
    if isinstance(val, bool):
        return val
    return str(val).strip().lower() in {"1", "true", "yes", "y", "易碎"}


def _geom(p: Any) -> tuple[float, float, float, float, float, float, float]:
    """(x, y, z, l, w, h, z_center) for a placement-like object."""
    x = float(getattr(p, "x", 0) or 0)
    y = float(getattr(p, "y", 0) or 0)
    z = float(getattr(p, "z", 0) or 0)
    l = float(getattr(p, "length_mm", 0) or 0)
    w = float(getattr(p, "width_mm", 0) or 0)
    h = float(getattr(p, "height_mm", 0) or 0)
    return x, y, z, l, w, h, z + h / 2.0


def _overlap_1d(a0: float, a1: float, b0: float, b1: float) -> float:
    return max(0.0, min(a1, b1) - max(a0, b0))


def _stacked_pairs(placements: list[Any], H: float) -> list[tuple[Any, Any]]:
    """Direct support pairs (supporter, upper): upper rests on supporter's top."""
    tol = max(2.0, 0.002 * H)
    pairs: list[tuple[Any, Any]] = []
    for upper in placements:
        ux, uy, uz, ul, uw, _uh, _uc = _geom(upper)
        if uz <= 1.0:
            continue
        for lower in placements:
            if lower is upper:
                continue
            lx, ly, lz, ll, lw, lh, _lc = _geom(lower)
            if abs((lz + lh) - uz) > tol:
                continue
            if _overlap_1d(ux, ux + ul, lx, lx + ll) <= 1.0:
                continue
            if _overlap_1d(uy, uy + uw, ly, ly + lw) <= 1.0:
                continue
            pairs.append((lower, upper))
    return pairs


def _extra_pref_cost(
    eff: str,
    placements: list[Any],
    L: float,
    W: float,
    H: float,
    diag: float,
    rows_by_id: Mapping[str, Mapping[str, Any]],
    metrics: Mapping[str, Any],
    masses: Mapping[str, float | None],
    known_mass: list[tuple[Any, float]],
    total_mass: float,
    fragile_flags: Mapping[str, bool | None],
) -> tuple[float, bool, dict[str, Any]] | None:
    """V6 generic-tag preferences.  Returns ``(cost, neutral, evidence)`` or
    ``None`` when the effect is unknown.  Pure function of the placements."""
    n = len(placements)
    if n == 0:
        return 0.5, True, {"reason": "NO_PLACEMENTS"}
    eps = max(5.0, 0.005 * min(L, W))
    has_mass = total_mass > 0 and len(known_mass) > 0

    def touch_walls(p: Any) -> int:
        x, y, z, l, w, h, _ = _geom(p)
        return sum((
            x <= eps,
            y <= eps,
            x + l >= L - eps,
            y + w >= W - eps,
        ))

    if eff == "pref_one_side":
        ys = [p.y for p in placements]
        ye = [p.y + p.width_mm for p in placements]
        span = max(ye) - min(ys)
        return _clamp01(span / W), False, {"band_span_mm": round(span, 1), "container_width_mm": W}

    if eff == "pref_center_channel":
        lo, hi = 0.35 * W, 0.65 * W
        covered = 0.0
        for p in placements:
            x, y, z, l, w, h, _ = _geom(p)
            covered += _overlap_1d(y, y + w, lo, hi) * l
        cost = _clamp01(covered / max(1.0, L * (hi - lo)))
        return cost, False, {"central_band_coverage": round(cost, 4)}

    if eff == "pref_corner_first":
        corners = sum(1 for p in placements if touch_walls(p) >= 2)
        return 1.0 - corners / n, False, {"corner_placed": corners, "placed": n}

    if eff in ("pref_door_clear", "pref_front_clear"):
        span = 0.1 * L
        z0, z1 = (0.9 * L, L) if eff == "pref_door_clear" else (0.0, span)
        used = 0.0
        for p in placements:
            x, y, z, l, w, h, _ = _geom(p)
            used += _overlap_1d(x, x + l, z0, z1) * w
        cost = _clamp01(used / max(1.0, span * W))
        return cost, False, {"reserved_zone_coverage": round(cost, 4), "zone_mm": round(span, 1)}

    if eff == "pref_floor_first":
        fl = metrics.get("floor_utilization")
        if fl is None:
            area = sum(p.length_mm * p.width_mm for p in placements if p.z <= 1.0)
            fl = area / max(1.0, L * W)
        return 1.0 - _clamp01(float(fl)), False, {"floor_utilization": round(float(fl), 4)}

    if eff == "pref_compact_footprint":
        used = max(p.x + p.length_mm for p in placements)
        return _clamp01(used / L), False, {"used_length_mm": round(used, 1), "container_length_mm": L}

    if eff == "pref_aligned_rows":
        if n < 2:
            return 0.5, True, {"reason": "TOO_FEW_PLACEMENTS"}
        tol = max(5.0, 0.002 * max(L, W))
        xs0 = [p.x for p in placements]
        xs1 = [p.x + p.length_mm for p in placements]
        ys0 = [p.y for p in placements]
        ys1 = [p.y + p.width_mm for p in placements]
        aligned = 0
        for i in range(n):
            hit = False
            for j in range(n):
                if i == j:
                    continue
                if (abs(xs0[i] - xs0[j]) <= tol or abs(xs0[i] - xs1[j]) <= tol
                        or abs(xs1[i] - xs0[j]) <= tol or abs(xs1[i] - xs1[j]) <= tol
                        or abs(ys0[i] - ys0[j]) <= tol or abs(ys0[i] - ys1[j]) <= tol
                        or abs(ys1[i] - ys0[j]) <= tol or abs(ys1[i] - ys1[j]) <= tol):
                    hit = True
                    break
            if hit:
                aligned += 1
        return 1.0 - aligned / n, False, {"aligned_pieces": aligned, "placed": n}

    if eff == "pref_low_door_side_height":
        door = [p for p in placements if (p.x + p.length_mm / 2.0) >= 0.6 * L]
        if not door:
            return 0.5, True, {"reason": "NO_DOOR_HALF_PIECES"}
        top = max(p.z + p.height_mm for p in door)
        return _clamp01(top / H), False, {"door_half_max_height_mm": round(top, 1)}

    if eff == "pref_big_heavy_low":
        if not has_mass:
            return 0.5, True, {"reason": "NO_MASS_EVIDENCE"}
        num = den = 0.0
        for p, m in known_mass:
            vol = max(1.0, p.length_mm * p.width_mm * p.height_mm)
            w = m * vol
            num += w * (p.z + p.height_mm / 2.0)
            den += w
        if den <= 0:
            return 0.5, True, {"reason": "NO_MASS_EVIDENCE"}
        cog = num / den
        return _clamp01(cog / H), False, {"volume_mass_cog_z_mm": round(cog, 2)}

    if eff == "pref_big_inside_small_door":
        tot = sum(max(1.0, p.length_mm * p.width_mm * p.height_mm) for p in placements)
        mean_xc = sum(max(1.0, p.length_mm * p.width_mm * p.height_mm)
                      * (p.x + p.length_mm / 2.0) for p in placements) / max(1.0, tot)
        return _clamp01(mean_xc / L), False, {"volume_weighted_center_x_mm": round(mean_xc, 2)}

    if eff in ("pref_heavy_front", "pref_heavy_door"):
        if not has_mass:
            return 0.5, True, {"reason": "NO_MASS_EVIDENCE"}
        cx = sum(m * (p.x + p.length_mm / 2.0) for p, m in known_mass) / total_mass
        ratio = _clamp01(cx / L)
        cost = ratio if eff == "pref_heavy_front" else 1.0 - ratio
        return cost, False, {"mass_cog_x_mm": round(cx, 2)}

    if eff == "pref_lateral_balance":
        if not has_mass:
            return 0.5, True, {"reason": "NO_MASS_EVIDENCE"}
        cy = sum(m * (p.y + p.width_mm / 2.0) for p, m in known_mass) / total_mass
        return _clamp01(abs(cy - W / 2.0) / (W / 2.0)), False, {"mass_cog_y_mm": round(cy, 2)}

    if eff == "pref_longitudinal_balance":
        if not has_mass:
            return 0.5, True, {"reason": "NO_MASS_EVIDENCE"}
        cx = sum(m * (p.x + p.length_mm / 2.0) for p, m in known_mass) / total_mass
        return _clamp01(abs(cx - L / 2.0) / (L / 2.0)), False, {"mass_cog_x_mm": round(cx, 2)}

    if eff == "pref_dense_bottom":
        if not has_mass:
            return 0.5, True, {"reason": "NO_MASS_EVIDENCE"}
        num = den = 0.0
        for p, m in known_mass:
            vol = max(1.0, p.length_mm * p.width_mm * p.height_mm)
            dens = m / vol
            num += dens * (p.z + p.height_mm / 2.0)
            den += dens
        if den <= 0:
            return 0.5, True, {"reason": "NO_MASS_EVIDENCE"}
        return _clamp01((num / den) / H), False, {"density_weighted_z_mm": round(num / den, 2)}

    if eff == "pref_light_on_top":
        if not has_mass:
            return 0.5, True, {"reason": "NO_MASS_EVIDENCE"}
        pairs = _stacked_pairs(placements, H)
        if not pairs:
            return 0.5, True, {"reason": "NO_STACKED_PAIRS"}
        bad = total = 0
        for lower, upper in pairs:
            ml = masses.get(lower.cargo_id)
            mu = masses.get(upper.cargo_id)
            if ml is None or mu is None:
                continue
            total += 1
            if mu > ml + 1e-9:
                bad += 1
        if total == 0:
            return 0.5, True, {"reason": "NO_MASS_EVIDENCE"}
        return bad / total, False, {"heavy_over_light_pairs": bad, "stacked_pairs": total}

    if eff == "pref_no_press_fragile":
        fragile_placed = [p for p in placements if fragile_flags.get(p.cargo_id) is True]
        if not fragile_placed:
            return 0.5, True, {"reason": "NO_FRAGILE_EVIDENCE"}
        pairs = _stacked_pairs(placements, H)
        pressed = {id(lower) for lower, _ in pairs if fragile_flags.get(lower.cargo_id) is True}
        return len(pressed) / len(fragile_placed), False, {
            "fragile_pressed": len(pressed), "fragile_placed": len(fragile_placed)}

    if eff == "pref_same_size_tower":
        pairs = _stacked_pairs(placements, H)
        if not pairs:
            return 0.5, True, {"reason": "NO_STACKED_PAIRS"}
        tol_l = max(5.0, 0.01 * L)
        tol_w = max(5.0, 0.01 * W)
        same = 0
        for lower, upper in pairs:
            l_same = abs(lower.length_mm - upper.length_mm) <= tol_l
            w_same = abs(lower.width_mm - upper.width_mm) <= tol_w
            if (l_same and w_same):
                same += 1
        return 1.0 - same / len(pairs), False, {"same_size_pairs": same, "stacked_pairs": len(pairs)}

    if eff == "pref_large_on_floor":
        vols = [(max(1.0, p.length_mm * p.width_mm * p.height_mm), p) for p in placements]
        vols.sort(key=lambda item: item[0], reverse=True)
        big = [item for item in vols[: max(1, (n + 1) // 2)]]
        on_floor = sum(1 for _, p in big if p.z <= 1.0)
        return 1.0 - on_floor / len(big), False, {"large_on_floor": on_floor, "large_total": len(big)}

    if eff == "pref_equal_layers":
        if not has_mass:
            return 0.5, True, {"reason": "NO_MASS_EVIDENCE"}
        per_tier: dict[int, float] = {}
        for p, m in known_mass:
            tier = int(getattr(p, "tier", 0) or 0)
            per_tier[tier] = per_tier.get(tier, 0.0) + m
        if len(per_tier) < 2:
            return 0.5, True, {"reason": "SINGLE_TIER"}
        vals = list(per_tier.values())
        mean = sum(vals) / len(vals)
        if mean <= 0:
            return 0.5, True, {"reason": "NO_MASS_EVIDENCE"}
        var = sum((v - mean) ** 2 for v in vals) / len(vals)
        return _clamp01(math.sqrt(var) / mean), False, {
            "tier_mass_kg": {str(k): round(v, 2) for k, v in sorted(per_tier.items())}}

    if eff == "pref_category_cluster":
        groups: dict[str, list[Any]] = {}
        for p in placements:
            row = rows_by_id.get(p.cargo_id) or {}
            key = next((str(row.get(k)) for k in ("category", "cargo_name", "description")
                        if row.get(k) not in (None, "")), f"__cargo__{p.cargo_id}")
            groups.setdefault(key, []).append(p)
        multi = [g for g in groups.values() if len(g) > 1]
        if not multi:
            return 0.5, True, {"reason": "NO_MULTI_ITEM_CATEGORY"}
        spreads = []
        for g in multi:
            cx = sum(p.x + p.length_mm / 2.0 for p in g) / len(g)
            cy = sum(p.y + p.width_mm / 2.0 for p in g) / len(g)
            spread = sum(math.hypot(p.x + p.length_mm / 2.0 - cx,
                                    p.y + p.width_mm / 2.0 - cy) for p in g) / len(g)
            spreads.append(_clamp01(spread / (diag / 2.0)))
        return sum(spreads) / len(spreads), False, {"multi_item_categories": len(multi)}

    if eff == "pref_priority_door":
        weights: list[tuple[float, float]] = []
        for p in placements:
            row = rows_by_id.get(p.cargo_id) or {}
            raw = None
            for key in ("priority", "unload_order", "delivery_order", "delivery_seq"):
                if row.get(key) not in (None, ""):
                    try:
                        raw = float(row[key])
                    except (TypeError, ValueError):
                        raw = None
                    break
            if raw is not None:
                weights.append((raw, p.x + p.length_mm / 2.0))
        if not weights:
            return 0.5, True, {"reason": "NO_PRIORITY_FIELD"}
        lo = min(w for w, _ in weights)
        hi = max(w for w, _ in weights)
        if hi <= lo:
            return 0.5, True, {"reason": "PRIORITY_CONSTANT"}
        num = sum(((w - lo + 1.0) * cx) for w, cx in weights)
        den = sum((w - lo + 1.0) for w, _ in weights)
        ratio = _clamp01((num / den) / L)
        # Higher priority should sit closer to the door (large x).
        return 1.0 - ratio, False, {"priority_weighted_center_x_ratio": round(ratio, 4)}

    if eff == "pref_tall_wall":
        heights = sorted(p.height_mm for p in placements)
        med = heights[len(heights) // 2]
        tall = [p for p in placements if p.height_mm >= med]
        if not tall:
            return 0.5, True, {"reason": "NO_TALL_PIECES"}
        hit = sum(1 for p in tall if touch_walls(p) >= 1)
        return 1.0 - hit / len(tall), False, {"tall_on_wall": hit, "tall_total": len(tall)}

    if eff == "pref_supported_full":
        elevated = [p for p in placements if p.z > 1.0]
        if not elevated:
            return 0.0, False, {"elevated_pieces": 0}
        tol = max(2.0, 0.002 * H)
        bad = 0
        for p in elevated:
            x, y, z, l, w, h, _ = _geom(p)
            foot = max(1.0, l * w)
            support = 0.0
            for q in placements:
                if q is p:
                    continue
                qx, qy, qz, ql, qw, qh, _ = _geom(q)
                if abs((qz + qh) - z) > tol:
                    continue
                ox = _overlap_1d(x, x + l, qx, qx + ql)
                oy = _overlap_1d(y, y + w, qy, qy + qw)
                support += ox * oy
            if support / foot < 0.75:
                bad += 1
        return bad / len(elevated), False, {"under_supported": bad, "elevated_pieces": len(elevated)}

    if eff == "pref_heavy_bottom_half":
        if not has_mass:
            return 0.5, True, {"reason": "NO_MASS_EVIDENCE"}
        elevated = sum(m for p, m in known_mass if p.z > 1.0)
        return _clamp01(elevated / total_mass), False, {"elevated_mass_kg": round(elevated, 2)}

    if eff == "pref_uniform_tier_height":
        tops = [p.z + p.height_mm for p in placements]
        if len(tops) < 2:
            return 0.5, True, {"reason": "TOO_FEW_PLACEMENTS"}
        mean = sum(tops) / len(tops)
        var = sum((t - mean) ** 2 for t in tops) / len(tops)
        return _clamp01(math.sqrt(var) / H), False, {"tier_top_std_mm": round(math.sqrt(var), 2)}

    if eff == "pref_big_to_wall":
        tot = sum(max(1.0, p.length_mm * p.width_mm * p.height_mm) for p in placements)
        wall = sum(max(1.0, p.length_mm * p.width_mm * p.height_mm)
                   for p in placements if touch_walls(p) >= 1)
        return 1.0 - _clamp01(wall / max(1.0, tot)), False, {
            "wall_volume_share": round(wall / max(1.0, tot), 4)}

    if eff == "pref_stack_same_group":
        pairs = _stacked_pairs(placements, H)
        if not pairs:
            return 0.5, True, {"reason": "NO_STACKED_PAIRS"}

        def _key(pid: str) -> str:
            row = rows_by_id.get(pid) or {}
            for key in ("color_group", "category", "cargo_name", "description"):
                val = row.get(key)
                if val not in (None, ""):
                    return f"{key}:{val}"
            return f"__cargo__{pid}"

        same = sum(1 for lower, upper in pairs if _key(lower.cargo_id) == _key(upper.cargo_id))
        return 1.0 - same / len(pairs), False, {"same_group_pairs": same, "stacked_pairs": len(pairs)}

    if eff == "pref_avoid_tall_front":
        acc = 0.0
        for p in placements:
            xc = p.x + p.length_mm / 2.0
            acc += _clamp01(xc / L) * _clamp01((p.z + p.height_mm) / H)
        cost = _clamp01(acc / n)
        return cost, False, {"height_x_weighted_mean": round(cost, 4)}

    if eff == "pref_quadrant_balance":
        shares = [0.0, 0.0, 0.0, 0.0]
        if has_mass:
            for p, m in known_mass:
                q = (0 if (p.x + p.length_mm / 2.0) < L / 2.0 else 1) + \
                    (0 if (p.y + p.width_mm / 2.0) < W / 2.0 else 2)
                shares[q] += m
            base = total_mass
        else:
            for p in placements:
                q = (0 if (p.x + p.length_mm / 2.0) < L / 2.0 else 1) + \
                    (0 if (p.y + p.width_mm / 2.0) < W / 2.0 else 2)
                shares[q] += 1.0
            base = float(n)
        shares = [s / base for s in shares]
        return _clamp01(max(shares) - min(shares)), False, {"quadrant_shares": [round(s, 4) for s in shares]}

    if eff == "pref_heavy_not_top":
        if not has_mass:
            return 0.5, True, {"reason": "NO_MASS_EVIDENCE"}
        top_tier = max(int(getattr(p, "tier", 0) or 0) for p in placements)
        if top_tier < 1:
            return 0.5, True, {"reason": "SINGLE_TIER"}
        ms = sorted(m for _, m in known_mass)
        med = ms[len(ms) // 2]
        heavy = [(p, m) for p, m in known_mass if m >= med]
        if not heavy:
            return 0.5, True, {"reason": "NO_HEAVY_PIECES"}
        on_top = sum(1 for p, _ in heavy if int(getattr(p, "tier", 0) or 0) >= top_tier)
        return on_top / len(heavy), False, {"heavy_on_top_tier": on_top, "heavy_total": len(heavy)}

    return None


def preference_cost(
    candidate: Any,
    pref_rules: list[dict[str, Any]],
    rows_by_id: Mapping[str, Mapping[str, Any]],
    profile: Any,
) -> tuple[float, list[dict[str, Any]]]:
    """Compute a deterministic P2.5 preference cost (smaller is better).

    Only ``pref_*`` effects are handled here.  Rules without the necessary
    evidence (e.g. missing mass or fragile flags) score 0.5 neutral and are
    reported as ``neutral`` rather than fabricated as satisfied.
    """
    active = [r for r in (pref_rules or []) if r.get("effect") in PREF_EFFECTS]
    if not active:
        return 0.0, []
    placements = list(candidate.placements or [])
    metrics = candidate.metrics or {}
    # ContainerProfile uses internal_length_mm / internal_width_mm /
    # internal_height_mm; tolerate simple test doubles with plain *_mm names.
    L = max(1.0, float(
        getattr(profile, "internal_length_mm", None) or getattr(profile, "length_mm", 0) or 0.0))
    W = max(1.0, float(
        getattr(profile, "internal_width_mm", None) or getattr(profile, "width_mm", 0) or 0.0))
    H = max(1.0, float(
        getattr(profile, "internal_height_mm", None) or getattr(profile, "height_mm", 0) or 0.0))
    diag = math.hypot(L, W)

    fl = _clamp01(metrics.get("floor_utilization") or 0.0)
    vu = _clamp01(metrics.get("volume_utilization") or 0.0)
    tiers = max((int(getattr(p, "tier", 0) or 0) for p in placements), default=0)
    max_z = max((float(getattr(p, "top_z", 0) or 0) for p in placements), default=0.0)

    masses = {p.cargo_id: _row_mass(rows_by_id.get(p.cargo_id)) for p in placements}
    known_mass = [(p, masses[p.cargo_id]) for p in placements
                  if masses[p.cargo_id] is not None]
    total_mass = sum(m for _, m in known_mass)
    fragile_flags = {p.cargo_id: _is_fragile(rows_by_id.get(p.cargo_id)) for p in placements}

    details: list[dict[str, Any]] = []
    weighted = 0.0
    weight_sum = 0.0
    for rule in active:
        eff = rule["effect"]
        weight = max(1.0, float(rule.get("priority") or 50))
        cost = 0.5
        neutral = False
        evidence: dict[str, Any] = {}

        if eff == "pref_dense_packing":
            cost = 0.5 * (1.0 - fl) + 0.5 * (1.0 - vu)
            evidence = {"floor_utilization": fl, "volume_utilization": vu}
        elif eff == "pref_heavy_at_bottom":
            if total_mass > 0 and known_mass:
                cog_z = sum(m * (p.z + p.height_mm / 2.0) for p, m in known_mass) / total_mass
                cost = _clamp01(cog_z / H)
                evidence = {"mass_weighted_cog_z_mm": round(cog_z, 2),
                            "mass_evidence_count": len(known_mass),
                            "mass_evidence_total_kg": round(total_mass, 3)}
            else:
                neutral = True
                evidence = {"reason": "NO_MASS_EVIDENCE"}
        elif eff == "pref_fragile_on_top":
            marked = [(p, fragile_flags[p.cargo_id]) for p in placements
                      if fragile_flags[p.cargo_id] is True]
            declared = [v for v in fragile_flags.values() if v is not None]
            if marked and declared:
                mean_z = sum(p.z + p.height_mm / 2.0 for p, _ in marked) / len(marked)
                cost = 1.0 - _clamp01(mean_z / H)
                evidence = {"fragile_placed_count": len(marked),
                            "fragile_mean_center_z_mm": round(mean_z, 2)}
            else:
                neutral = True
                evidence = {"reason": "NO_FRAGILE_EVIDENCE"}
        elif eff == "pref_wall_hugging":
            eps = max(5.0, 0.005 * min(L, W))
            if placements:
                touching = sum(
                    1 for p in placements
                    if p.x <= eps or p.y <= eps
                    or p.x + p.length_mm >= L - eps or p.y + p.width_mm >= W - eps
                )
                cost = 1.0 - touching / len(placements)
                evidence = {"wall_touching_count": touching, "placed_count": len(placements)}
            else:
                neutral = True
        elif eff == "pref_weight_balance":
            if total_mass > 0 and known_mass:
                cx = sum(m * (p.x + p.length_mm / 2.0) for p, m in known_mass) / total_mass
                cy = sum(m * (p.y + p.width_mm / 2.0) for p, m in known_mass) / total_mass
                offset = math.hypot(cx - L / 2.0, cy - W / 2.0) / (diag / 2.0)
                cost = _clamp01(offset)
                evidence = {"mass_cog_x_mm": round(cx, 2), "mass_cog_y_mm": round(cy, 2),
                            "normalized_offset": round(cost, 4)}
            else:
                neutral = True
                evidence = {"reason": "NO_MASS_EVIDENCE"}
        elif eff == "pref_group_together":
            groups: dict[str, list[Any]] = {}
            for p in placements:
                groups.setdefault(_row_group(rows_by_id.get(p.cargo_id), p.cargo_id), []).append(p)
            multi = [g for g in groups.values() if len(g) > 1]
            if multi:
                spreads = []
                for g in multi:
                    cx = sum(p.x + p.length_mm / 2.0 for p in g) / len(g)
                    cy = sum(p.y + p.width_mm / 2.0 for p in g) / len(g)
                    spread = sum(math.hypot(p.x + p.length_mm / 2.0 - cx,
                                            p.y + p.width_mm / 2.0 - cy) for p in g) / len(g)
                    spreads.append(_clamp01(spread / (diag / 2.0)))
                cost = sum(spreads) / len(spreads)
                evidence = {"multi_item_groups": len(multi), "mean_spread": round(cost, 4)}
            else:
                neutral = True
                evidence = {"reason": "NO_MULTI_ITEM_GROUP"}
        elif eff == "pref_low_handling":
            cost = 0.7 * _clamp01(tiers / 4.0) + 0.3 * _clamp01(max_z / H)
            evidence = {"tiers": tiers, "max_height_mm": round(max_z, 2)}
        else:
            extra = _extra_pref_cost(
                eff, placements, L, W, H, diag, rows_by_id, metrics,
                masses, known_mass, total_mass, fragile_flags)
            if extra is None:
                neutral = True
                evidence = {"reason": "UNKNOWN_PREFERENCE_EFFECT"}
            else:
                cost, neutral, evidence = extra

        weighted += weight * cost
        weight_sum += weight
        details.append({
            "rule_id": rule.get("rule_id"),
            "action": rule.get("action"),
            "effect": eff,
            "priority": weight,
            "cost": None if neutral else round(cost, 6),
            "neutral": bool(neutral),
            "evidence": evidence,
        })

    total = (weighted / weight_sum) if weight_sum > 0 else 0.0
    return round(total, 6), details


def preference_rules_from_compile(compiled: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Read the Compiler-emitted preference rules (no parallel config)."""
    if not compiled:
        return []
    opts = compiled.get("solver_options") or {}
    raw = opts.get("preference_rules") or []
    out: list[dict[str, Any]] = []
    for item in raw:
        if isinstance(item, dict) and item.get("effect") in PREF_EFFECTS:
            out.append(dict(item))
    return out
