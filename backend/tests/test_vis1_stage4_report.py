"""Gate VIS-1 Stage 4 — engineering report fixes inside the existing guard rails.

Covers R1 dynamic container profiles, R2 real view status, R3 four views
(top/side/end/isometric), R4 A–I unplaced taxonomy/dedup, R5 append-only report
export records + versions, R6 scene source marker UNVERIFIED_SOURCE, R7 weight
semantics and capacity details, R8 fixed seven-part structure for both versions.
"""
from __future__ import annotations

import base64
import hashlib
import json

import fitz
import pytest

from app.services.simple_packing.v351_engineering_pdf import (
    TEMPLATE_VERSION, _view_png, build_client_pdf, build_internal_pdf,
    freeze_snapshot, inspect_pdf, report_status, unplaced_items, weight_stats,
)

HASH = "5" * 64


def _coord(cid, *, x=0, y=0, z=0, L=500, W=400, H=300, mass=50.0, basis="gross"):
    return {"cargo_id": cid, "x": float(x), "y": float(y), "z": float(z),
            "length_mm": float(L), "width_mm": float(W), "height_mm": float(H),
            "mass_kg": mass, "mass_basis": basis, "rotated": False,
            "support_below": [], "warnings": []}


def _snapshot():
    return {
        "cargo_packages": [
            {"cargo_id": "A-1", "cargo_name": "纸箱一"},
            {"cargo_id": "A-2", "cargo_name": "纸箱二"},
            {"cargo_id": "A-3", "cargo_name": "纸箱三"},
            {"cargo_id": "A-4", "cargo_name": "超高未装件"},
            {"cargo_id": "A-5", "cargo_name": "搜索未装件"},
        ],
        "per_bin": [
            {"slot": 0, "code": "40HC",
             "coords": [_coord("A-1", mass=50.0), _coord("A-2", x=600, mass=30.0)],
             "unplaced": ["A-4", "A-5"]},
            {"slot": 1, "code": "20GP",
             "coords": [_coord("A-3", L=420, W=380, H=280, mass=40.0)],
             "unplaced": ["A-4", "A-5"]},
        ],
        "unplaceable": [
            {"cargo_id": "A-4", "reason": "TOO_TALL", "message": "高过柜顶"},
            {"cargo_id": "A-5", "reason": "NO_POSITION", "message": "未找到可行位置"},
        ],
    }


def _frozen(snapshot=None, validation=None, **kw):
    snap = snapshot if snapshot is not None else _snapshot()
    val = validation if validation is not None else {
        "hard_error_codes": [], "customer_error_codes": [],
        "support_evidence_verified": True, "top_load_evidence_verified": True,
        "delivery_eligible": True,
    }
    return freeze_snapshot(snap, val, plan_id="vis1-plan", plan_hash=HASH,
                           rule_version="v4", plan_revision=4, **kw)


def _text(pdf: bytes) -> str:
    doc = fitz.open(stream=pdf, filetype="pdf")
    try:
        return "".join(p.get_text() for p in doc)
    finally:
        doc.close()


def _pages(pdf: bytes):
    return list(fitz.open(stream=pdf, filetype="pdf"))


def _jpeg() -> str:
    pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 120, 80), False)
    pix.set_rect(pix.irect, (20, 70, 110))
    return "data:image/jpeg;base64," + base64.b64encode(pix.tobytes("jpeg")).decode()


# --- R1/R3/R8: dynamic profiles, four views, fixed seven sections ----------

@pytest.mark.parametrize("builder", [build_client_pdf, build_internal_pdf])
def test_dynamic_profiles_and_four_views(builder):
    pdf = builder(_frozen())
    text = _text(pdf)
    # R1: both real codes appear; 40HC dimensions come from _PROFILES (2650 height etc.)
    assert "40HC" in text and "20GP" in text
    assert "1 × 40HC + 1 × 20GP" in text
    assert "11800×2350×2650" in text      # 40HC from get_profile
    assert "5850×2350×2350" in text       # 20GP from get_profile
    # R3: four deterministic engineering views per bin
    for cap in ("俯视 · 冻结坐标确定性绘制", "侧视 · 冻结坐标确定性绘制",
                "端视 · 冻结坐标确定性绘制", "等轴测视图 · 冻结坐标确定性绘制"):
        assert cap in text, f"缺少视图: {cap}"
    assert sum(len(p.get_images(full=True)) for p in _pages(pdf)) >= 8  # 2 bins × 4 views
    # R8: seven fixed parts in order
    sections = ["一、装箱总览", "二、三维装箱布局", "三、工程正投影视图", "四、单柜货物明细",
                "五、重量与空间统计", "六、未装货物及原因", "七、验证与交付记录"]
    pos = [text.index(s) for s in sections]
    assert pos == sorted(pos)
    assert TEMPLATE_VERSION in text


# --- R2: drawing badge status derived from validation ---------------------

def test_report_status_derived_not_hardcoded():
    assert report_status({}) == "NOT_ENOUGH_DATA"
    assert report_status({"validation": {"hard_error_codes": ["X"]}}) == "INFEASIBLE"
    base = {"hard_error_codes": [], "customer_error_codes": [],
            "support_evidence_verified": True, "top_load_evidence_verified": True,
            "delivery_eligible": True}
    assert report_status({"validation": base}) == "FEASIBLE"
    assert report_status({"validation": {**base, "top_load_evidence_verified": False}}) == "CONDITIONAL"
    assert report_status({"validation": {**base, "support_evidence_verified": False}}) == "CONDITIONAL"
    assert report_status({"validation": {**base, "delivery_eligible": False}}) == "CONDITIONAL"
    assert report_status({"validation": {**base, "customer_error_codes": ["C1"]}}) == "INFEASIBLE"


def test_view_png_is_none_for_unknown_profile_and_uses_real_code():
    """R1: unknown/missing code must not fall back to a fabricated 20GP drawing."""
    f = _frozen()
    b_ok = {"slot": 0, "code": "40HC", "coords": [_coord("A-1")], "unplaced": []}
    assert _view_png("top", b_ok, f, []) is not None
    assert _view_png("top", {"slot": 0, "code": "99ZZ", "coords": [_coord("A-1")]}, f, []) is None
    assert _view_png("top", {"slot": 0, "coords": [_coord("A-1")]}, f, []) is None


# --- R4: unified unplaced source + A–I taxonomy ----------------------------

def test_unplaced_dedup_and_taxonomy():
    f = _frozen()
    ups = unplaced_items(f)
    assert [u["cargo_id"] for u in ups] == ["A-4", "A-5"]
    by = {u["cargo_id"]: u for u in ups}
    assert by["A-4"]["reason_category"] == "A_GEOMETRY_IMPOSSIBLE"
    assert by["A-4"]["reason"] == "TOO_TALL" and by["A-4"]["message"] == "高过柜顶"
    assert by["A-5"]["reason_category"] == "F_SEARCH_FOUND_NO_POSITION"
    assert by["A-5"]["reason"] == "NO_POSITION"
    assert by["A-4"]["adjustable"] is False and by["A-4"]["retryable"] is False

    for builder in (build_client_pdf, build_internal_pdf):
        text = _text(builder(f))
        assert "未装货物共 2 件" in text          # not summed across 2 bins (would be 4)
        assert "TOO_TALL" in text and "A_GEOMETRY_IMPOSSIBLE" in text
        assert "F_SEARCH_FOUND_NO_POSITION" in text and "高过柜顶" in text


# --- R7: weight semantics and capacity -------------------------------------

def test_weight_stats_only_verified_gross():
    mixed = [_coord("M1", mass=50.0, basis="gross"),
             _coord("M2", mass=30.0, basis="line_total_net")]
    ws = weight_stats(mixed)
    assert ws["complete"] is False and ws["formal_kg"] is None
    assert ws["verified_kg"] == 50.0 and ws["other_kg"] == 30.0
    allg = [_coord("G1", mass=50.0, basis="gross"),
            _coord("G2", mass=30.0, basis="line_total_gross")]
    ws2 = weight_stats(allg)
    assert ws2["complete"] is True and ws2["formal_kg"] == 80.0
    missing = [_coord("G1", mass=None, basis="gross")]
    assert weight_stats(missing)["complete"] is False


def test_mixed_weight_semantics_is_never_reported_as_formal_gross():
    snap = _snapshot()
    snap["per_bin"][0]["coords"][1]["mass_basis"] = "line_total_net"
    text = _text(build_client_pdf(_frozen(snap)))
    assert "重量口径：未全部核实为 G.W." in text
    assert "无法确定" in text
    # N.W.-class mass must never be presented as formal G.W. or used for residual payload
    assert "规划质量 30.0 kg" in text
    assert "80.0 kg（2 件已核实 G.W.）" not in text
    # capacity details present
    assert "最大载重(kg)" in text and "剩余载重(kg)" in text and "地板承载(kg/m²)" in text


def test_all_gross_yields_formal_gross_and_residual():
    text = _text(build_client_pdf(_frozen()))
    # formal gross sums 50 + 30 + 40 = 120 kg across 3 verified gross pieces
    assert "重量口径：全部已装件均为已核实 G.W." in text
    assert "120.0 kg" in text
    assert "超载/口径说明" in text


# --- R6: scene source marker ------------------------------------------------

@pytest.mark.parametrize("builder", [build_client_pdf, build_internal_pdf])
def test_scenes_marked_unverified_source(builder):
    snap_meta = {"source": "CLIENT_UPLOAD", "source_verified": False,
                 "marker": "UNVERIFIED_SOURCE", "plan_hash": HASH, "bins": ["0"]}
    f = _frozen(scene_capture=snap_meta)
    pdf = builder(f, {"0": {"iso": _jpeg()}})
    text = _text(pdf)
    assert "UNVERIFIED_SOURCE" in text
    assert "客户端上传截图" in text
    page = next(p for p in _pages(pdf) if p.get_text().split("\n")[1].startswith("三维实景 · 柜1"))
    assert len(page.get_images(full=True)) >= 1


# --- R5 + R6: endpoint records, versions, traceability ---------------------

def _confirmed_plan(app_env) -> dict:
    import test_v351_plan_contract as base
    packages = [base._cargo("A")]
    auto = base._create(app_env, "vis1-stage4-report", base._snapshot(packages=packages), packages)
    placed = base._confirm(app_env, auto["id"], auto["plan_hash"], "A").json()["data"]
    validated = app_env.post(
        f"/api/v1/loading/simple-packing/v351/plans/{placed['id']}/validate",
        json={"validation": {"hard_error_codes": [], "top_load_evidence_verified": True}})
    assert validated.status_code == 200, validated.text
    row = validated.json()["data"]
    confirmed = app_env.post(
        f"/api/v1/loading/simple-packing/v351/plans/{row['id']}/confirm",
        json={"operator": "qa"})
    assert confirmed.status_code == 200, confirmed.text
    return confirmed.json()["data"]


def test_export_records_versions_and_headers(app_env):
    from app.db import session as db_session
    from app.models.v351_plan import V351ReportExport

    plan = _confirmed_plan(app_env)
    body = {"frozen": {"plan_id": plan["id"], "plan_hash": plan["plan_hash"]},
            "file_name": "追溯测试", "report_name": "追溯测试"}

    r1 = app_env.post("/api/v1/loading/simple-packing/v351/report/client", json=body)
    r2 = app_env.post("/api/v1/loading/simple-packing/v351/report/client", json=body)
    r3 = app_env.post("/api/v1/loading/simple-packing/v351/report/internal",
                      json={**body, "scenes": {"0": {"iso": _jpeg()}}})
    for r in (r1, r2, r3):
        assert r.status_code == 200, r.text
        assert r.headers["x-report-id"] and len(r.headers["x-report-id"]) == 36
        assert r.headers["x-report-template-version"] == TEMPLATE_VERSION
        assert r.headers["x-report-plan-changed"] == "false"
        assert r.headers["x-report-export-timestamp"]
    assert r1.headers["x-report-version"] == "1"
    assert r2.headers["x-report-version"] == "2"
    assert r1.headers["x-report-version-count"] == "1"
    assert r2.headers["x-report-version-count"] == "2"
    assert r1.headers["x-report-id"] != r2.headers["x-report-id"]
    assert r3.headers["x-report-version"] == "1"          # separate kind
    assert r3.headers["x-report-kind"] == "internal"

    # Report embeds its own id / version / template / plan revision / hash.
    text = _text(r1.content)
    assert r1.headers["x-report-id"][:8] in text
    assert "Plan Revision" in text and str(plan.get("revision")) in text
    assert plan["plan_hash"][:16] in text
    assert "模板版本" in text and TEMPLATE_VERSION in text
    # R6 marker present when client uploads scenes
    text3 = _text(r3.content)
    assert "UNVERIFIED_SOURCE" in text3
    assert "CLIENT_UPLOAD" in text3 or "客户端上传" in text3

    db = db_session.SessionLocal()
    try:
        rows = db.query(V351ReportExport).filter(
            V351ReportExport.plan_id == plan["id"]).order_by(V351ReportExport.report_version).all()
        assert len(rows) == 3
        client_rows = [x for x in rows if x.report_kind == "client"]
        assert [x.report_version for x in client_rows] == [1, 2]
        assert all(x.report_id in (r1.headers["x-report-id"], r2.headers["x-report-id"], r3.headers["x-report-id"])
                   for x in rows)
        assert all(x.template_version == TEMPLATE_VERSION for x in rows)
        assert all(x.plan_revision == int(plan.get("revision")) for x in rows)
        assert all(x.report_payload_digest == hashlib.sha256(r.content).hexdigest()
                   for x, r in zip(client_rows, (r1, r2)))
        assert all(x.source_snapshot_hash and x.validator_result_hash for x in rows)
        row3 = next(x for x in rows if x.report_kind == "internal")
        sc = json.loads(row3.scene_capture_json)
        assert sc["marker"] == "UNVERIFIED_SOURCE" and sc["plan_hash"] == plan["plan_hash"]
        assert sc["source"] == "CLIENT_UPLOAD" and sc["source_verified"] is False
    finally:
        db.close()


def test_plan_changed_flag_and_unique_version_constraint(app_env):
    from datetime import datetime

    from sqlalchemy.exc import IntegrityError
    from app.db import session as db_session
    from app.models.v351_plan import V351ReportExport

    plan = _confirmed_plan(app_env)
    db = db_session.SessionLocal()
    try:
        # An earlier export for the same plan_id & kind but an old plan_hash.
        db.add(V351ReportExport(
            report_id="old-report-id", plan_id=plan["id"], plan_hash="f" * 64,
            plan_revision=1, report_version=1, report_kind="client",
            source_snapshot_hash="a" * 64, validator_result_hash="b" * 64,
            report_payload_digest="c" * 64, export_timestamp=datetime.now(),
            template_version="old-template",
        ))
        db.commit()
        # Unique constraint: same (plan_id, plan_hash, kind, version) cannot be duplicated.
        db.add(V351ReportExport(
            report_id="dup-report-id", plan_id=plan["id"], plan_hash="f" * 64,
            plan_revision=1, report_version=1, report_kind="client",
            source_snapshot_hash="a" * 64, validator_result_hash="b" * 64,
            report_payload_digest="c" * 64, export_timestamp=datetime.now(),
            template_version="old-template",
        ))
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()
    finally:
        db.close()

    resp = app_env.post(
        "/api/v1/loading/simple-packing/v351/report/client",
        json={"frozen": {"plan_id": plan["id"], "plan_hash": plan["plan_hash"]}, "file_name": "变版"})
    assert resp.status_code == 200, resp.text
    assert resp.headers["x-report-plan-changed"] == "true"
    # New plan_hash starts its own version sequence at 1; old row remains untouched.
    assert resp.headers["x-report-version"] == "1"
    assert resp.headers["x-report-version-count"] == "2"
