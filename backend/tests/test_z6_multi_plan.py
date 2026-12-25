"""Gate Z6 · 多方案生成层专项测试。

覆盖任务书 Z6-1 / Z6-2 的可判定断言：
  * 约束语义（FIXED 严格、PREFERRED/FLEXIBLE 必须在授权范围内）；
  * 组合枚举的分层优先（加柜量先于换柜型）与授权边界；
  * 落位指纹去重（只换种子不改摆法不得算两个方案）；
  * 失败原因归类（中文说明与机器码两种来源，未知不编造）；
  * 端到端：FIXED 只出一条且不产生替代，PREFERRED 产出独立候选；
  * 预算耗尽必须显式留痕，不能答"没有可行方案"。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(ROOT / "backend"))

from app.services.simple_packing import multi_plan as mp  # noqa: E402


# --------------------------------------------------------------------------- #
# 夹具
# --------------------------------------------------------------------------- #
def _pkgs(n: int = 6, *, l=1000, w=1000, h=900, kg=300):
    return [{
        "cargo_id": f"B-{i + 1}",
        "length_mm": l, "width_mm": w, "height_mm": h,
        "gross_weight_kg": kg, "source_row": 8 + i,
    } for i in range(n)]


def _fast():
    return {"multistart_starts": 1, "alns_iterations": 1, "alns_seconds": 1.0,
            "time_budget_seconds": 2.0, "search_restarts": 0,
            "fill_repair": False, "shadow_enabled": False}


# --------------------------------------------------------------------------- #
# 约束语义
# --------------------------------------------------------------------------- #
def test_fixed_ignores_allowed_codes_so_strict_stays_strict():
    c = mp.PlanConstraint(mode="FIXED", fixed_codes=("20GP", "20GP"),
                          allowed_codes=("40GP", "40HC"))
    assert c.allowed_codes == ()
    assert c.strict_only is True
    assert [x["codes"] for x in mp.enumerate_compositions(c)] == [["20GP", "20GP"]]


def test_fixed_rejects_a_count_range_that_is_not_the_original():
    with pytest.raises(mp.MultiPlanConstraintError):
        mp.PlanConstraint(mode="FIXED", fixed_codes=("20GP",), min_count=1, max_count=2)


def test_preferred_requires_an_allowed_list():
    with pytest.raises(mp.MultiPlanConstraintError):
        mp.PlanConstraint(mode="PREFERRED", fixed_codes=("20GP",))


def test_unknown_mode_is_rejected():
    with pytest.raises(mp.MultiPlanConstraintError):
        mp.PlanConstraint(mode="SMART", fixed_codes=("20GP",))


def test_max_count_below_min_count_is_rejected():
    with pytest.raises(mp.MultiPlanConstraintError):
        mp.PlanConstraint(mode="FLEXIBLE", fixed_codes=("20GP",),
                          allowed_codes=("20GP",), min_count=3, max_count=2)


def test_add_count_must_be_authorised():
    with pytest.raises(mp.MultiPlanConstraintError):
        mp.PlanConstraint(mode="PREFERRED", fixed_codes=("20GP",),
                          allowed_codes=("20GP",), min_count=1, max_count=3,
                          allow_add_count=False)


def test_unknown_container_code_in_allowed_list_is_rejected():
    with pytest.raises(mp.MultiPlanConstraintError):
        mp.PlanConstraint(mode="PREFERRED", fixed_codes=("20GP",),
                          allowed_codes=("20GP", "99FT"))


# --------------------------------------------------------------------------- #
# 组合枚举
# --------------------------------------------------------------------------- #
def test_enumerate_starts_with_the_original_and_tries_add_count_first():
    c = mp.PlanConstraint(mode="FLEXIBLE", fixed_codes=("40GP",),
                          allowed_codes=("20GP", "40GP", "40HC"),
                          min_count=1, max_count=3, allow_mix=True)
    comps = mp.enumerate_compositions(c)
    assert comps[0]["codes"] == ["40GP"] and comps[0]["is_original"]
    # 加柜量必须在"换柜型"之前：否则只需加柜的箱子会被判成没有可行组合
    assert comps[1]["codes"] == ["40GP", "40GP"]
    assert comps[1]["tier"].startswith("T1")
    assert any(x["codes"] == ["40GP", "40GP", "40GP"] for x in comps)
    assert comps[1]["tier"].startswith("T1")


def test_enumerate_never_leaves_the_authorised_pool():
    c = mp.PlanConstraint(mode="FLEXIBLE", fixed_codes=("20GP",),
                          allowed_codes=("20GP", "40GP"),
                          min_count=1, max_count=3, allow_mix=True,
                          max_candidates=12)
    for comp in mp.enumerate_compositions(c):
        assert set(comp["codes"]) <= {"20GP", "40GP"}, comp
        assert 1 <= len(comp["codes"]) <= 3


def test_enumerate_respects_max_candidates():
    c = mp.PlanConstraint(mode="FLEXIBLE", fixed_codes=("20GP",),
                          allowed_codes=("20GP", "40GP", "40HC"),
                          min_count=1, max_count=3, allow_mix=True,
                          max_candidates=4)
    comps = mp.enumerate_compositions(c)
    assert len(comps) == 4
    assert comps[0]["is_original"]


def test_mixed_compositions_only_when_authorised():
    strict_mix = mp.PlanConstraint(mode="FLEXIBLE", fixed_codes=("20GP",),
                                   allowed_codes=("20GP", "40GP"),
                                   min_count=2, max_count=2, allow_mix=False,
                                   max_candidates=8)
    for comp in mp.enumerate_compositions(strict_mix):
        assert len(set(comp["codes"])) == 1, comp
    mixed = mp.PlanConstraint(mode="FLEXIBLE", fixed_codes=("20GP",),
                              allowed_codes=("20GP", "40GP"),
                              min_count=2, max_count=2, allow_mix=True,
                              max_candidates=8)
    assert any(len(set(x["codes"])) == 2 for x in mp.enumerate_compositions(mixed))


# --------------------------------------------------------------------------- #
# 指纹与去重
# --------------------------------------------------------------------------- #
def _bins(coords, codes=("40GP",)):
    return [{"slot": 0, "placed": len(coords), "count": len(coords),
             "coords": coords}]


def test_signature_is_order_independent_but_position_sensitive():
    a = _bins([{"cargo_id": "X", "x": 0, "y": 0, "z": 0, "rotated": False},
               {"cargo_id": "Y", "x": 1000, "y": 0, "z": 0, "rotated": False}])
    b = _bins([{"cargo_id": "Y", "x": 1000, "y": 0, "z": 0, "rotated": False},
               {"cargo_id": "X", "x": 0, "y": 0, "z": 0, "rotated": False}])
    c = _bins([{"cargo_id": "X", "x": 50, "y": 0, "z": 0, "rotated": False},
               {"cargo_id": "Y", "x": 1000, "y": 0, "z": 0, "rotated": False}])
    assert mp.placement_signature(a, ["40GP"]) == mp.placement_signature(b, ["40GP"])
    assert mp.placement_signature(a, ["40GP"]) != mp.placement_signature(c, ["40GP"])


def test_signature_includes_the_container_composition():
    coords = [{"cargo_id": "X", "x": 0, "y": 0, "z": 0, "rotated": False}]
    assert mp.placement_signature(_bins(coords), ["40GP"]) != \
        mp.placement_signature(_bins(coords), ["40HC"])


def test_allocation_signature_ignores_coordinates():
    a = _bins([{"cargo_id": "X", "x": 0, "y": 0, "z": 0, "rotated": False}])
    b = _bins([{"cargo_id": "X", "x": 700, "y": 30, "z": 0, "rotated": True}])
    assert mp.allocation_signature(a, ["40GP"]) == mp.allocation_signature(b, ["40GP"])


# --------------------------------------------------------------------------- #
# 失败原因归类
# --------------------------------------------------------------------------- #
def test_chinese_floor_space_reason_maps_to_floor_saturation():
    out = mp.classify_failures([], [{"code": None, "reason": "底层空间不足，未能放置"}])
    cats = {x["category"] for x in out["categories"]}
    assert cats == {"SPACE_FLOOR"}
    # 原文必须保留，报告要能逐条回指
    assert any("底层空间不足" in c for c in out["unplaced_codes"])


def test_payload_code_maps_to_weight():
    out = mp.classify_failures(["PAYLOAD_EXCEEDED"], [])
    assert out["categories"][0]["category"] == "WEIGHT_PAYLOAD"


def test_unknown_code_is_reported_as_unidentified_not_guessed():
    out = mp.classify_failures(["SOMETHING_NEW"], [])
    assert out["categories"][0]["category"] == "UNIDENTIFIED"
    assert "SOMETHING_NEW" in out["categories"][0]["codes"]


def test_budget_flag_is_explicit():
    out = mp.classify_failures([], [], truncated=True)
    assert any(x["category"] == "SEARCH_BUDGET" for x in out["categories"])


# --------------------------------------------------------------------------- #
# 端到端
# --------------------------------------------------------------------------- #
def test_fixed_mode_returns_only_the_original_and_no_alternative():
    c = mp.PlanConstraint(mode="FIXED", fixed_codes=("20GP",))
    out = mp.generate_multi_plan(_pkgs(6), c, solve_options=_fast(),
                                 deadline_seconds=25.0,
                                 per_candidate_seconds=10.0)
    assert out["search"]["compositions_planned"] == 1
    assert len(out["candidates"]) == 1
    assert out["candidates"][0]["composition"]["is_original"] is True
    assert out["summary"]["alternatives_allowed"] is False
    assert out["summary"]["recommendation"]["code"] in ("FIXED_OK", "FIXED_SHORT")


def test_preferred_mode_produces_independent_candidates_within_the_pool():
    c = mp.PlanConstraint(mode="PREFERRED", fixed_codes=("20GP",),
                          allowed_codes=("20GP", "40GP"),
                          min_count=1, max_count=2, allow_mix=True,
                          max_candidates=4)
    out = mp.generate_multi_plan(_pkgs(10), c, solve_options=_fast(),
                                 deadline_seconds=40.0,
                                 per_candidate_seconds=12.0)
    assert len(out["candidates"]) >= 2
    for cand in out["candidates"]:
        assert set(cand["composition"]["codes"]) <= {"20GP", "40GP"}
        assert cand["placement_signature"]
        assert cand["validator_passed"] in (True, False)
        assert "payload" in cand
    sigs = [c2["placement_signature"] for c2 in out["candidates"]]
    assert len(sigs) == len(set(sigs)), "候选之间不得有相同落位指纹"
    assert out["summary"]["alternatives_allowed"] is True


def test_zero_budget_records_skip_instead_of_claiming_no_solution():
    c = mp.PlanConstraint(mode="PREFERRED", fixed_codes=("20GP",),
                          allowed_codes=("20GP", "40GP"),
                          min_count=1, max_count=2, max_candidates=4)
    out = mp.generate_multi_plan(_pkgs(6), c, solve_options=_fast(),
                                 deadline_seconds=1.0,
                                 per_candidate_seconds=10.0)
    assert out["search"]["budget_exhausted"] is True
    assert out["search"]["skipped_by_budget"], "预算耗尽必须留下跳过记录"
    assert all(x["reason"] == "SEARCH_BUDGET_EXHAUSTED"
               for x in out["search"]["skipped_by_budget"])


def test_candidates_carry_machine_readable_payload_for_the_workbench():
    c = mp.PlanConstraint(mode="FIXED", fixed_codes=("40GP",))
    out = mp.generate_multi_plan(_pkgs(4), c, solve_options=_fast(),
                                 deadline_seconds=25.0,
                                 per_candidate_seconds=10.0)
    payload = out["candidates"][0]["payload"]
    assert "result" in payload and "per_bin" in payload["result"]
    assert payload["request"]["container_codes"] == ["40GP"]
