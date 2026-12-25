"""V2.2 主编排：规则解析 → 多候选配垛 → P2 重建 → P4 联合分柜 →
生产 Solver 落位 → 独立 Validator → 未装原因追踪。Shadow，不写库。

固定输入 SHA / 规则快照由调用方提供并透传；本模块不擅自改任何规则或柜型。
"""
from __future__ import annotations

import random
import sys
import time
import uuid
from copy import deepcopy
from pathlib import Path

from . import MODULE_ID, RULE_VERSION
from .matcher import build_candidates, max_pair_matching, pairs_to_groups
from .operators import OPERATORS
from .allocator import allocate_color_hard, _gvol

_BACKEND = Path(__file__).resolve().parents[3]
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

from app.services.simple_packing.full_load.engine import _cargo_objects, _to_solver_packages  # noqa: E402


def _solve_bins(alloc, solver_pkgs, profile, codes):
    from app.services.loading.v32.adapter import solve_candidate, constraints_from_profile
    by_id = {p.cargo_id: p for p in solver_pkgs}
    cons = constraints_from_profile(profile)
    placed = 0; total = 0; occupy = 0.0; violations = 0
    per_bin = []
    for idx, bucket in enumerate(alloc.bins):
        ids = [m.cargo_id for g in bucket for m in g.members]
        pkgs = [by_id[i] for i in ids if i in by_id]
        if not pkgs:
            per_bin.append({"slot": idx, "placed": 0, "count": 0})
            continue
        cand, _ = solve_candidate(
            name=f"v22-slot-{idx}", method="full_load_v22",
            packages=pkgs, profile=profile or {},
            container_codes=[codes[idx] if idx < len(codes) else "20GP"])
        v = cand.verify(cons, stack_trial=True)
        placed += cand.placed_count; total += cand.total_count
        occupy += cand.placed_volume_m3
        violations += len(v.hard_error_codes) + len(v.customer_error_codes)
        per_bin.append({"slot": idx, "placed": cand.placed_count, "count": cand.total_count,
                        "volume_m3": round(cand.placed_volume_m3, 4),
                        "unplaced": cand.unplaced_ids,
                        "color": alloc.color_of_bin[idx] if idx < len(alloc.color_of_bin) else None,
                        "hard_errors": v.hard_error_codes,
                        "customer_errors": v.customer_error_codes})
    return {"placed": placed, "total": total, "occupy_m3": round(occupy, 4),
            "violations": violations, "per_bin": per_bin,
            "score": placed * 1e6 + occupy * 1e3 - violations * 1e9}


def solve_v22(packages: list[dict], *, profile: dict | None,
              profile_snapshot: dict | None,
              container_codes: list[str],
              color_of: dict[str, str] | None = None,
              options: dict | None = None,
              rows: list[dict] | None = None) -> dict:
    """V2.2 求解主入口。profile 由调用方加载并显式传入（不改 full_load 档案加载）。"""
    opts = options or {}
    prefixes = ((profile or {}).get("defaults") or {}).get("group_prefixes") or []
    cargos, cargo_warnings = _cargo_objects(packages, profile, prefixes)
    t0 = time.perf_counter()

    # 初始分色信息（需先于配垛：颜色硬约束在配垛阶段即生效，不混色）
    color_of = color_of or {}
    initial_map = ((profile or {}).get("defaults") or {}).get("color_initial_containers") or {}

    # P1 多候选配垛 + 有界回溯（同色约束内置）
    ctx = build_candidates(cargos, profile, color_of)
    matching = max_pair_matching(cargos, ctx,
                                 max_backtrack_nodes=int(opts.get("max_backtrack_nodes", 20000)))
    combo = pairs_to_groups(matching["pairs"], ctx, cargos)
    groups = combo["groups"]

    # P2 + P4 迭代闭环：算子重组 → 重新分柜 → Solver 评估，保留最优
    best_alloc = None; best_final = None; best_score = -1e18
    operator_log: list[dict] = []
    tries = int(opts.get("rebuild_rounds", 6))
    rng = random.Random(int(opts.get("search_seed", 20261124)))
    op_names = opts.get("operators") or ["StackDestroy", "PairExchange", "OrphanRepair",
                                         "FloorReserveRepair", "ColorGroupRebuild"]

    def evaluate(gs: list) -> tuple:
        alloc = allocate_color_hard(gs, len(container_codes), color_of, initial_map)
        final = _solve_bins(alloc, solver_pkgs, profile, container_codes)
        return alloc, final

    solver_pkgs = _to_solver_packages(cargos, profile, combo)

    # 基线
    a, f = evaluate(groups)
    best_alloc, best_final, best_score = a, f, f["score"]
    operator_log.append({"round": -1, "operator": "BASELINE", "score": f["score"],
                         "placed": f["placed"]})

    for r in range(tries):
        cur = deepcopy(groups)
        applied = []
        for op_name in op_names:
            fn = OPERATORS[op_name]
            if op_name == "StackDestroy":
                res = fn(cur, ctx["by_id"], combo["constraints"], rng)
            elif op_name in ("PairExchange", "OrphanRepair"):
                res = fn(cur, ctx["by_id"], combo["constraints"],
                         combo["hard_height_limit_mm"], rng)
            elif op_name == "FloorReserveRepair":
                res = fn(cur, ctx["by_id"], combo["constraints"])
            elif op_name == "ColorGroupRebuild":
                res = fn(cur, ctx["by_id"], color_of)
            else:
                continue
            cur = res["groups"]
            if res.get("changed"):
                applied.append({"op": op_name, "changed": res["changed"]})
        a, f = evaluate(cur)
        operator_log.append({"round": r, "applied": applied, "score": f["score"],
                             "placed": f["placed"]})
        if f["score"] > best_score:
            best_score = f["score"]; best_alloc = a; best_final = f

    result = {
        "module": MODULE_ID, "rule_version": RULE_VERSION,
        "result_id": f"FLV22-{uuid.uuid4().hex[:10]}",
        "stopped": False,
        "profile": {"profile_id": (profile_snapshot or {}).get("profile_id"),
                    "name": (profile_snapshot or {}).get("name")},
        "rule_snapshot": profile_snapshot,
        "request": {"container_codes": container_codes,
                    "options": opts, "color_groups": sorted(set(color_of.values()))},
        "cargo_count": len(cargos),
        "warnings": cargo_warnings,
        "matching": {"need_count": matching["need_count"],
                     "pairs": len(matching["pairs"]), "nodes": matching["nodes"],
                     "bounded": matching["bounded"],
                     "pair_list": [[p[0], p[1]] for p in matching["pairs"]]},
        "groups": [{"stack_group_id": g.stack_group_id, "layer_count": g.layer_count,
                    "members": [m.cargo_id for m in g.members],
                    "verification": g.verification}
                   for b in best_alloc.bins for g in b],
        "allocation": {"bins": [
            {"slot": i, "container_code": container_codes[i] if i < len(container_codes) else None,
             "color": best_alloc.color_of_bin[i] if i < len(best_alloc.color_of_bin) else None,
             "stack_group_ids": [g.stack_group_id for g in b],
             "cargo_ids": [m.cargo_id for g in b for m in g.members]}
            for i, b in enumerate(best_alloc.bins)],
            "operator_log": operator_log},
        "result": best_final,
        "delivery_eligible": False,
        "notes": [
            "V2.2 Shadow 研究：配垛—分柜—三维搜索迭代闭环；未写正式 Plan。",
            "颜色为硬约束：同色同柜，不混色；未增柜位。",
            "证据缺口（顶载声明）不被评分消除，delivery_eligible 恒为 false。",
        ],
        "elapsed_seconds": round(time.perf_counter() - t0, 3),
    }
    return result
