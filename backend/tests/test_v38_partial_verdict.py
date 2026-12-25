"""复验结论口径：未装完 ≠ 装不下。

背景（真实工单）
----------------
人工装柜只摆了两件（箱单共 30 件），点「服务端复验」后界面同时显示：

    status = CONDITIONAL                （方案级）
    per_container[0].validation_status
           = INFEASIBLE                 （单柜级）
    error_codes = [MISSING_PLACEMENT, UNPLACED]

也就是说，一个 40GP 装了 2 个箱子被报成"不可行/装不下"。根因是单柜状态
直接抄了 validator 的 ``status``，而 validator 把「有货没装」记成 error
（它判的是"这次求解成不成功"）。专业侧早就不把这两个码当安全违规
（``FILL_CODES``），但逐柜字段没跟上，于是方案级与单柜级自相矛盾。

这里钉住三件事：
  1. 未装完 → PARTIAL，且不许变成 INFEASIBLE；
  2. 真正的硬错误（重叠/越界）仍然是 INFEASIBLE —— 口径没有被放宽；
  3. 未装完时 delivery_eligible 必须为 False，PARTIAL 不能当"通过"用。
"""

from __future__ import annotations

import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SAMPLE = ROOT / "samples" / "v37" / "gate1r_move_sample.xlsx"

PARSE = "/api/v1/loading/simple-packing/parse"
MANUAL = "/api/v1/loading/simple-packing/v351/manual-plans"
PLANS = "/api/v1/loading/simple-packing/v351/plans"


def _parse(client) -> dict:
    data = SAMPLE.read_bytes()
    resp = client.post(PARSE, files={"file": (
        SAMPLE.name, data,
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")})
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]


def _manual(client, parsed, *, code="20GP"):
    resp = client.post(MANUAL, json={
        "case_key": f"V38:PARTIAL:{uuid.uuid4().hex[:8]}",
        "parse_session_id": parsed["parse_session_id"],
        "slots": [{"code": code}],
        "profile_id": "generic",
    })
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]


def _validate(client, plan_id: str) -> dict:
    resp = client.post(f"{PLANS}/{plan_id}/validate", json={})
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]


def test_empty_manual_plan_is_partial_not_infeasible(app_env):
    client = app_env
    parsed = _parse(client)
    plan = _manual(client, parsed)

    row = _validate(client, plan["id"])
    verdict = row["validation"]

    assert verdict["status"] == "PARTIAL", verdict
    assert verdict["fill_complete"] is False
    assert verdict["hard_error_codes"] == []
    assert verdict["unplaced_count"] == len(parsed["packages"])
    assert verdict["placed_count"] == 0
    assert verdict["delivery_eligible"] is False

    (bin_row,) = verdict["per_container"]
    assert bin_row["validation_status"] == "PARTIAL", bin_row
    assert bin_row["validation_status"] != "INFEASIBLE"
    assert bin_row["fill_complete"] is False
    assert "UNPLACED" in bin_row["error_codes"] or "MISSING_PLACEMENT" in bin_row["error_codes"]
    assert bin_row["placed_count"] == 0
    assert bin_row["unplaced_count"] == len(parsed["packages"])


def test_one_box_in_a_40gp_is_partial_never_infeasible(app_env):
    """40GP + 1 件：屏幕上不许出现"装不下"。"""
    client = app_env
    parsed = _parse(client)
    plan = _manual(client, parsed, code="40GP")
    packages = [p for p in parsed["packages"]
                if p.get("length_mm") and p.get("width_mm") and p.get("height_mm")]
    assert packages, "样箱单必须至少有一件带三维的可落位货"

    first = packages[0]
    first_id = first.get("cargo_id") or first["package_id"]
    placed = client.post(f"{PLANS}/{plan['id']}/placements/confirm", json={
        "operation_id": uuid.uuid4().hex,
        "expected_plan_hash": plan["plan_hash"],
        "cargo_id": first_id,
        "slot": 0, "x": 0, "y": 0, "z": 0, "rotated": False,
        # 样箱单首件往往凑不出第二层，客户规则允许显式降级为条件性
        "allow_conditional": True,
    })
    assert placed.status_code == 200, placed.text
    plan_id = placed.json()["data"]["id"]

    row = _validate(client, plan_id)
    verdict = row["validation"]
    # 已装 1 件时可能出现证据类待确认项（样箱单只有净重），那会把方案级结论
    # 提升为 CONDITIONAL —— 这是对"已落位那件"的判断，允许。但不许变成
    # INFEASIBLE，也不许把"还没装完"抹掉：fill_complete 必须仍是 False。
    assert verdict["status"] in {"PARTIAL", "CONDITIONAL"}, verdict
    assert verdict["status"] != "INFEASIBLE"
    assert verdict["fill_complete"] is False
    assert verdict["placed_count"] == 1
    assert verdict["unplaced_count"] == len(parsed["packages"]) - 1
    assert verdict["delivery_eligible"] is False
    assert "INFEASIBLE" not in {c["validation_status"] for c in verdict["per_container"]}


def test_hard_geometry_error_still_reads_infeasible():
    """口径只对"未装"让路；真重叠仍然是 INFEASIBLE。"""
    from app.services.simple_packing.plan_authority import validate_snapshot

    pkg = {
        "cargo_id": "A", "length_mm": 1000, "width_mm": 1000, "height_mm": 1000,
        "gross_weight_kg": 100, "stackable": True, "stackable_known": True,
    }
    pkg_b = dict(pkg, cargo_id="B")
    snapshot = {
        "mode": "MANUAL",
        "cargo_packages": [pkg, pkg_b],
        "container_slots": [{"slot": 0, "code": "20GP"}],
        "per_bin": [{
            "slot": 0, "code": "20GP",
            # Two distinct cargo ids with geometrically overlapping footprints:
            # identity integrity (same id twice) is refused earlier by
            # plan_authority (PLAN_CARGO_PLACED_TWICE), so a genuine geometry
            # overlap needs two different members here.
            "coords": [
                {"cargo_id": "A", "x": 0, "y": 0, "z": 0,
                 "length_mm": 1000, "width_mm": 1000, "height_mm": 1000},
                {"cargo_id": "B", "x": 10, "y": 10, "z": 0,
                 "length_mm": 1000, "width_mm": 1000, "height_mm": 1000},
            ],
            "unplaced": [],
        }],
        "rule_snapshot": {"profile": None},
        "unplaced": [],
    }
    verdict = validate_snapshot(snapshot)
    assert verdict["status"] == "INFEASIBLE", verdict
    assert verdict["hard_error_codes"], verdict
    assert verdict["delivery_eligible"] is False
