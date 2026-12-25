"""多柜联合分配 + Multi-Start / ALNS 重排。

不按 Excel 行号切三段；按规则组整组不可拆、颜色桶、体积/重量/尺寸匹配联合分配。
落位复用现有 production Solver（plan_multi_container），本模块只做分配与搜索控制。
"""

from __future__ import annotations

import random
import time
from collections import Counter
from dataclasses import dataclass
from typing import Any, Callable

from ..full_load.combos import StackGroup


@dataclass
class Allocation:
    bins: list[list[StackGroup]]
    signature: tuple
    method: str
    seed: int | None = None


def _group_volume(g: StackGroup) -> float:
    return sum(m.length_mm * m.width_mm * m.height_mm / 1e9 for m in g.members)


def _group_weight(g: StackGroup) -> float:
    return sum((m.weight_kg or 0.0) for m in g.members)


def _needs_floor(g: StackGroup) -> int:
    """禁堆件必须先拿到底面，否则会被后来的垛占满地面而未装。"""
    return 1 if any(m.max_layers == 1 for m in g.members) else 0


def _default_group_key(g: StackGroup) -> tuple:
    return (-_needs_floor(g), -_group_volume(g), g.stack_group_id)


def _default_name(g: StackGroup) -> str:
    """一个规则组的品名：取组内多数票，平票按字典序，保证确定性。"""
    names = Counter((m.name or m.cargo_id).strip() for m in g.members)
    if not names:
        return ""
    top = max(names.values())
    return sorted(n for n, c in names.items() if c == top)[0]


def _choose_bin(g: StackGroup, bins: list[list[StackGroup]], volumes: list[float],
                capacities: list[float], name_of: Callable[[StackGroup], str],
                prefer_same_name: bool,
                weights: list[float] | None = None,
                payloads: list[float] | None = None,
                fill_mode: str = "balance") -> int:
    """选柜：同品名优先同箱，但以容量可行性为先，最后才退回体积均衡。

    可行性同时看体积与**载重**：只看体积会把整柜塞到超重，Solver 落完位再报
    ``PAYLOAD_EXCEEDED``——那时已经无法回头。载重上限来自柜型档案，不是常数。

    ``fill_mode`` 只影响"往哪个柜放"，不改任何客户规则：

    - ``balance``（默认，历史口径）：选当前体积最小的柜，四柜用量拉平。
    - ``largest_first``：容量最大的柜优先装满，装不下才溢出到小柜。
      混合柜型（如 1×40GP + 3×20GP）必须用这个：均衡装载会让 40GP
      只装到三成、20GP 又塞不下大件，空间整体浪费。
    """
    volume = _group_volume(g)
    mass = _group_weight(g)
    weights = weights if weights is not None else [0.0] * len(bins)
    payloads = payloads if payloads is not None else [float("inf")] * len(bins)
    big_first = fill_mode == "largest_first"

    def fits(i: int) -> bool:
        if volumes[i] + volume > capacities[i] * 0.98:
            return False
        return weights[i] + mass <= payloads[i] * 0.999

    if prefer_same_name:
        name = name_of(g)
        same_name = [(i, sum(_group_volume(x) for x in b if name_of(x) == name))
                     for i, b in enumerate(bins)]
        feasible = [i for i, same_volume in same_name
                    if same_volume > 0 and fits(i)]
        if feasible:
            if big_first:
                return min(feasible, key=lambda i: (-same_name[i][1],
                                                    -capacities[i], i))
            return min(feasible, key=lambda i: (-same_name[i][1], volumes[i], i))
    room = [i for i in range(len(bins)) if fits(i)]
    if room:
        if big_first:
            # 容量降序；容量相同再比已用体积，保证确定性。
            return min(room, key=lambda i: (-capacities[i], volumes[i], i))
        return min(room, key=lambda i: (volumes[i], i))
    # 全都装不下时仍要给出一个柜：退回到"余量最大"的那个，让超载在验证阶段
    # 以 PAYLOAD_EXCEEDED / 未装件的形式暴露，而不是被悄悄吞掉。
    return max(range(len(bins)), key=lambda i: (payloads[i] - weights[i], capacities[i] - volumes[i], -i))


def greedy_allocate(groups: list[StackGroup], n_bins: int, *,
                    key: Callable[[StackGroup], tuple] | None = None,
                    seed: int | None = None,
                    bin_capacities: list[float] | None = None,
                    group_name: Callable[[StackGroup], str] | None = None,
                    prefer_same_name: bool = False,
                    bin_payloads: list[float] | None = None,
                    fill_mode: str = "balance") -> Allocation:
    """整组不可拆；默认按体积均衡，开启偏好时同名货优先落同一柜。

    ``fill_mode="largest_first"`` 时改为容量大的柜优先装满——混合柜型必须
    用这个，否则 40GP 会被均衡逻辑浪费掉。默认 ``balance`` 保持历史结果。
    """
    rng = random.Random(seed) if seed is not None else None
    bins: list[list[StackGroup]] = [[] for _ in range(n_bins)]
    name_of = group_name or _default_name
    capacities = list(bin_capacities or [float("inf")] * n_bins)
    payloads = list(bin_payloads or [float("inf")] * n_bins)
    volumes = [0.0] * n_bins
    weights = [0.0] * n_bins
    order = sorted(groups, key=key or (lambda g: (-_group_volume(g), g.stack_group_id)))
    if rng is not None:
        # Multi-Start 扰动只改搜索顺序；同名组仍保持相邻，避免偏好被随机打散。
        jitter = {g.stack_group_id: rng.random() for g in order}
        order = sorted(order, key=lambda g: (
            (name_of(g), jitter[g.stack_group_id]) if prefer_same_name
            else (jitter[g.stack_group_id],)))
    for g in order:
        idx = _choose_bin(g, bins, volumes, capacities, name_of, prefer_same_name,
                          weights, payloads, fill_mode)
        bins[idx].append(g)
        volumes[idx] += _group_volume(g)
        weights[idx] += _group_weight(g)
    sig = tuple(tuple(sorted(x.stack_group_id for x in b)) for b in bins)
    return Allocation(bins=bins, signature=sig,
                      method="greedy" if seed is None else "multistart",
                      seed=seed)


def alns_reallocate(best: Allocation, groups: list[StackGroup], n_bins: int,
                    iterations: int, seconds: float,
                    evaluate: Callable[[Allocation], float],
                    seed: int = 20261121,
                    *,
                    bin_capacities: list[float] | None = None,
                    group_name: Callable[[StackGroup], str] | None = None,
                    prefer_same_name: bool = False,
                    bin_payloads: list[float] | None = None) -> tuple[Allocation, dict]:
    """ALNS：整组 remove + 重新 insert，保留最佳；评估失败不覆盖。"""
    rng = random.Random(seed)
    t0 = time.perf_counter()
    current = Allocation(
        bins=[list(b) for b in best.bins], signature=best.signature,
        method="alns", seed=seed,
    )
    best_score = evaluate(current)
    best_copy = Allocation(
        bins=[list(b) for b in current.bins], signature=current.signature,
        method="alns", seed=seed,
    )
    accepted = 0; improved = 0; tried = 0
    for _ in range(iterations):
        if time.perf_counter() - t0 > seconds:
            break
        cand_bins = [list(b) for b in current.bins]
        # 随机移除 1–2 组（跨柜调整）
        flat = [(i, j) for i, b in enumerate(cand_bins) for j in range(len(b))]
        if not flat:
            break
        k = min(len(flat), rng.randint(1, 2))
        removed = []
        for _ in range(k):
            i, j = rng.choice(flat)
            removed.append(cand_bins[i].pop(j))
            flat = [(ii, jj) for ii, b in enumerate(cand_bins) for jj in range(len(b))]
            if not flat:
                break
        name_of = group_name or _default_name
        capacities = list(bin_capacities or [float("inf")] * n_bins)
        payloads = list(bin_payloads or [float("inf")] * n_bins)
        for g in removed:
            volumes = [sum(_group_volume(x) for x in b) for b in cand_bins]
            weights = [sum(_group_weight(x) for x in b) for b in cand_bins]
            idx = _choose_bin(g, cand_bins, volumes, capacities, name_of, prefer_same_name,
                              weights, payloads)
            cand_bins[idx].append(g)
        sig = tuple(tuple(sorted(x.stack_group_id for x in b)) for b in cand_bins)
        cand = Allocation(bins=cand_bins, signature=sig, method="alns", seed=seed)
        tried += 1
        score = evaluate(cand)
        if score > best_score:
            best_score = score
            best_copy = Allocation(
                bins=[list(b) for b in cand_bins], signature=sig,
                method="alns", seed=seed,
            )
            improved += 1
        # 接受略差解以跳出局部最优（仅搜索控制，不改规则）
        if score >= best_score * 0.97:
            current = cand
            accepted += 1
    report = {
        "iterations_requested": iterations, "tried": tried,
        "accepted": accepted, "improved": improved,
        "elapsed_seconds": round(time.perf_counter() - t0, 3),
        "best_score": round(best_score, 6),
    }
    return best_copy, report


def optimise(groups: list[StackGroup], n_bins: int,
             evaluate: Callable[[Allocation], float],
             options: dict | None = None,
             *,
             bin_capacities: list[float] | None = None,
             group_name: Callable[[StackGroup], str] | None = None,
             group_key: Callable[[StackGroup], tuple] | None = None,
             prefer_same_name: bool = False,
             bin_payloads: list[float] | None = None) -> tuple[Allocation, dict]:
    """Multi-Start + ALNS 统一入口，带总耗时预算。

    Each evaluation invokes the production Solver once per bin.  A budget keeps
    the HTTP call below the browser's 60-second timeout; stopping early is a
    search-control decision recorded in the report, never a change to rules or
    to a placed carton.
    """
    opts = options or {}
    starts = int(opts.get("multistart_starts", 6))
    alns_iters = int(opts.get("alns_iterations", 60))
    alns_seconds = float(opts.get("alns_seconds", 45.0))
    budget = float(opts.get("time_budget_seconds", 45.0))
    t0 = time.perf_counter()
    best: Allocation | None = None
    best_score = -1e18
    start_reports = []
    truncated = False
    for i in range(starts):
        if i and time.perf_counter() - t0 >= budget:
            truncated = True
            break
        seed = 20261121 + i if i else None
        alloc = greedy_allocate(
            groups, n_bins, key=group_key, seed=seed, bin_capacities=bin_capacities,
            group_name=group_name, prefer_same_name=prefer_same_name,
            bin_payloads=bin_payloads)
        score = evaluate(alloc)
        start_reports.append({"start": i, "seed": seed, "score": round(score, 4)})
        if score > best_score:
            best_score = score; best = alloc
    assert best is not None
    remaining = budget - (time.perf_counter() - t0)
    if remaining > 0 and alns_iters > 0 and alns_seconds > 0:
        refined, alns_report = alns_reallocate(
            best, groups, n_bins, alns_iters, min(alns_seconds, remaining), evaluate,
            seed=int(opts.get("alns_seed", 20261121)),
            bin_capacities=bin_capacities, group_name=group_name,
            prefer_same_name=prefer_same_name, bin_payloads=bin_payloads,
        )
    else:
        if remaining <= 0:
            truncated = True
        refined = best
        alns_report = {"iterations_requested": alns_iters, "tried": 0,
                       "accepted": 0, "improved": 0, "elapsed_seconds": 0.0,
                       "best_score": round(best_score, 6), "skipped": True}
    return refined, {
        "multistart": start_reports, "alns": alns_report,
        "best_score": round(max(best_score, alns_report["best_score"]), 4),
        "elapsed_seconds": round(time.perf_counter() - t0, 3),
        "time_budget_seconds": budget, "truncated_by_budget": truncated,
    }


# ---------------------------------------------------------------------------
# Gate 10 · 策略组合（并列 Shadow，不替换 optimise 的任何既有行为）
# ---------------------------------------------------------------------------
#
# 归因实验（reports/智能装柜工作站升级/gate10/gate10_attribution.py）在这一组
# 输入上得到的事实：
#   A  无 order_key、无 search_seeds          → 79/80
#   B  只改 package 排序（randomized 20269022）→ 79/80（与 A 逐位相同）
#   C  只传 search_seeds=[20269022]*3          → 80/80
#   D  两者都给                                → 80/80
# 所以真正有效的搜索控制是**柜位随机种子**，package 排序是噪声。原因是
# ``n_layer`` 的 seeded restarts 只在 ``len(best_placements) < total_layers``
# 时才跑（n_layer.py:1487），排序本身改变不了"这一柜塞不塞得满"。
#
# 因此这里的策略轴是「柜位种子 × 种子投射方式 × 组分配顺序」，每一条都必须
# 能落到不同的 (allocation, slot_seeds) 组合上，靠去重而不是靠多给几个数字。


@dataclass(frozen=True)
class StrategySpec:
    """一条候选的搜索控制组合；不含任何客户规则，只影响"怎么试"。"""

    strategy_id: str
    order: str = "max_volume_first"   # "max_volume_first" | "randomized"
    slot_mode: str = "none"           # "none" | "targeted" | "offset"
    seed: int | None = None
    label: str = ""
    #: "baseline" = 直接复用生产已算完的那份柜位分配（只换种子）；
    #: "greedy"   = 自己再跑一次贪心分配（换的是分配本身）。
    allocation: str = "greedy"
    #: "balance" = 历史口径（四柜用量拉平）；
    #: "largest_first" = 大柜优先装满，混合柜型必须用这个。
    fill_mode: str = "balance"

    def slot_seeds(self, n_bins: int) -> list[int] | None:
        """一柜一个种子；None 表示保持生产历史的单一种子行为。"""
        if self.slot_mode == "none" or self.seed is None:
            return None
        if self.slot_mode == "targeted":
            return [int(self.seed)] * n_bins
        return [int(self.seed) + i for i in range(n_bins)]


#: 与 v32/portfolio.py::DEFAULT_SEED_POOL 同源的已知良好种子，不另造一套。
DEFAULT_PORTFOLIO_SEEDS: tuple[int, ...] = (20269022, 20284860, 20324455)


def default_strategy_specs(seeds: tuple[int, ...] | None = None,
                           *, max_specs: int = 9,
                           include_baseline_allocation: bool = True) -> list[StrategySpec]:
    """有限的默认组合。

    ``include_baseline_allocation=True`` 时**第 0 条直接复用生产分配**：
    因为生产结果来自 ``optimise()``（Multi-Start + ALNS + fill_repair）搜索出的
    某一份分配，而裸 ``greedy_allocate`` 只是它评估过的其中一份。若拿裸贪心当
    基准，"多策略有没有变好"会被分配本身的差异污染，归因就错了。

    其余各条只换种子／只换分配／只换顺序，每次只动一个轴，便于逐条归因。
    """
    pool = tuple(seeds or DEFAULT_PORTFOLIO_SEEDS)
    specs: list[StrategySpec] = []
    if include_baseline_allocation:
        specs.append(StrategySpec(
            "S0_baseline_allocation", "max_volume_first", "none", None,
            "生产已算完的那份分配 + 生产历史种子（应与 result 完全一致）",
            allocation="baseline"))
    for seed in pool:
        specs.append(StrategySpec(
            f"S{len(specs)}_baseline_alloc_targeted_{seed}",
            "max_volume_first", "targeted", seed,
            "沿用生产分配，只把同一 seed 打到每个柜位（v32/portfolio targeted 口径）",
            allocation="baseline" if include_baseline_allocation else "greedy"))
    if include_baseline_allocation:
        specs.append(StrategySpec(
            f"S{len(specs)}_baseline_alloc_offset_{pool[0]}",
            "max_volume_first", "offset", pool[0],
            "沿用生产分配，逐柜 seed+i 偏移",
            allocation="baseline"))
    specs.append(StrategySpec(
        f"S{len(specs)}_greedy_targeted_{pool[0]}", "max_volume_first", "targeted", pool[0],
        "换一份贪心分配 + targeted 种子（分配轴）"))
    specs.append(StrategySpec(
        f"S{len(specs)}_greedy_order_random_{pool[0]}", "randomized", "targeted", pool[0],
        "组分配顺序随机化 + targeted 种子（顺序轴）"))
    # 混合柜型（1×40GP + 3×20GP）专用：均衡装载会把大柜浪费掉。
    # 单一柜型下这两条与上面等价，会被 portfolio_candidates 的签名去重跳过。
    specs.append(StrategySpec(
        f"S{len(specs)}_greedy_largest_first_{pool[0]}", "max_volume_first",
        "targeted", pool[0],
        "大柜优先装满再溢出小柜（混合柜型必需）",
        fill_mode="largest_first"))
    specs.append(StrategySpec(
        f"S{len(specs)}_greedy_largest_first_random_{pool[1]}", "randomized",
        "targeted", pool[1],
        "大柜优先 + 组顺序随机化",
        fill_mode="largest_first"))
    return specs[:max_specs]


def portfolio_candidates(
    groups: list[StackGroup], n_bins: int,
    evaluate: Callable[[Allocation, list[int] | None], dict],
    specs: list[StrategySpec],
    *,
    seconds: float = 25.0,
    bin_capacities: list[float] | None = None,
    group_name: Callable[[StackGroup], str] | None = None,
    group_key: Callable[[StackGroup], tuple] | None = None,
    prefer_same_name: bool = False,
    bin_payloads: list[float] | None = None,
    baseline_alloc: Allocation | None = None,
    baseline_solved: dict | None = None,
) -> tuple[list[dict], dict]:
    """逐条策略各解一次，按真实布局去重后返回候选列表。

    ``evaluate(alloc, slot_seeds)`` 由调用方提供，必须返回至少
    ``{"score": float, "layout_key": hashable, ...候选摘要}``。
    本函数只做"策略枚举 + 去重 + 预算 + 排序"，不判断合规性——
    合规性一律由调用方在每次求解内跑 Validator 得出。

    ``baseline_alloc`` / ``baseline_solved`` 给定时，``allocation="baseline"``
    且 ``slot_mode="none"`` 的那条直接复用生产结果，不再重复求解一次 Solver。
    """
    t0 = time.perf_counter()
    tried: set[tuple] = set()
    seen_layout: dict[Any, str] = {}
    records: list[dict] = []
    skipped_duplicate = 0
    truncated = False
    for spec in specs:
        if seconds <= 0:
            truncated = True
            break
        if records and (time.perf_counter() - t0) >= seconds:
            truncated = True
            break
        slot_seeds = spec.slot_seeds(n_bins)
        if spec.allocation == "baseline":
            if baseline_alloc is None:
                continue
            alloc = baseline_alloc
        else:
            gseed = spec.seed if spec.order == "randomized" else None
            alloc = greedy_allocate(
                groups, n_bins,
                key=(group_key if spec.order != "randomized" else None),
                seed=gseed, bin_capacities=bin_capacities,
                group_name=group_name, prefer_same_name=prefer_same_name,
                bin_payloads=bin_payloads, fill_mode=spec.fill_mode)
        dedup = (alloc.signature, tuple(slot_seeds) if slot_seeds else None)
        if dedup in tried:
            skipped_duplicate += 1
            continue
        tried.add(dedup)
        t1 = time.perf_counter()
        reuse = (baseline_solved is not None and slot_seeds is None
                 and alloc is baseline_alloc)
        solved = dict(baseline_solved) if reuse else evaluate(alloc, slot_seeds)
        layout_key = solved.get("layout_key")
        if layout_key is not None and layout_key in seen_layout:
            # 同一条落位结果换了个策略名 —— 必须如实合并，不能让"候选变多"
            # 来自改名而不是来自真实差异。
            skipped_duplicate += 1
            continue
        if layout_key is not None:
            seen_layout[layout_key] = spec.strategy_id
        record = {
            "strategy_id": spec.strategy_id,
            "strategy_label": spec.label,
            "order": spec.order,
            "slot_mode": spec.slot_mode,
            "seed": spec.seed,
            "slot_seeds": slot_seeds,
            "allocation_source": spec.allocation,
            "fill_mode": spec.fill_mode,
            "reused_production_result": bool(reuse),
            "elapsed_seconds": (0.0 if reuse else round(time.perf_counter() - t1, 3)),
            "allocation": [
                {"slot": i,
                 "stack_group_ids": [g.stack_group_id for g in b],
                 "cargo_ids": [m.cargo_id for g in b for m in g.members]}
                for i, b in enumerate(alloc.bins)
            ],
        }
        record.update({k: v for k, v in solved.items() if k != "layout_key"})
        records.append(record)
    records.sort(key=lambda r: float(r.get("score") or 0.0), reverse=True)
    report = {
        "specs_requested": len(specs),
        "specs_evaluated": len(records),
        "skipped_duplicate": skipped_duplicate,
        "elapsed_seconds": round(time.perf_counter() - t0, 3),
        "time_budget_seconds": seconds,
        "truncated_by_budget": truncated,
        "distinct_layouts": len(seen_layout),
    }
    return records, report
