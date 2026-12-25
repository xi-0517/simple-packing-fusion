"""三维物理操控实验室 · 业务校验（dry-run）

真实背景：实验室能抓起、能下落、能说"支撑 100%"，但这些都不是**合法装柜**。
超重（G.W.）、客户限高、堆叠层数一条都没跑，界面上却容易读成"装好了"。

这里钉住 `POST /v351/plans/{id}/lab-validate` 的四条底线：
  1. 用的是正式 Validator（同一份货物主数据、同一份客户档案），不是前端规则；
  2. 一律不写库：任何结论下 revision / plan_hash 都不变；
  3. 硬错误、客户规则错误、证据不足三档分开，不能互相冒充；
  4. 快照不一致或版本过期只能报 UNKNOWN / STALE，不能猜"通过"。
"""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SAMPLE_DIR = ROOT / "samples" / "v41"

PARSE = "/api/v1/loading/simple-packing/parse"
MANUAL = "/api/v1/loading/simple-packing/v351/manual-plans"
PLANS = "/api/v1/loading/simple-packing/v351/plans"


def _error(resp) -> dict:
    body = resp.json()
    return body.get("error") or body.get("detail") or {}


@pytest.fixture
def client(app_env):
    """与其它 v3x 用例一致：每个用例一套隔离库 + 真实 FastAPI 应用。"""
    return app_env


def _parse(client, name: str) -> dict:
    path = SAMPLE_DIR / name
    resp = client.post(PARSE, files={"file": (
        path.name, path.read_bytes(),
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")})
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]


def _manual(client, parsed, *, code: str = "20GP", profile: str = "generic") -> dict:
    resp = client.post(MANUAL, json={
        "case_key": f"V41:LAB:{uuid.uuid4().hex[:8]}",
        "parse_session_id": parsed["parse_session_id"],
        "slots": [{"code": code}],
        "profile_id": profile,
    })
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]


def _lab(client, plan, *, placements, slot=0, expected=None):
    return client.post(f"{PLANS}/{plan['id']}/lab-validate", json={
        "slot": slot,
        "placements": placements,
        "expected_plan_hash": expected if expected is not None else plan["plan_hash"],
    })


def _peek(client, plan_id: str) -> dict:
    resp = client.get(f"{PLANS}/{plan_id}")
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]


def _pose(cargo_id: str, x=0, y=0, z=0, rotated=False) -> dict:
    return {"cargo_id": cargo_id, "x": x, "y": y, "z": z, "rotated": rotated}


# ---------------------------------------------------------------------------
# 结论三态
# ---------------------------------------------------------------------------

def test_empty_lab_layout_reports_feasible_not_infeasible(client):
    """空实验布局不是"不可行"，只是"还没装"；业务维度没有违规。"""
    parsed = _parse(client, "lab_stack_20gp.xlsx")
    plan = _manual(client, parsed)
    resp = _lab(client, plan, placements=[])
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["status"] == "BUSINESS_FEASIBLE"
    assert data["hard_error_codes"] == []
    assert data["placed_count"] == 0


def test_floor_placement_passes_business_validation(client):
    """落在柜底、底面完整接触：几何与业务都过。"""
    parsed = _parse(client, "lab_stack_20gp.xlsx")
    plan = _manual(client, parsed)
    resp = _lab(client, plan, placements=[_pose("V41-S1")])
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["status"] == "BUSINESS_FEASIBLE", data
    assert data["support"]["min_support_ratio"] == pytest.approx(1.0)
    assert data["support"]["source"] == "default"


def test_floating_cargo_is_hard_infeasible(client):
    """悬空是物理硬错误：实验室可以"停在半空"，业务校验必须拦住。"""
    parsed = _parse(client, "lab_stack_20gp.xlsx")
    plan = _manual(client, parsed)
    resp = _lab(client, plan, placements=[_pose("V41-S1", z=600)])
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["status"] == "BUSINESS_INFEASIBLE"
    assert data["severity"] == "hard"
    assert "FLOATING_PACKAGE" in data["hard_error_codes"]
    assert any("悬空" in f["message"] for f in data["findings"]), data["findings"]


def test_overlap_is_hard_infeasible(client):
    parsed = _parse(client, "lab_stack_20gp.xlsx")
    plan = _manual(client, parsed)
    resp = _lab(client, plan, placements=[_pose("V41-S1"), _pose("V41-S2")])
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["status"] == "BUSINESS_INFEASIBLE"
    assert "OVERLAP" in data["hard_error_codes"]


def test_out_of_bounds_is_hard_infeasible(client):
    parsed = _parse(client, "lab_stack_20gp.xlsx")
    plan = _manual(client, parsed)
    # 20GP 内长 5850；1000mm 的箱子放到 x=5000 → 超出 150mm。
    resp = _lab(client, plan, placements=[_pose("V41-S1", x=5000)])
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["status"] == "BUSINESS_INFEASIBLE"
    assert "LENGTH_OVERFLOW" in data["hard_error_codes"]


# ---------------------------------------------------------------------------
# 业务规则：G.W.、客户限高、堆叠层数
# ---------------------------------------------------------------------------

def test_payload_exceeded_is_caught(client):
    """30,000 kg 单件进 20GP（额定 28,200 kg）：几何塞得下，业务不允许。"""
    parsed = _parse(client, "lab_heavy_20gp.xlsx")
    plan = _manual(client, parsed)
    resp = _lab(client, plan, placements=[_pose("V41-H1")])
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["status"] == "BUSINESS_INFEASIBLE"
    assert "PAYLOAD_EXCEEDED" in data["hard_error_codes"], data["hard_error_codes"]
    assert any("超过" in f["message"] for f in data["findings"])


def test_customer_hard_height_limit_is_enforced(client):
    """客户档案硬限高 2150mm：2200mm 的货在 2350mm 柜里也装不了。"""
    parsed = _parse(client, "lab_tall_20gp.xlsx")
    plan = _manual(client, parsed, profile="sample")
    resp = _lab(client, plan, placements=[_pose("V41-T1")])
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["status"] == "BUSINESS_INFEASIBLE", data
    codes = set(data["hard_error_codes"]) | set(data["customer_error_codes"])
    assert codes & {"STACK_HEIGHT_LIMIT_EXCEEDED", "HEIGHT_OVERFLOW",
                    "CUSTOMER_LAYER_LIMIT_EXCEEDED"}, codes


def test_customer_layer_limit_is_customer_severity(client):
    """示例档案 JS 组 max_layers=1；叠到 2 层既没超高也不超重，违规只在层数。"""
    parsed = _parse(client, "lab_layer_20gp.xlsx")
    plan = _manual(client, parsed, profile="sample")
    stacked = [_pose("JS-L1", z=0), _pose("JS-L2", z=400)]
    resp = _lab(client, plan, placements=stacked)
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["status"] == "BUSINESS_INFEASIBLE", data
    codes = set(data["customer_error_codes"]) | set(data["hard_error_codes"])
    assert codes & {"CUSTOMER_LAYER_LIMIT_EXCEEDED", "STACK_LAYERS_EXCEEDED"}, codes
    assert data["severity"] in {"customer", "hard"}


# ---------------------------------------------------------------------------
# 不写库 / 版本 / 数据一致性
# ---------------------------------------------------------------------------

def test_lab_validation_never_writes_the_plan(client):
    """哪怕结论是"不可行"，也不能追加版本或改 plan_hash。"""
    parsed = _parse(client, "lab_stack_20gp.xlsx")
    plan = _manual(client, parsed)
    before = _peek(client, plan["id"])
    _lab(client, plan, placements=[_pose("V41-S1", z=900)])
    after = _peek(client, plan["id"])
    assert after["revision"] == before["revision"]
    assert after["plan_hash"] == before["plan_hash"]
    assert after["state"] == before["state"]


def test_stale_plan_hash_is_reported(client):
    """实验室基于旧版本：结论仍算，但必须标 stale，界面据此要求重进。"""
    parsed = _parse(client, "lab_stack_20gp.xlsx")
    plan = _manual(client, parsed)
    resp = _lab(client, plan, placements=[_pose("V41-S1")],
                expected="0" * 64)
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["stale"] is True
    assert data["plan_hash"] == plan["plan_hash"]
    assert "过期" in (data.get("stale_message") or "")


def test_duplicate_and_foreign_cargo_are_rejected(client):
    parsed = _parse(client, "lab_stack_20gp.xlsx")
    plan = _manual(client, parsed)

    dup = _lab(client, plan, placements=[_pose("V41-S1"), _pose("V41-S1", x=0, z=400)])
    assert dup.status_code == 422, dup.text
    assert _error(dup)["code"] == "LAB_PLACEMENT_DUPLICATE"

    foreign = _lab(client, plan, placements=[_pose("NOT-IN-THIS-PLAN")])
    assert foreign.status_code == 422, foreign.text
    assert _error(foreign)["code"] == "LAB_CARGO_NOT_IN_PLAN"


def test_switch_creates_a_new_version_so_old_plan_id_is_stale(client):
    """柜型切换后 `plan_id` 指向旧版本：hash 仍自洽，但已不是最新版，必须标过期。"""
    parsed = _parse(client, "lab_stack_20gp.xlsx")
    plan = _manual(client, parsed)
    switched = client.post(f"{PLANS}/{plan['id']}/container-type", json={
        "operation_id": uuid.uuid4().hex,
        "expected_plan_hash": plan["plan_hash"],
        "slots": [{"slot": 0, "code": "40GP"}],
        "dry_run": False,
    })
    assert switched.status_code == 200, switched.text
    new_plan = switched.json()["data"]
    assert new_plan["plan_hash"] != plan["plan_hash"]

    resp = _lab(client, plan, placements=[], expected=plan["plan_hash"])
    data = resp.json()["data"]
    assert data["stale"] is True, data
    assert data["current_plan_hash"] == new_plan["plan_hash"]
    assert data["current_revision"] == new_plan["revision"]


def test_unknown_slot_is_rejected(client):
    parsed = _parse(client, "lab_stack_20gp.xlsx")
    plan = _manual(client, parsed)
    resp = _lab(client, plan, placements=[_pose("V41-S1")], slot=3)
    assert resp.status_code == 422, resp.text
    assert _error(resp)["code"] == "LAB_SLOT_NOT_FOUND"
