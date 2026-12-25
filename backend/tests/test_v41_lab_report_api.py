"""实验室 PDF 报告的 HTTP 契约。

报告层本身在 ``test_loading_lab_report.py`` 里测。这里只钉接口边界：

1. 端点只读——导出前后 revision / plan_hash 不变；
2. 快照结构不对时返回 **422 + 可读原因**，不是 500；
3. 响应头把 ``X-Export-Kind`` 标成 ``lab-experiment``，让任何脚本在读到
   字节之前就能区分"实验记录"与"正式交付"。
"""

from __future__ import annotations

import base64
import uuid
from pathlib import Path

import fitz
import pytest

ROOT = Path(__file__).resolve().parents[2]
SAMPLE_DIR = ROOT / "samples" / "v41"

PARSE = "/api/v1/loading/simple-packing/parse"
MANUAL = "/api/v1/loading/simple-packing/v351/manual-plans"
PLANS = "/api/v1/loading/simple-packing/v351/plans"


@pytest.fixture
def client(app_env):
    return app_env


def _error(resp) -> dict:
    body = resp.json()
    return body.get("error") or body.get("detail") or {}


def _parse(client, name: str) -> dict:
    path = SAMPLE_DIR / name
    resp = client.post(PARSE, files={"file": (
        path.name, path.read_bytes(),
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")})
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]


def _manual(client, parsed, *, code: str = "20GP") -> dict:
    resp = client.post(MANUAL, json={
        "case_key": f"V41:LABPDF:{uuid.uuid4().hex[:8]}",
        "parse_session_id": parsed["parse_session_id"],
        "slots": [{"code": code}],
        "profile_id": "generic",
    })
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]


def _jpeg_data_url() -> str:
    pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 160, 100), 0)
    pix.set_rect(pix.irect, (210, 220, 232))
    return "data:image/jpeg;base64," + base64.b64encode(
        pix.tobytes("jpg", jpg_quality=90)).decode("ascii")


def _snapshot(parsed: dict, plan: dict, cargo_ids: list[str]) -> dict:
    placements = [
        {
            "package_id": cid, "name": cid, "x_mm": index * 1100, "y_mm": 0, "z_mm": 0,
            "length_mm": 1000, "width_mm": 800, "height_mm": 600, "rotated": False,
            "gross_weight_kg": 100.0, "volume_m3": 0.48, "support_ids": [],
            "support_ratio": 1.0, "on_floor": True, "landing_status": "SETTLED",
        }
        for index, cid in enumerate(cargo_ids)
    ]
    return {
        "schema": "lab-snapshot/1",
        "kind": "LAB_EXPERIMENT",
        "exported_at": "2026-12-07T15:40:00",
        "warning": "这是三维物理实验室的实验会话快照，不是正式装柜方案。",
        "plan": {
            "plan_id": plan["id"], "plan_hash": plan["plan_hash"], "slot": 0,
            "container_code": "20GP",
            "interior": {"length_mm": 5850, "width_mm": 2350, "height_mm": 2350},
        },
        "summary": {
            "placed_count": len(placements), "pool_count": 0, "staged_count": 0,
            "package_count": len(placements), "placed_volume_m3": 0.48 * len(placements),
            "interior_volume_m3": 32.3, "volume_utilization": 0.03,
            "placed_mass_kg": 100.0 * len(placements), "mass_unknown_count": 0,
            "history_steps": len(placements),
            "history_labels": [f"装入 {c}" for c in cargo_ids],
        },
        "placements": placements,
        "staged": [],
        "pool": [],
        "states": {c: "LAB_PLACED" for c in cargo_ids},
        "baseline_ids": [],
        "business": {
            "status": "BUSINESS_FEASIBLE", "severity": "ok", "reason": "VALIDATOR_PASS",
            "message": "服务端校验通过。", "placed_count": len(placements),
            "hard_error_codes": [], "customer_error_codes": [], "warning_codes": [],
        },
    }


def _report(client, plan_id: str, snapshot: dict, images: dict | None = None):
    return client.post(f"{PLANS}/{plan_id}/lab-report.pdf", json={
        "snapshot": snapshot,
        "images": images or {},
        "name": "DEMO2026001",
    })


def test_lab_report_returns_a_pdf_with_the_real_captures(client):
    parsed = _parse(client, "lab_stack_20gp.xlsx")
    plan = _manual(client, parsed)
    cargo_ids = [p["package_id"] for p in parsed["packages"][:2]]
    images = {v: _jpeg_data_url() for v in ("iso", "top", "front", "side")}

    resp = _report(client, plan["id"], _snapshot(parsed, plan, cargo_ids), images)
    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"].startswith("application/pdf")
    assert resp.content[:5] == b"%PDF-"
    # 实验文件必须能在字节之前被识别：脚本据此拒绝把它当正式方案转发。
    assert resp.headers["x-export-kind"] == "lab-experiment"

    doc = fitz.open(stream=resp.content, filetype="pdf")
    assert doc.page_count >= 3
    assert "LAB EXPERIMENT" in doc[0].get_text()
    assert len(doc[1].get_images(full=True)) == 4


def test_lab_report_does_not_touch_the_plan(client):
    """导出是只读动作：revision 与 plan_hash 必须一个数都不变。"""
    parsed = _parse(client, "lab_stack_20gp.xlsx")
    plan = _manual(client, parsed)
    before = client.get(f"{PLANS}/{plan['id']}").json()["data"]

    resp = _report(client, plan["id"], _snapshot(parsed, plan, ["V41-S1"]))
    assert resp.status_code == 200, resp.text

    after = client.get(f"{PLANS}/{plan['id']}").json()["data"]
    assert after["revision"] == before["revision"]
    assert after["plan_hash"] == before["plan_hash"]


def test_snapshot_from_a_formal_plan_is_rejected(client):
    """正式 Plan 的 JSON 不能被当成实验室快照出图。"""
    parsed = _parse(client, "lab_stack_20gp.xlsx")
    plan = _manual(client, parsed)
    snap = _snapshot(parsed, plan, ["V41-S1"])
    snap["kind"] = "CANONICAL_PLAN"

    resp = _report(client, plan["id"], snap)
    assert resp.status_code == 422, resp.text
    assert _error(resp)["code"] == "LAB_SNAPSHOT_INVALID"


def test_unknown_plan_is_404(client):
    parsed = _parse(client, "lab_stack_20gp.xlsx")
    plan = _manual(client, parsed)
    resp = _report(client, "no-such-plan", _snapshot(parsed, plan, ["V41-S1"]))
    assert resp.status_code == 404, resp.text


# ---------------------------------------------------------------------------
# 报告命名：文件名归用户，实验编号归快照
# ---------------------------------------------------------------------------

def _disposition(resp) -> str:
    from urllib.parse import unquote
    return unquote(resp.headers.get("content-disposition", ""))


def _first_page_text(resp) -> str:
    doc = fitz.open(stream=resp.content, filetype="pdf")
    return doc[0].get_text()


def test_lab_report_uses_the_custom_report_name(client):
    """填了名字 → 文件名就是它，页眉印「报告名称」，但实验编号仍是 plan id。"""
    parsed = _parse(client, "lab_stack_20gp.xlsx")
    plan = _manual(client, parsed)
    snap = _snapshot(parsed, plan, ["V41-S1"])

    resp = client.post(f"{PLANS}/{plan['id']}/lab-report.pdf", json={
        "snapshot": snap, "images": {}, "name": "示例机械-3柜-8月批次"})
    assert resp.status_code == 200, resp.text

    assert "示例机械-3柜-8月批次.pdf" in _disposition(resp)
    text = _first_page_text(resp)
    assert "报告名称：示例机械-3柜-8月批次" in text
    # 实验编号是可追溯的锚点，改名不能把它一起改掉。
    assert "实验编号：" in text and plan["id"] in text


def test_lab_report_without_name_keeps_the_template(client):
    """没填名字 → 文件名回到 lab-柜型-件数-日期，页眉的报告名称回落到 plan id。"""
    import re

    parsed = _parse(client, "lab_stack_20gp.xlsx")
    plan = _manual(client, parsed)
    snap = _snapshot(parsed, plan, ["V41-S1"])

    resp = client.post(f"{PLANS}/{plan['id']}/lab-report.pdf", json={
        "snapshot": snap, "images": {}})
    assert resp.status_code == 200, resp.text

    assert re.search(r"lab-20GP-1pcs-\d{8}-装箱报告\.pdf", _disposition(resp)), _disposition(resp)
    text = _first_page_text(resp)
    assert plan["id"] in text
