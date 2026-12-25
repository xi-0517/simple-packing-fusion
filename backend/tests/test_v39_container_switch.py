"""人工装柜：切换柜型（预检 → 追加新版本）。

真实工单背景
------------
用户反复反馈「人工装箱柜型切不了」。实测定位到的不是下拉框样式问题：

* 创建前的柜型选择器是通的（选 40HC → POST 里就是 40HC → 快照就是 40HC）；
* 方案一旦创建，界面上**只剩柜位下拉**，没有任何柜型入口；
* 后端也没有"改柜型"的端点（探测常见路径全是 405）。

也就是说柜型在创建那一刻被冻结在快照里，想换只能整份重做。

这里钉住新能力的三条底线：
  1. 预检只算不写，越界要报出"哪个方向超出多少毫米"；
  2. 落库只换柜体规格，坐标一个都不动，且旧版本原样保留（append-only）；
  3. 预检不可行时默认拒绝写入；显式接受时也要如实判失败，不许当通过。
"""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SAMPLE = ROOT / "samples" / "v37" / "gate1r_move_sample.xlsx"

def _error(resp) -> dict:
    """统一错误信封：{error: {code, message, ...}}（见 main.http_error_handler）。"""
    body = resp.json()
    return body.get("error") or body.get("detail") or {}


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


def _manual(client, parsed, *, code="40GP"):
    resp = client.post(MANUAL, json={
        "case_key": f"V39:SWITCH:{uuid.uuid4().hex[:8]}",
        "parse_session_id": parsed["parse_session_id"],
        "slots": [{"code": code}],
        "profile_id": "generic",
    })
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]


def _first_placeable(parsed) -> dict:
    for pkg in parsed["packages"]:
        if pkg.get("length_mm") and pkg.get("width_mm") and pkg.get("height_mm"):
            return pkg
    raise AssertionError("样箱单必须至少有一件带三维的可落位货")


def _place(client, plan, *, pkg, x=0, y=0, z=0):
    cargo_id = pkg.get("cargo_id") or pkg.get("package_id")
    resp = client.post(f"{PLANS}/{plan['id']}/placements/confirm", json={
        "operation_id": uuid.uuid4().hex,
        "expected_plan_hash": plan["plan_hash"],
        "cargo_id": cargo_id,
        "slot": 0, "x": x, "y": y, "z": z, "rotated": False,
        "allow_conditional": True,
    })
    assert resp.status_code == 200, resp.text
    return resp.json()["data"], cargo_id


def _switch(client, plan_id, *, code, hash_, dry_run, allow_infeasible=False,
            slot=0, operation_id=None):
    return client.post(f"{PLANS}/{plan_id}/container-type", json={
        "operation_id": operation_id or uuid.uuid4().hex,
        "expected_plan_hash": hash_,
        "slots": [{"slot": slot, "code": code}],
        "dry_run": dry_run,
        "allow_infeasible": allow_infeasible,
        "operator": "e2e-switch",
    })


def test_empty_plan_switch_updates_snapshot_and_keeps_history(app_env):
    """空柜 40GP → 40HC：快照换成 2650 高，旧版本不动。"""
    client = app_env
    parsed = _parse(client)
    plan = _manual(client, parsed, code="40GP")
    assert plan["snapshot"]["container_slots"][0]["code"] == "40GP"

    preview = _switch(client, plan["id"], code="40HC", hash_=plan["plan_hash"],
                      dry_run=True)
    assert preview.status_code == 200, preview.text
    body = preview.json()["data"]
    assert body["feasible"] is True, body
    assert body["changes"][0]["from"] == "40GP"
    assert body["changes"][0]["to"] == "40HC"
    assert body["changes"][0]["interior"]["height_mm"] == 2650
    assert body["changes"][0]["interior"]["door_height_mm"] == 2550

    done = _switch(client, plan["id"], code="40HC", hash_=plan["plan_hash"],
                   dry_run=False)
    assert done.status_code == 200, done.text
    row = done.json()["data"]
    slot = row["snapshot"]["container_slots"][0]
    assert slot["code"] == "40HC"
    assert slot["interior"]["height_mm"] == 2650
    assert slot["interior"]["length_mm"] == 11800
    assert row["snapshot"]["per_bin"][0]["code"] == "40HC"
    assert row["revision"] > plan["revision"]
    # 笔账要能解释：快照自己记着换过什么。
    assert row["snapshot"]["container_switch_history"][-1]["code"] == "40HC"

    # append-only：旧版本按原 id 读回来，柜型仍是 40GP。
    old = client.get(f"{PLANS}/{plan['id']}")
    assert old.status_code == 200, old.text
    assert old.json()["data"]["snapshot"]["container_slots"][0]["code"] == "40GP"


def test_preview_reports_axis_overflow_and_writes_nothing(app_env):
    """40GP 里放在 x=9000 的货，切 20GP（5850 长）必须报出 x 方向超出多少。"""
    client = app_env
    parsed = _parse(client)
    plan = _manual(client, parsed, code="40GP")
    pkg = _first_placeable(parsed)
    placed, cargo_id = _place(client, plan, pkg=pkg, x=9000)
    assert placed["snapshot"]["per_bin"][0]["coords"], "样件必须真的落位成功"

    preview = _switch(client, placed["id"], code="20GP",
                      hash_=placed["plan_hash"], dry_run=True)
    assert preview.status_code == 200, preview.text
    body = preview.json()["data"]
    assert body["feasible"] is False, body
    assert body["counts"]["blocking"] >= 1
    hits = [v for v in body["blocking"] if v.get("axis") == "x"]
    assert hits, body["violations"]
    assert hits[0]["cargo_id"] == cargo_id
    assert hits[0]["overshoot_mm"] > 0
    # 预检不写库：revision 没动。
    again = client.get(f"{PLANS}/{placed['id']}")
    assert again.json()["data"]["revision"] == placed["revision"]


def test_infeasible_switch_is_refused_without_explicit_opt_in(app_env):
    """不可行时默认零写入；显式接受后写入，但结论必须如实判失败。"""
    client = app_env
    parsed = _parse(client)
    plan = _manual(client, parsed, code="40GP")
    placed, _ = _place(client, plan, pkg=_first_placeable(parsed), x=9000)

    refused = _switch(client, placed["id"], code="20GP",
                      hash_=placed["plan_hash"], dry_run=False)
    assert refused.status_code == 422, refused.text
    detail = _error(refused)
    assert detail["code"] == "CONTAINER_SWITCH_INFEASIBLE"
    assert detail["violations"]

    # 拒绝后库里没有新版本：当前版本仍是 40GP。
    still = client.get(f"{PLANS}/{placed['id']}")
    assert still.json()["data"]["snapshot"]["container_slots"][0]["code"] == "40GP"

    accepted = _switch(client, placed["id"], code="20GP",
                       hash_=placed["plan_hash"], dry_run=False, allow_infeasible=True)
    assert accepted.status_code == 200, accepted.text
    row = accepted.json()["data"]
    assert row["snapshot"]["container_slots"][0]["code"] == "20GP"
    # 坐标原样保留，没有被静默挪动。
    assert row["snapshot"]["per_bin"][0]["coords"][0]["x"] == 9000
    # 结论：几何越界是硬错误，不可能判通过。
    assert row["validation"]["hard_error_codes"], row["validation"]
    assert row["validation"]["delivery_eligible"] is False
    assert row["delivery_eligible"] is False


def test_stale_hash_is_rejected(app_env):
    """乐观锁：拿旧 hash 切柜型必须 409，而不是覆盖别人的编辑。"""
    client = app_env
    parsed = _parse(client)
    plan = _manual(client, parsed, code="40GP")

    first = _switch(client, plan["id"], code="40HC", hash_=plan["plan_hash"],
                    dry_run=False)
    assert first.status_code == 200, first.text

    stale = _switch(client, plan["id"], code="20GP", hash_=plan["plan_hash"],
                    dry_run=False)
    assert stale.status_code == 409, stale.text
    assert _error(stale)["code"] == "PLAN_HASH_STALE"


def test_same_operation_id_returns_same_version(app_env):
    """重复点确认是幂等回放，不能连造两个版本。"""
    client = app_env
    parsed = _parse(client)
    plan = _manual(client, parsed, code="40GP")
    op = uuid.uuid4().hex

    one = _switch(client, plan["id"], code="40HC", hash_=plan["plan_hash"],
                  dry_run=False, operation_id=op)
    assert one.status_code == 200, one.text
    # 第二次用同一个 operation_id、同一个基准 hash（父版本没变，仍然有效）。
    two = _switch(client, plan["id"], code="40HC", hash_=plan["plan_hash"],
                  dry_run=False, operation_id=op)
    assert two.status_code == 200, two.text
    assert two.json()["data"]["revision"] == one.json()["data"]["revision"]


def test_noop_switch_is_rejected(app_env):
    """选的柜型和当前一样，不该凭空造一个版本。"""
    client = app_env
    parsed = _parse(client)
    plan = _manual(client, parsed, code="40GP")
    same = _switch(client, plan["id"], code="40GP", hash_=plan["plan_hash"],
                   dry_run=False)
    assert same.status_code == 409, same.text
    assert _error(same)["code"] == "CONTAINER_SWITCH_NOOP"


def test_unknown_container_code_is_refused(app_env):
    """未核实的柜型不许用，也不许静默回退成旧柜型。"""
    client = app_env
    parsed = _parse(client)
    plan = _manual(client, parsed, code="40GP")
    bad = _switch(client, plan["id"], code="99XX", hash_=plan["plan_hash"],
                  dry_run=True)
    assert bad.status_code == 422, bad.text
    assert _error(bad)["code"] == "CONTAINER_SWITCH_INVALID"


# ---------------------------------------------------------------------------
# 纯函数层：越界/超载/门高的分类
# ---------------------------------------------------------------------------

def _snapshot(code="40GP", coords=None):
    return {
        "mode": "MANUAL",
        "cargo_packages": [{"cargo_id": "A", "length_mm": 1000, "width_mm": 1000,
                            "height_mm": 1000, "gross_weight_kg": 100}],
        "container_slots": [{"slot": 0, "code": code}],
        "per_bin": [{"slot": 0, "code": code, "coords": coords or [], "unplaced": []}],
    }


def _coord(**kw):
    base = {"cargo_id": "A", "x": 0, "y": 0, "z": 0, "length_mm": 1000,
            "width_mm": 1000, "height_mm": 1000, "mass_kg": 100}
    base.update(kw)
    return base


def test_preview_classifies_overflow_per_axis():
    from app.services.simple_packing.container_switch import preview_switch

    snap = _snapshot("40GP", [_coord(x=6000, y=2000, z=0)])
    out = preview_switch(snap, [{"slot": 0, "code": "20GP"}])
    assert out["feasible"] is False
    axes = {v["axis"] for v in out["blocking"] if v["code"] == "OUT_OF_CONTAINER"}
    # 20GP 5850 长 / 2350 宽：x 超 1150，y 在 2350 内（2000+1000=3000 超），两轴都要报。
    assert "x" in axes and "y" in axes, out["violations"]
    x_hit = next(v for v in out["blocking"] if v.get("axis") == "x")
    assert x_hit["overshoot_mm"] == pytest.approx(1150, abs=1)


def test_preview_reports_door_height_as_advisory_not_blocking():
    from app.services.simple_packing.container_switch import preview_switch

    # 2500 高的货在 20GP（门高 2250、内高 2350）里：静止就超内高 → blocking；
    # 换 40HC（内高 2650、门高 2550）能站住，不报门高。
    tall = _snapshot("40GP", [_coord(height_mm=2500)])
    bad = preview_switch(tall, [{"slot": 0, "code": "20GP"}])
    assert any(v["code"] == "OUT_OF_CONTAINER" and v["axis"] == "z"
               for v in bad["blocking"]), bad["violations"]

    ok = preview_switch(tall, [{"slot": 0, "code": "40HC"}])
    assert ok["feasible"] is True, ok


def test_preview_reports_over_payload():
    from app.services.simple_packing.container_switch import preview_switch

    heavy = _snapshot("40GP", [_coord(mass_kg=999_999)])
    out = preview_switch(heavy, [{"slot": 0, "code": "20GP"}])
    over = [v for v in out["blocking"] if v["code"] == "OVER_PAYLOAD"]
    assert over, out["violations"]
    assert over[0]["overshoot_kg"] > 0


def test_switch_does_not_touch_coordinates():
    from app.services.simple_packing.container_switch import apply_switch

    snap = _snapshot("40GP", [_coord(x=500, y=300, z=0)])
    out = apply_switch(snap, [{"slot": 0, "code": "40HC"}])
    coord = out["per_bin"][0]["coords"][0]
    assert (coord["x"], coord["y"], coord["z"]) == (500, 300, 0)
    assert out["container_slots"][0]["code"] == "40HC"
    # 原快照不被原地修改（深拷贝）。
    assert snap["container_slots"][0]["code"] == "40GP"
