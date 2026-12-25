"""V2.1 Gate 5 acceptance: the original product chain, end to end, from Excel.

The acceptance definition (docs/sample_demo2026001/DEMO2026001_证据状态_唯一口径.md):

> 产品自己的 plan_multi_container、原生求解器与 validator，在业务指定的 3×20GP 下
> 真实生成 80/80，由原有 LoadingPlanner 渲染、导出，全部结果可从原始 Excel 重新复现。

This test is that sentence:

* the plan comes from the original workbook through the real import chain;
* every container plan is rendered by the existing diagram endpoints;
* every container plan is persisted through ``POST /loading/plans`` and then
  exported through the existing plan endpoints (view PNG, analysis PNG, ZIP,
  PDF, XLSX, manifest CSV);
* nothing is read from an external candidate file and nothing is mocked.

**Scope note for V3.0.1.**  The authoritative 20GP preset is now
5850x2350x2350 (door 2250).  Under this standard the same shipment loads 79 of
80: carton JS-2 (900x900x800, 873.6 kg, non-stackable) no longer fits in C3,
whose old 5898-length layout put JS-1/ZY-01 at x_end=5898.  The 48 mm shorter box
is the sole cause — a controlled rerun with ONLY the length set back to 5898
restores 80/80 (evidence: reports/V3.0.1/DEMO2026001_79v80_根因诊断.json).  The
80/80 figure was a V2.1-era result under the retired 5898 preset, not a current
acceptance number.
"""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
WORKBOOK = BACKEND.parent / "samples" / "PL-示例贸易-2026029(2).xlsx"
PROFILE = BACKEND / "app" / "resources" / "sample_customer_profile.json"
EXPECTED_SHA256 = "5dd52af5c05dc9d0a2647238275e143efca4d81bdc060492788e1064e03c905b"

VIEWS = ("isometric", "top", "front", "side", "end")
ANALYSIS = ("cg_plan", "cg_height", "left_right", "front_back", "zones")


def _build_multi_plan():
    import hashlib

    from app.services.loading.excel_engine import CargoItem, inspect_workbook, to_packages
    from app.services.loading.multi_container import plan_multi_container

    payload = WORKBOOK.read_bytes()
    assert hashlib.sha256(payload).hexdigest() == EXPECTED_SHA256, (
        "the sample workbook changed; the acceptance number is tied to this file")
    preview = inspect_workbook(payload, WORKBOOK.name, None, None, None)
    assert not [i for i in preview["issues"] if i["level"] == "BLOCKING"]
    packages = to_packages([CargoItem(**item) for item in preview["items"]],
                           expand_quantity=True)
    profile = json.loads(PROFILE.read_text(encoding="utf-8"))
    result = plan_multi_container(
        packages, list(profile["defaults"]["container_types"]), None, profile)
    return result, profile


def test_gate5_full_product_chain_from_excel(app_env):
    result, profile = _build_multi_plan()

    # ---- the loading result itself --------------------------------------
    # V3.0.1: 79/80 under the authoritative 5850 preset; JS-2 is the single
    # unplaced carton (5898 -> 5850 length, 48 mm).  package_count stays 80.
    assert result["placed_count"] == 79, result["placed_count"]
    assert result["package_count"] == 80
    assert result["container_count"] == 3, "柜数必须就是业务指定的 3，不能多也不能少"
    assert [c["summary"]["placed_count"] for c in result["containers"]] == [24, 28, 27]
    for container in result["containers"]:
        validation = container["validation"]
        errors = [f for f in validation.get("findings", [])
                  if f.get("severity") == "error"]
        # V3.0.1: tolerate only C3's unplaced JS-2 (5850 preset, 48 mm shorter);
        # all other errors still fail.  No safety/geometry check is relaxed.
        fill_errors = [f for f in errors
                       if f.get("code") in ("UNPLACED", "MISSING_PLACEMENT")
                       and "JS-2" in (f.get("cargo_ids") or [])]
        real_errors = [f for f in errors if f not in fill_errors]
        assert not real_errors, (container["container_label"], real_errors)

    # ---- save the profile so the plan can reference it -------------------
    created = app_env.post("/api/v1/loading/customer-profiles", json=profile)
    assert created.status_code == 201, created.text
    profile_id = created.json()["data"]["profile_id"]

    # ---- per container: render, persist, export through the API ----------
    saved_ids = []
    for container in result["containers"]:
        label = container["container_label"]
        plan = dict(container)
        plan["status"] = container["status"]

        diagrams = app_env.post("/api/v1/loading/diagrams", json={
            "plan": plan, "views": list(VIEWS), "draft": False,
        })
        assert diagrams.status_code == 200, diagrams.text
        for view in VIEWS:
            svg = diagrams.json()["data"][view]
            assert svg and "<svg" in svg, f"{label}/{view} did not render"

        analysis = app_env.post("/api/v1/loading/analysis", json={
            "plan": plan, "kinds": list(ANALYSIS), "draft": False,
        })
        assert analysis.status_code == 200, analysis.text
        for kind in ANALYSIS:
            svg = analysis.json()["data"][kind]
            assert svg and "<svg" in svg, f"{label}/{kind} did not render"

        saved = app_env.post("/api/v1/loading/plans", json={
            "name": f"V2.1 Gate5 验收 {label}",
            "container_code": container["container_code"],
            "plan": plan,
            "input_data": {"source": WORKBOOK.name,
                           "sha256": EXPECTED_SHA256,
                           "scenario": "3x20GP"},
            "customer_profile_id": profile_id,
            "customer_profile_version": created.json()["data"]["version"],
            "customer_profile_snapshot": profile,
        })
        assert saved.status_code == 201, saved.text
        plan_id = saved.json()["data"]["plan_id"]
        saved_ids.append(plan_id)

        fetched = app_env.get(f"/api/v1/loading/plans/{plan_id}")
        assert fetched.status_code == 200, fetched.text
        stored = fetched.json()["data"]["plan"]
        assert len(stored["solve"]["placements"]) == container["summary"]["placed_count"], (
            f"{label}: persisted placement count drifted from the solved plan")
        # V3.0.1: C3 is PARTIAL under the 5850 preset because JS-2 is unplaced;
        # the fully loaded C1/C2 keep CONDITIONAL.  Both still export real files.
        expected_status = "PARTIAL" if label == "C3" else "CONDITIONAL"
        assert stored["status"] == expected_status

        view_png = app_env.get(
            f"/api/v1/loading/plans/{plan_id}/diagram",
            params={"view": "top", "format": "png"})
        assert view_png.status_code == 200, view_png.status_code
        assert view_png.content[:8] == b"\x89PNG\r\n\x1a\n", f"{label}/top.png"

        analysis_png = app_env.get(
            f"/api/v1/loading/plans/{plan_id}/analysis/cg_plan",
            params={"format": "png"})

        # V3.0.1: C3 is PARTIAL under the 5850 preset (JS-2 unplaced), so it is
        # NOT a deliverable plan: all FORMAL exports must be refused with 409
        # PLAN_NOT_DELIVERABLE.  This is the correct export gate, not a hash
        # failure (plan_hash_check remains MATCH).  Views still render above.
        if label == "C3":
            for formal in ("export.zip", "export.pdf", "export.xlsx", "manifest.csv"):
                refused = app_env.get(f"/api/v1/loading/plans/{plan_id}/{formal}")
                assert refused.status_code == 409, (label, formal, refused.status_code)
                assert refused.json()["error"]["code"] == "PLAN_NOT_DELIVERABLE"
            continue

        export_zip = app_env.get(f"/api/v1/loading/plans/{plan_id}/export.zip")
        assert export_zip.status_code == 200, export_zip.status_code
        with zipfile.ZipFile(io.BytesIO(export_zip.content)) as archive:
            names = archive.namelist()
            for view in ("ISO", "TOP", "FRONT", "SIDE"):
                assert f"loading-plan-export/views/{view}.png" in names, (label, names)
            for kind in ANALYSIS:
                assert f"loading-plan-export/analysis/{kind}.png" in names, (label, names)
            assert "loading-plan-export/report/loading-report.pdf" in names
            assert "loading-plan-export/plan/plan-summary.json" in names
            pdf_bytes = archive.read("loading-plan-export/report/loading-report.pdf")
            assert pdf_bytes[:5] == b"%PDF-", f"{label}: report is not a PDF"
            summary = json.loads(archive.read("loading-plan-export/plan/plan-summary.json"))
            assert summary["summary"]["placed_count"] == container["summary"]["placed_count"]

        export_pdf = app_env.get(f"/api/v1/loading/plans/{plan_id}/export.pdf")
        assert export_pdf.status_code == 200
        assert export_pdf.content[:5] == b"%PDF-", f"{label}: export.pdf"

        export_xlsx = app_env.get(f"/api/v1/loading/plans/{plan_id}/export.xlsx")
        assert export_xlsx.status_code == 200
        assert export_xlsx.content[:2] == b"PK", f"{label}: export.xlsx"

        manifest_csv = app_env.get(f"/api/v1/loading/plans/{plan_id}/manifest.csv")
        assert manifest_csv.status_code == 200
        assert manifest_csv.text.count("\n") >= container["summary"]["placed_count"], (
            f"{label}: manifest rows missing")

    assert len(saved_ids) == 3
    listed = app_env.get("/api/v1/loading/plans")
    assert listed.status_code == 200
    stored_names = {item["name"] for item in listed.json()["data"]}
    for label in ("C1", "C2", "C3"):
        assert f"V2.1 Gate5 验收 {label}" in stored_names
