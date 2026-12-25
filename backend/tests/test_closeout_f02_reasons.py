"""FINAL-POLISH CLOSEOUT V1.0 / F-02 — unified unplaced-reason classification.

The same machine code must resolve to the same cause in every outlet:
multi_plan candidates/failures, unplaced_reasons.annotate and the engineering
PDF unplaced table.  Legacy fields are preserved verbatim.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(ROOT / "backend"))

from app.services.simple_packing import multi_plan as mp  # noqa: E402
from app.services.simple_packing import unplaced_reasons as ur  # noqa: E402
from app.services.simple_packing.v351_engineering_pdf import (  # noqa: E402
    freeze_snapshot, unplaced_items,
)

HASH = "f" * 64

# (code, reason, A–I category, multi_plan category, expected unified code, source)
CASES = [
    ("PACKAGE_PAIR_NOT_FOUND", "要求配对层数但找不到合法配对件",
     ur.D_CUSTOMER_RULE, "LAYERS", "PACKAGE_PAIR_NOT_FOUND", "validator"),
    ("EXACT_LAYERS_UNMET", "精确层数规则未满足",
     ur.D_CUSTOMER_RULE, "LAYERS", "EXACT_LAYERS_UNMET", "validator"),
    ("MIN_LAYERS_UNMET", "最少层数规则未满足",
     ur.D_CUSTOMER_RULE, "LAYERS", "MIN_LAYERS_UNMET", "validator"),
    ("MISSING_DIMENSION", "缺少尺寸",
     ur.H_DATA, "DATA", "MISSING_DIMENSION", "validator"),
    ("HEIGHT_OVERFLOW", "货物高度超过箱体内高",
     ur.A_GEOMETRY, "GEOMETRY", "HEIGHT_OVERFLOW", "validator"),
    (None, "底层空间不足，未能放置",
     ur.C_FLOOR_CAVITY, "SPACE_FLOOR", "NLAYER_FLOOR_SPACE_INSUFFICIENT", "n_layer"),
    (None, "在 40GP 单层内找不到不重叠的位置（含允许的 90° 旋转）",
     ur.F_SEARCH_MISS, "SEARCH_MISS", "SOLVER_NO_OVERLAP_POSITION", "solver"),
    ("SOMETHING_NEW", "无法识别的原因",
     ur.UNIDENTIFIED, "UNIDENTIFIED", "SOMETHING_NEW", "validator"),
]


def _frozen(cid: str, code, reason: str):
    snap = {
        "cargo_packages": [{"cargo_id": cid, "cargo_name": "测试件"}],
        "per_bin": [{"slot": 0, "code": "40GP", "coords": [], "unplaced": [cid]}],
        "unplaceable": [{"cargo_id": cid, "code": code, "reason": reason,
                         "message": "原始说明不改写"}],
    }
    val = {"hard_error_codes": [], "customer_error_codes": [],
           "support_evidence_verified": True, "top_load_evidence_verified": True,
           "delivery_eligible": True}
    return freeze_snapshot(snap, val, plan_id="f02-plan", plan_hash=HASH,
                           rule_version="v4", plan_revision=1)


@pytest.mark.parametrize("code,reason,ai_cat,mp_cat,exp_code,source", CASES)
def test_eight_reasons_consistent_in_authority(code, reason, ai_cat, mp_cat,
                                                exp_code, source):
    info = ur.resolve_reason(code, reason)
    assert info["category"] == ai_cat
    assert info["multi_plan_category"] == mp_cat
    assert info["code"] == exp_code
    assert info["source"] == source
    assert info["reason_category"] == ai_cat  # legacy alias


@pytest.mark.parametrize("code,reason,ai_cat,mp_cat,exp_code,source", CASES)
def test_multi_plan_outlet_uses_same_category(code, reason, ai_cat, mp_cat,
                                               exp_code, source):
    assert mp._categorise_unplaced(code, reason) == mp_cat
    out = mp.classify_failures([], [{"code": code, "reason": reason}])
    assert mp_cat in {x["category"] for x in out["categories"]}


@pytest.mark.parametrize("code,reason,ai_cat,mp_cat,exp_code,source", CASES)
def test_pdf_outlet_uses_same_category(code, reason, ai_cat, mp_cat,
                                       exp_code, source):
    ups = unplaced_items(_frozen("F02-1", code, reason))
    assert len(ups) == 1
    u = ups[0]
    assert u["reason_category"] == ai_cat
    assert u["category"] == ai_cat
    assert u["code"] == exp_code
    assert u["multi_plan_category"] == mp_cat
    assert u["source"] == source


def test_historical_fields_are_preserved_verbatim():
    entry = {"package_id": "A", "reason": "PACKAGE_PAIR_NOT_FOUND",
             "message": "原始文案"}
    out = ur.annotate(entry)
    assert out["reason"] == "PACKAGE_PAIR_NOT_FOUND"
    assert out["message"] == "原始文案"
    assert "reason_category" in out
    assert out["reason_category"] == ur.D_CUSTOMER_RULE
    u = unplaced_items(_frozen("F02-2", "PACKAGE_PAIR_NOT_FOUND", "配对失败"))[0]
    assert u["reason"] == "配对失败"
    assert u["message"] == "原始说明不改写"


def test_unknown_text_is_not_guessed():
    info = ur.resolve_reason(None, "某平台自定义的新失败描述")
    assert info["category"] == ur.UNIDENTIFIED
    assert "某平台自定义的新失败描述" in info["reason"]
