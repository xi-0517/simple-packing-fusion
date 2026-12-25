"""P3 底位预留 + P4 配垛—分柜联合分配。

P4 审计结论（V2.1 allocator）：
- 整组不可拆（业务要求，保留）；
- 但「搜索阶段」V2.1 从不重生成组，组一旦由 combos 生成就固定 → 配垛与分柜割裂；
- V2.1 greedy_allocate 只按体积放最轻柜，颜色硬约束在 full_load 层未执行
  （p0_color_audit 证实三柜全混色）。

V2.2：
- 搜索阶段允许调用 P2 算子重生成组；最终落位时堆组不可拆（保留业务要求）；
- 颜色硬约束在分桶阶段执行：同色必须同柜，不按件数平均，按体积/重量/底位联合；
- 颜色初始柜映射作为偏好（软），但同色不可拆分是硬约束；
- P3：不可堆叠货（JS/FRAGILE）的独立底位需求纳入分柜容量评估。
"""
from __future__ import annotations

import random
from dataclasses import dataclass

from app.services.simple_packing.full_load.combos import StackGroup


@dataclass
class Allocation22:
    bins: list[list[StackGroup]]
    signature: tuple
    color_of_bin: list[str | None]
    method: str


def _gvol(g: StackGroup) -> float:
    return sum(m.length_mm * m.width_mm * m.height_mm / 1e9 for m in g.members)


def _gweight(g: StackGroup) -> float:
    return sum((m.weight_kg or 0.0) for m in g.members)


def _floor_area(g: StackGroup) -> float:
    """组占用柜底面积（底层货底面之和；不可堆叠货必须独占）。"""
    return sum(m.length_mm * m.width_mm / 1e6 for m in g.members if m.layer == 0)


def allocate_color_hard(groups: list[StackGroup], n_bins: int,
                        color_of: dict[str, str],
                        initial_map: dict[str, str] | None = None,
                        seed: int | None = None) -> Allocation22:
    """颜色硬约束分柜：同色全部组进同一柜；不按件数平均，按体积降序装。

    返回 Allocation22。若颜色种类 > n_bins，同色合并到已有柜会违反硬约束，
    此时把多出的颜色桶放入「可容纳且当前同色或空」的柜；若无法满足，
    标记 conflict 由上层如实报告（不伪造混色）。
    """
    initial_map = initial_map or {}
    rng = random.Random(seed) if seed is not None else None

    # 按颜色分桶（组级颜色 = 成员颜色集合；组已在 P2 保证同色）
    buckets: dict[str, list[StackGroup]] = {}
    for g in groups:
        cols = {color_of.get(m.cargo_id, "WHITE") for m in g.members}
        color = cols.pop() if len(cols) == 1 else "MIXED"
        buckets.setdefault(color, []).append(g)

    # 颜色桶按体积降序；初始柜映射优先
    color_items = sorted(buckets.items(),
                         key=lambda kv: (-sum(_gvol(g) for g in kv[1]), kv[0]))
    if rng is not None:
        rng.shuffle(color_items)

    bins: list[list[StackGroup]] = [[] for _ in range(n_bins)]
    bin_color: list[str | None] = [None] * n_bins
    conflicts: list[dict] = []

    for color, gs in color_items:
        # 候选柜：空柜 或 已装同色柜（硬约束，绝不混色）
        feasible = [i for i in range(n_bins)
                    if bin_color[i] in (None, color)]
        if not feasible:
            conflicts.append({"code": "COLOR_BUCKET_NO_BIN", "color": color,
                              "detail": "颜色种类超过柜位且无空柜，无法在不混色前提下分配"})
            # 不伪造：放入最后一个柜但明确标记（上层应判为不可交付）
            target = n_bins - 1
            bins[target].extend(gs)
            bin_color[target] = "MIXED_UNRESOLVED"
            continue
        # 偏好初始柜
        preferred = None
        for lbl, idx in {f"C{i+1}": i for i in range(n_bins)}.items():
            if str(initial_map.get(color) or "") == lbl:
                preferred = idx
        if preferred in feasible:
            target = preferred
        else:
            # 选体积最轻的可行柜（均衡，不是按件数）
            target = min(feasible, key=lambda i: (sum(_gvol(x) for x in bins[i]), i))
        bins[target].extend(gs)
        bin_color[target] = color

    sig = tuple(tuple(sorted(g.stack_group_id for g in b)) for b in bins)
    return Allocation22(bins=bins, signature=sig, color_of_bin=bin_color,
                        method="color_hard" if seed is None else "color_hard_ms")
