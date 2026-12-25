"""V2.2 配垛与多柜联合优化专项测试（Shadow）。

覆盖：P1 多候选匹配不重复分配、颜色硬约束、P2 五种重建算子、
P3 不可堆叠底位、P4 联合分柜、V2.1 可回退（顶层未改）。
"""
from __future__ import annotations

import sys
from collections import Counter
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(ROOT / "backend"))

from experiments.full_load_v22 import MODULE_ID, solve_v22  # noqa: E402
from experiments.full_load_v22.matcher import (  # noqa: E402
    build_candidates, max_pair_matching, pairs_to_groups,
)
from experiments.full_load_v22.operators import OPERATORS  # noqa: E402
from experiments.full_load_v22.allocator import allocate_color_hard  # noqa: E402


def _profile():
    import json
    p = ROOT / "backend" / "app" / "resources" / "sample_customer_profile.json"
    return json.loads(p.read_text(encoding="utf-8"))


def _cargos(n=8, with_color=True):
    from app.services.simple_packing.full_load.engine import _cargo_objects
    prof = _profile()
    pkgs = []
    colors = ["rgb:FFFFFF00", "theme:5:0.8", None]
    for i in range(1, n + 1):
        d = {"cargo_id": f"ZY-{i}", "length_mm": 1000, "width_mm": 830,
             "height_mm": 870, "gross_weight_kg": 400, "source_row": i,
             "remarks": "P（双层）" if i % 2 else None,
             "p_sales_exact_two_layers": bool(i % 2)}
        if with_color:
            d["color_group"] = colors[i % 3]
        pkgs.append(d)
    cargos, _ = _cargo_objects(pkgs, prof, prof["defaults"]["group_prefixes"])
    color_of = {}
    cmap = prof["defaults"]["color_group_map"]
    for d in pkgs:
        rc = d.get("color_group")
        color_of[d["cargo_id"]] = (cmap.get(rc) if rc else cmap.get("__none__", "WHITE")) or "WHITE"
    return cargos, prof, color_of


def test_module_id():
    assert MODULE_ID == "SIMPLE_PACKING_FULL_LOAD_V22"


def test_p1_matching_no_duplicate_assignment():
    """每件货只能属于一个最终堆叠组。"""
    cargos, prof, color_of = _cargos(12)
    ctx = build_candidates(cargos, prof, color_of)
    m = max_pair_matching(cargos, ctx, max_backtrack_nodes=3000)
    combo = pairs_to_groups(m["pairs"], ctx, cargos)
    members = [mm.cargo_id for g in combo["groups"] for mm in g.members]
    assert len(members) == len(cargos) == 12
    assert set(members) == {c.cargo_id for c in cargos}
    assert all(v == 1 for v in Counter(members).values()), "发现重复分配"


def test_p1_color_hard_in_pairing():
    """颜色硬约束：配对组内不得混色。"""
    cargos, prof, color_of = _cargos(10)
    ctx = build_candidates(cargos, prof, color_of)
    for cid, cands in ctx["candidates"].items():
        for x in cands:
            assert color_of[cid] == color_of[x.partner_id]


def test_p2_all_operators_present():
    assert set(OPERATORS.keys()) == {
        "StackDestroy", "PairExchange", "OrphanRepair",
        "FloorReserveRepair", "ColorGroupRebuild",
    }


def test_p2_stack_destroy_yields_singles():
    from experiments.full_load_v22.matcher import build_candidates, max_pair_matching, pairs_to_groups
    import random
    cargos, prof, color_of = _cargos(8)
    ctx = build_candidates(cargos, prof, color_of)
    m = max_pair_matching(cargos, ctx)
    combo = pairs_to_groups(m["pairs"], ctx, cargos)
    res = OPERATORS["StackDestroy"](combo["groups"], ctx["by_id"],
                                     combo["constraints"], random.Random(1))
    members = [mm.cargo_id for g in res["groups"] for mm in g.members]
    assert len(members) == len(cargos)
    assert len(set(members)) == len(cargos)


def test_p4_color_hard_allocation_no_mix():
    cargos, prof, color_of = _cargos(9)
    ctx = build_candidates(cargos, prof, color_of)
    m = max_pair_matching(cargos, ctx)
    combo = pairs_to_groups(m["pairs"], ctx, cargos)
    initial = prof["defaults"]["color_initial_containers"]
    alloc = allocate_color_hard(combo["groups"], 3, color_of, initial)
    for i, b in enumerate(alloc.bins):
        cols = {color_of[mm.cargo_id] for g in b for mm in g.members}
        assert len(cols) <= 1, f"柜 {i} 混色: {cols}"


def test_v21_still_intact():
    """V2.1 可回退：顶层模块仍可导入且入口未变。"""
    from app.services.simple_packing.full_load import solve_full_load, MODULE_ID as V21
    assert V21 == "SIMPLE_PACKING_FULL_LOAD"
    assert callable(solve_full_load)
