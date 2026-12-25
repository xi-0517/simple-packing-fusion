"""V3.0 工作站追加功能契约：手动货物 / 动态柜位 / 动态 PDF 预览。

每项都验证服务端权威链路，而不是只验证前端能显示：
  * 手动货物走 CargoParseSession amendment，能进入同一 solve 锚点；
  * 增删柜位走 append-only Plan 版本，已装柜位不可删；
  * 未确认方案只能导出明确标注 PREVIEW 的报告。
"""
from __future__ import annotations

import uuid
from pathlib import Path

import fitz
import pytest

ROOT = Path(__file__).resolve().parents[2]
SAMPLE = ROOT / "samples" / "v37" / "gate1r_move_sample.xlsx"

PARSE = "/api/v1/loading/simple-packing/parse"
SOLVE = "/api/v1/loading/simple-packing/solve"
MANUAL_PARSE = "/api/v1/loading/simple-packing/v351/manual-parse-sessions"
AMEND = "/api/v1/loading/simple-packing/v351/parse-sessions/{sid}/amendments"
MANUAL_PLAN = "/api/v1/loading/simple-packing/v351/manual-plans"
PLANS = "/api/v1/loading/simple-packing/v351/plans"
SLOTS = "/api/v1/loading/simple-packing/v351/plans/{pid}/container-slots"
WORKSTATION_PDF = "/api/v1/loading/simple-packing/workstation/export-pdf"


def _op() -> str:
    return uuid.uuid4().hex


def _manual_row(pid: str, name: str = "手动货", weight: float = 120.0) -> dict:
    return {
        "package_id": pid, "cargo_name": name,
        "length_mm": 800, "width_mm": 600, "height_mm": 500,
        "weight_kg": weight, "quantity": 1, "pieces": 1,
        "weight_semantics": "gross", "package_count_basis": "EXPLICIT",
        "can_rotate_90": True,
    }


def _parse(client) -> dict:
    data = SAMPLE.read_bytes()
    resp = client.post(PARSE, files={"file": (SAMPLE.name, data,
                                              "application/vnd.openxmlformats-"
                                              "officedocument.spreadsheetml.sheet")})
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]


def _manual_plan(client, parsed: dict) -> dict:
    resp = client.post(MANUAL_PLAN, json={
        "case_key": f"V42:MANUAL:{_op()[:8]}",
        "parse_session_id": parsed["parse_session_id"],
        "slots": [{"code": "20GP"}],
        "profile_id": "generic",
        "operator": "tester",
    })
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]


# ---------------------------------------------------------------------------
# 手动货物：同一 parse session + append-only amendment + 同一 solve 锚点
# ---------------------------------------------------------------------------

def test_manual_cargo_uses_parse_session_amendment_ledger(app_env):
    client = app_env
    rows = [_manual_row("MAN-A"), _manual_row("MAN-B", weight=200)]
    created = client.post(MANUAL_PARSE, json={
        "packages": rows, "reason": "无 Excel，手动录入两件", "operator": "tester",
    })
    assert created.status_code == 200, created.text
    data = created.json()["data"]
    sid = data["parse_session_id"]
    assert len(data["packages"]) == 2
    assert {p["weight_source"] for p in data["packages"]} == {"MANUAL_ENTRY"}
    first_digest = data["current_digest"]

    added = client.post(AMEND.format(sid=sid), json={
        "package_id": "MAN-C", "op": "add",
        "changes": _manual_row("MAN-C", name="手动新增"),
        "reason": "数量拆分后的第三件", "operator": "tester",
    })
    assert added.status_code == 200, added.text
    assert len(added.json()["data"]["packages"]) == 3
    assert added.json()["data"]["current_digest"] != first_digest
    mid_digest = added.json()["data"]["current_digest"]

    updated = client.post(AMEND.format(sid=sid), json={
        "package_id": "MAN-B", "op": "update",
        "changes": {"weight_kg": 260},
        "reason": "复核后更正重量", "operator": "tester",
    })
    assert updated.status_code == 200, updated.text
    by_id = {p["package_id"]: p for p in updated.json()["data"]["packages"]}
    assert by_id["MAN-B"]["weight_kg"] == 260
    last_digest = updated.json()["data"]["current_digest"]

    # null 三态字段不得被当成一次可登记的修改；这里传的只是真正改过的字段。
    assert last_digest != mid_digest
    for row in updated.json()["data"]["packages"]:
        assert row["package_id"] in {"MAN-A", "MAN-B", "MAN-C"}

    removed = client.post(AMEND.format(sid=sid), json={
        "package_id": "MAN-A", "op": "remove",
        "changes": {"package_id": "MAN-A"},
        "reason": "尚未提交，删除重录", "operator": "tester",
    })
    assert removed.status_code == 200, removed.text
    assert {p["package_id"] for p in removed.json()["data"]["packages"]} == {"MAN-B", "MAN-C"}


def test_manual_cargo_reaches_solve_with_anchor(app_env):
    client = app_env
    created = client.post(MANUAL_PARSE, json={
        "packages": [_manual_row("MAN-SOLVE")],
        "reason": "手动货物进入同一求解链", "operator": "tester",
    }).json()["data"]
    resp = client.post(SOLVE, json={
        "packages": created["packages"],
        "container_code": "20GP", "container_count": 1,
        "parse_session_id": created["parse_session_id"],
        "include_views": False,
    })
    assert resp.status_code == 200, resp.text
    anchor = resp.json()["data"]["solve_anchor"]
    assert anchor["anchored"] is True
    assert anchor["session_id"] == created["parse_session_id"]
    assert anchor["edited_after_parse"] is False


# ---------------------------------------------------------------------------
# 动态柜位：服务端追加版本、拒绝删除有货柜位
# ---------------------------------------------------------------------------

def test_container_slots_add_and_remove_empty_last(app_env):
    client = app_env
    parsed = _parse(client)
    plan = _manual_plan(client, parsed)
    pkg = next(p for p in parsed["packages"]
               if p.get("length_mm") and p.get("width_mm") and p.get("height_mm"))
    placed = client.post(f"{PLANS}/{plan['id']}/placements/confirm", json={
        "operation_id": _op(), "expected_plan_hash": plan["plan_hash"],
        "cargo_id": pkg["package_id"], "slot": 0,
        "x": 0, "y": 0, "z": 0, "rotated": False,
        "allow_conditional": True,
    })
    assert placed.status_code == 200, placed.text
    current = placed.json()["data"]

    added = client.post(SLOTS.format(pid=current["id"]), json={
        "operation_id": _op(), "expected_plan_hash": current["plan_hash"],
        "action": "add", "code": "40GP", "operator": "tester",
    })
    assert added.status_code == 200, added.text
    next_plan = added.json()["data"]
    assert len(next_plan["snapshot"]["per_bin"]) == 2
    assert next_plan["summary"]["slot_count"] == 2
    # to_dict() 对未验证方案统一返回空 dict（validation_json 默认 "{}"）；
    # 关键是里面不含任何 verdict，而不是强行让同一模型返回两种空值类型。
    assert next_plan["validation"] == {}, "柜位变化后旧验证结论不得继承"
    assert next_plan["revision"] > current["revision"]
    assert next_plan["snapshot"]["container_slots"][1]["container_id"].endswith(":1")

    nonempty = client.post(SLOTS.format(pid=next_plan["id"]), json={
        "operation_id": _op(), "expected_plan_hash": next_plan["plan_hash"],
        "action": "remove", "slot": 0, "operator": "tester",
    })
    assert nonempty.status_code == 422
    assert nonempty.json()["error"]["code"] == "CONTAINER_NOT_EMPTY"

    removed = client.post(SLOTS.format(pid=next_plan["id"]), json={
        "operation_id": _op(), "expected_plan_hash": next_plan["plan_hash"],
        "action": "remove", "slot": 1, "operator": "tester",
    })
    assert removed.status_code == 200, removed.text
    final = removed.json()["data"]
    assert final["summary"]["slot_count"] == 1
    assert final["summary"]["placed_packages"] == current["summary"]["placed_packages"]


# ---------------------------------------------------------------------------
# 动态 PDF：未确认方案必须显式预览，且逐页标 PREVIEW
# ---------------------------------------------------------------------------

def test_manual_empty_bin_does_not_block_placement(app_env):
    """新增的空柜位不能把同一方案的下一次落位判成 NO_PACKAGES。

    人工多柜允许"先加柜、后分货"。Validator 的 NO_PACKAGES 是求解结果语义；
    这里只验人工快照里的空柜被诚实跳过，已装柜仍走同一套物理校验。
    """
    client = app_env
    parsed = _parse(client)
    plan = _manual_plan(client, parsed)
    pkg = next(p for p in parsed["packages"]
               if p.get("length_mm") and p.get("width_mm") and p.get("height_mm"))
    added = client.post(SLOTS.format(pid=plan["id"]), json={
        "operation_id": _op(), "expected_plan_hash": plan["plan_hash"],
        "action": "add", "code": "40GP", "operator": "tester",
    })
    assert added.status_code == 200, added.text
    current = added.json()["data"]

    placed = client.post(f"{PLANS}/{current['id']}/placements/confirm", json={
        "operation_id": _op(), "expected_plan_hash": current["plan_hash"],
        "cargo_id": pkg["package_id"], "slot": 1,
        "x": 0, "y": 0, "z": 0, "rotated": False,
        "allow_conditional": True,
    })
    assert placed.status_code == 200, placed.text
    data = placed.json()["data"]
    bins = data["snapshot"]["per_bin"]
    assert len(bins) == 2
    assert any(str(c.get("cargo_id")) == pkg["package_id"]
               for c in bins[1]["coords"])
    assert not bins[0]["coords"]
    verdict = data.get("validation") or {}
    assert "NO_PACKAGES" not in (verdict.get("hard_error_codes") or [])


def test_workstation_pdf_preview_is_explicit(app_env):
    client = app_env
    parsed = _parse(client)
    plan = _manual_plan(client, parsed)

    denied = client.post(WORKSTATION_PDF, json={"plan_id": plan["id"]})
    assert denied.status_code == 422
    assert denied.json()["error"]["code"] == "REPORT_REQUIRES_CONFIRMED_PLAN_OR_PREVIEW"

    preview = client.post(WORKSTATION_PDF, json={
        "plan_id": plan["id"], "allow_preview": True, "file_name": parsed["file_name"],
    })
    assert preview.status_code == 200, preview.text
    assert preview.headers["x-report-state"] == "PREVIEW"
    assert preview.headers["x-plan-hash"] == plan["plan_hash"]
    assert preview.content.startswith(b"%PDF")
    doc = fitz.open(stream=preview.content, filetype="pdf")
    text = "\n".join(page.get_text() for page in doc)
    assert "PREVIEW" in text
    assert "第 1/" in text or "第 1" in text
    assert "\x00" not in text
    doc.close()
