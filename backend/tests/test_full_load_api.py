"""V2.1 满载寻优与导入页列识别的 HTTP 层测试。"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
# Was an absolute desktop path before, so the two sample tests
# silently skipped on every other machine. The sample lives in the project's
# local samples/ area (gitignored); REQUIRED_SAMPLES.md records what is needed.
SAMPLE = Path(os.environ.get("SAMPLE_MECH_SAMPLE")
              or ROOT / "samples" / "DEMO-2026023.xlsx")


def test_detect_columns_endpoint(app_env):
    if not SAMPLE.is_file():
        pytest.xfail("NOT_COVERED(REQ_SAMPLE): 示例机械专项样本不在本机")
    with SAMPLE.open("rb") as fh:
        resp = app_env.post(
            "/api/v1/loading/simple-packing/detect-columns",
            files={"file": ("DEMO-2026023.xlsx", fh,
                            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        )
    assert resp.status_code == 200, resp.text[:300]
    data = resp.json()["data"]
    assert data["sheets"]
    four = data["sheets"][0]["four_columns"]
    assert set(four) == {"name", "size", "weight", "quantity"}
    assert any(c["field"] == "cargo_name" for c in four["name"])
    assert any(c["field"] == "dimensions" for c in four["size"])
    assert "示例机械" in (data.get("detected_company") or "")


def test_parse_with_column_mapping(app_env):
    if not SAMPLE.is_file():
        pytest.xfail("NOT_COVERED(REQ_SAMPLE): 示例机械专项样本不在本机")
    with SAMPLE.open("rb") as fh:
        resp = app_env.post(
            "/api/v1/loading/simple-packing/parse",
            files={"file": ("DEMO-2026023.xlsx", fh,
                            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
            data={"column_mapping": '{"name":"B","size":"L","weight":"I","quantity":"G"}'},
        )
    assert resp.status_code == 200, resp.text[:300]
    data = resp.json()["data"]
    assert data["column_recognition"]["mode"] == "manual_override"
    assert len(data["column_recognition"]["applied"]) == 4
    assert data["summary"]["total_packages"] > 0
    # REMARKS must survive the parse -> browser round-trip; otherwise the
    # P（双层）two-layer rule silently disappears before the optimizer sees it.
    p_sales = [p for p in data["packages"] if p.get("p_sales_exact_two_layers")]
    assert p_sales
    assert all("P（双层）" in (p.get("remarks") or "") for p in p_sales)


def test_profiles_endpoint_lists_all_customers(app_env):
    resp = app_env.get("/api/v1/loading/simple-packing/full-load/profiles")
    assert resp.status_code == 200, resp.text[:300]
    ids = [p["profile_id"] for p in resp.json()["data"]["profiles"]]
    # Fusion migrates only the packing-relevant profiles (see SOURCE_PROVENANCE.md).
    for wanted in ("generic", "sample"):
        assert wanted in ids


def test_db_profile_solve_endpoint(app_env):
    """db: 档案必须真的能在求解里生效。

    Gate 1 / N-05: this used to ``pytest.skip`` whenever the isolated test
    database had no customer profile — a silent gap that let the whole
    ``db:`` branch ship unverified.  The test now seeds its own profile in the
    same isolated SQLite file, so the branch always executes.
    """
    from app.db import session as db_session
    from app.models.entities import CustomerRuleProfile

    session = db_session.SessionLocal()
    try:
        seeded = CustomerRuleProfile(
            name="N-05 隔离测试客户", version=1, enabled=True,
            aliases_json='["N05TEST"]',
            rules_json="[]", defaults_json="{}", objectives_json="[]",
            validation_json="{}",
        )
        session.add(seeded)
        session.commit()
        seeded_id = seeded.id
    finally:
        session.close()

    profiles = app_env.get("/api/v1/loading/simple-packing/full-load/profiles").json()["data"]["profiles"]
    db_ids = [p["profile_id"] for p in profiles if str(p["profile_id"]).startswith("db:")]
    assert f"db:{seeded_id}" in db_ids, "已写入的客户档案必须出现在可选清单里"
    payload = {
        "packages": [
            {"cargo_id": "T-1", "length_mm": 1200, "width_mm": 800,
             "height_mm": 600, "gross_weight_kg": 300},
            {"cargo_id": "T-2", "length_mm": 1200, "width_mm": 800,
             "height_mm": 600, "gross_weight_kg": 200},
        ],
        "profile_id": db_ids[0],
        "container_codes": ["40HC"],
        "options": {"multistart_starts": 1, "alns_iterations": 1, "alns_seconds": 1},
    }
    resp = app_env.post("/api/v1/loading/simple-packing/full-load/solve", json=payload)
    assert resp.status_code == 200, resp.text[:300]
    assert resp.json()["data"]["result"]["total"] == 2


def test_full_load_pdf_endpoint_reuses_solve_result(app_env):
    solve_payload = {
        "packages": [
            {"cargo_id": "P-1", "cargo_name": "同一品名", "length_mm": 900,
             "width_mm": 800, "height_mm": 600, "gross_weight_kg": 200},
            {"cargo_id": "P-2", "cargo_name": "同一品名", "length_mm": 900,
             "width_mm": 800, "height_mm": 600, "gross_weight_kg": 200},
        ],
        "profile_id": "generic", "container_codes": ["20GP"],
        "options": {"multistart_starts": 1, "alns_iterations": 1, "alns_seconds": 1},
    }
    solved = app_env.post("/api/v1/loading/simple-packing/full-load/solve",
                          json=solve_payload)
    assert solved.status_code == 200, solved.text[:300]
    result = solved.json()["data"]
    resp = app_env.post("/api/v1/loading/simple-packing/full-load/export-pdf",
                        json={"result": result, "file_name": "接口测试.xlsx"})
    assert resp.status_code == 200, resp.text[:300]
    assert resp.headers["content-type"].startswith("application/pdf")
    assert resp.content[:4] == b"%PDF"
    assert result["result_id"] == resp.headers["x-result-id"]


def test_container_library_endpoints(app_env, monkeypatch, tmp_path):
    """内置柜型只读；自定义柜型可保存、回读，且不写回生产柜型常量。"""
    from app.api import simple_packing as api

    fake = tmp_path / "container_library.json"
    fake.write_text('{"version":1,"containers":[]}', encoding="utf-8")
    monkeypatch.setattr(api, "CONTAINER_LIBRARY_FILE", fake)

    url = "/api/v1/loading/simple-packing/container-library"
    got = app_env.get(url)
    assert got.status_code == 200, got.text[:300]
    data = got.json()["data"]
    assert "20GP" in [c["code"] for c in data["builtins"]]
    assert data["customs"] == []

    item = {"id": "c1", "name": "20GP 实测加长", "code": "20GP",
            "overrides": {"internal_length_mm": 6200, "max_payload_kg": 30000}}
    saved = app_env.post(url, json={"containers": [item]})
    assert saved.status_code == 200, saved.text[:300]
    assert saved.json()["data"]["saved"] == 1

    reread = app_env.get(url).json()["data"]
    custom = reread["customs"][0]
    assert custom["overrides"]["internal_length_mm"] == 6200
    assert custom["resolved"]["internal_length_mm"] == 6200
    builtin_20gp = next(c for c in reread["builtins"] if c["code"] == "20GP")
    assert builtin_20gp["internal_length_mm"] == 5850  # 权威源未被改写


def test_container_library_rejects_unknown_base(app_env, monkeypatch, tmp_path):
    from app.api import simple_packing as api

    fake = tmp_path / "container_library.json"
    fake.write_text('{"version":1,"containers":[]}', encoding="utf-8")
    monkeypatch.setattr(api, "CONTAINER_LIBRARY_FILE", fake)
    resp = app_env.post("/api/v1/loading/simple-packing/container-library", json={
        "containers": [{"id": "x", "name": "无效柜型", "code": "NO-SUCH-BOX", "overrides": {}}],
    })
    assert resp.status_code == 422
    assert "CONTAINER_LIBRARY_INVALID" in resp.text


def test_full_load_solve_with_custom_slot(app_env):
    """自定义柜长 6200mm 能装 6100mm 货；标准 20GP 装不下。"""
    base = {
        "packages": [{"cargo_id": "LONG-1", "length_mm": 6100, "width_mm": 1000,
                      "height_mm": 800, "gross_weight_kg": 500}],
        "profile_id": "generic", "container_codes": ["20GP"],
        "options": {"multistart_starts": 1, "alns_iterations": 1, "alns_seconds": 1},
    }
    url = "/api/v1/loading/simple-packing/full-load/solve"
    preset = app_env.post(url, json=base)
    assert preset.status_code == 200, preset.text[:300]
    assert preset.json()["data"]["result"]["placed"] == 0

    custom = dict(base, slots=[{
        "code": "20GP", "overrides": {"internal_length_mm": 6200, "max_payload_kg": 30000},
    }])
    resp = app_env.post(url, json=custom)
    assert resp.status_code == 200, resp.text[:300]
    data = resp.json()["data"]
    assert data["result"]["placed"] == 1
    assert data["request"]["container_slots"][0]["overrides"]["internal_length_mm"] == 6200


def test_full_load_solve_endpoint(app_env):
    payload = {
        "packages": [
            {"cargo_id": "ZY-1", "length_mm": 1000, "width_mm": 1000,
             "height_mm": 800, "gross_weight_kg": 400},
            {"cargo_id": "ZY-2", "length_mm": 1000, "width_mm": 1000,
             "height_mm": 800, "gross_weight_kg": 400},
        ],
        "profile_id": "generic",
        "container_codes": ["20GP"],
        "options": {"multistart_starts": 2, "alns_iterations": 2, "alns_seconds": 2},
    }
    resp = app_env.post("/api/v1/loading/simple-packing/full-load/solve", json=payload)
    assert resp.status_code == 200, resp.text[:300]
    data = resp.json()["data"]
    assert data["module"] == "SIMPLE_PACKING_FULL_LOAD"
    assert data["result"]["total"] == 2
    # Both 1000×1000×800 cartons fit one 20GP; "placed >= 0" also accepted zero.
    assert data["result"]["placed"] == 2
    assert sum(len(b.get("unplaced") or []) for b in (data["result"].get("per_bin") or [])) == 0
