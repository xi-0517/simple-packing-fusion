"""HTTP-level acceptance for the independent simple packing entry.

Covers the separate route prefix, the export file, and -- most importantly --
that using this module leaves the professional loading domain untouched.
"""

from __future__ import annotations

import hashlib
import io
from pathlib import Path

from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parents[2]
REAL_SAMPLE = ROOT / "samples" / "PL-示例贸易-2026036.xlsx"

MODULE_DIR = ROOT / "backend" / "app" / "services" / "simple_packing"


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _upload(client, path: Path):
    with path.open("rb") as handle:
        return client.post(
            "/api/v1/loading/simple-packing/parse",
            files={"file": (path.name, handle,
                            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        )


def test_containers_endpoint_is_its_own_module(app_env):
    response = app_env.get("/api/v1/loading/simple-packing/containers")
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["module"] == "SIMPLE_PACKING"
    assert data["upper_load_tolerance_kg"] == 25.0
    codes = {item["code"] for item in data["containers"]}
    assert {"40GP", "20GP", "40HC"} <= codes


def test_parse_then_solve_then_export(app_env):
    upload = _upload(app_env, REAL_SAMPLE)
    assert upload.status_code == 200, upload.text
    parsed = upload.json()["data"]
    assert parsed["module"] == "SIMPLE_PACKING"
    assert len(parsed["packages"]) == parsed["summary"]["total_packages"] > 10
    assert parsed["summary"]["unknown_weight_packages"] == 0

    payload = {
        "packages": parsed["packages"],
        "container_code": "40GP",
        "container_count": 2,
        "include_views": True,
        # The product path: the solve cites the parse it came from (V3.7 R2).
        "parse_session_id": parsed["parse_session_id"],
    }
    solved = app_env.post("/api/v1/loading/simple-packing/solve", json=payload)
    assert solved.status_code == 200, solved.text
    result = solved.json()["data"]
    assert result["module"] == "SIMPLE_PACKING"
    assert result["summary"]["placed_packages"] == result["summary"]["total_packages"]
    assert result["status"]["fill"] == "FILL_COMPLETE"
    assert result["verification"]["geometry_violations"] == []
    assert result["views"]["top"].startswith("<svg")
    assert result["views"]["side"].startswith("<svg")
    assert result["views"]["end"].startswith("<svg")

    exported = app_env.post("/api/v1/loading/simple-packing/export", json=payload)
    assert exported.status_code == 200, exported.text
    assert exported.headers["x-module"] == "SIMPLE_PACKING"
    assert exported.content[:2] == b"PK"
    workbook = load_workbook(io.BytesIO(exported.content))
    assert {"装箱汇总", "垛关系", "逐件位置", "未装清单"} <= set(workbook.sheetnames)
    positions = workbook["逐件位置"]
    assert positions.max_row == len(result["placements"]) + 1


def test_source_workbook_is_never_modified(app_env):
    before = _sha256(REAL_SAMPLE)
    upload = _upload(app_env, REAL_SAMPLE)
    parsed = upload.json()["data"]
    payload = {
        "packages": parsed["packages"],
        "container_code": "20GP",
        "container_count": 3,
        "parse_session_id": parsed["parse_session_id"],
    }
    app_env.post("/api/v1/loading/simple-packing/solve", json=payload)
    app_env.post("/api/v1/loading/simple-packing/export", json=payload)
    assert _sha256(REAL_SAMPLE) == before


def test_no_loading_plan_row_is_created(app_env):
    """A simple packing run must not write into the professional plan table."""
    from app.db.session import SessionLocal
    from app.models.entities import LoadingPlan

    with SessionLocal() as session:
        before = session.query(LoadingPlan).count()
    upload = _upload(app_env, REAL_SAMPLE)
    parsed = upload.json()["data"]
    app_env.post("/api/v1/loading/simple-packing/solve", json={
        "packages": parsed["packages"],
        "container_code": "40GP",
        "container_count": 1,
        "parse_session_id": parsed["parse_session_id"],
    })
    with SessionLocal() as session:
        after = session.query(LoadingPlan).count()
    assert after == before


def test_module_sources_are_isolated_from_the_professional_rule_chain():
    """Static proof: the module never *imports* the professional rule chain.

    Prose in a docstring may name the module it refuses to touch; what matters
    is the import graph, so this checks the AST rather than the text.
    """
    import ast

    forbidden = ("plan_service", "customer_rules", "sample", "weight_template_map",
                 "condition_library", "n_layer", "two_layer", "one_side",
                 "option_generator", "preference_optimizer")
    for path in sorted(MODULE_DIR.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""] + [alias.name for alias in node.names]
            for name in names:
                for token in forbidden:
                    assert token not in name, f"{path.name} 不应导入 {name}"


def test_unknown_container_and_empty_payload_are_refused(app_env):
    # Empty and hand-built payloads: no parse exists to anchor to, so this test
    # declares the legacy path.  Otherwise the anchor check (which runs first)
    # would answer PARSE_SESSION_REQUIRED and hide the errors under test.
    empty = app_env.post("/api/v1/loading/simple-packing/solve", json={
        "packages": [], "container_code": "40GP", "anchor_policy": "legacy"})
    assert empty.status_code == 422
    assert empty.json()["error"]["code"] == "NO_PACKAGES"

    unknown = app_env.post("/api/v1/loading/simple-packing/solve", json={
        "packages": [{"package_id": "A", "length_mm": 1000, "width_mm": 1000,
                      "height_mm": 1000, "weight_kg": 100}],
        "container_code": "99XX", "anchor_policy": "legacy"})
    assert unknown.status_code == 422
    assert unknown.json()["error"]["code"] == "SIMPLE_PACKING_REJECTED"


def test_pdf_export_follows_the_existing_report_layout(app_env):
    """PDF export uses the same A3 report family as the professional module."""
    import fitz

    before = _sha256(REAL_SAMPLE)
    parsed = _upload(app_env, REAL_SAMPLE).json()["data"]
    payload = {
        "packages": parsed["packages"],
        "container_code": "40GP",
        "container_count": 2,
        "include_views": True,
    }
    response = app_env.post("/api/v1/loading/simple-packing/export-pdf", json=payload)
    assert response.status_code == 200, response.text[:400]
    assert response.content[:4] == b"%PDF"
    assert "application/pdf" in response.headers["content-type"]
    assert response.headers["x-module"] == "SIMPLE_PACKING"

    document = fitz.open(stream=response.content, filetype="pdf")
    assert document.page_count >= 5
    first = document[0].rect
    assert abs(first.width - 1190.55) < 1 and abs(first.height - 841.89) < 1  # A3 landscape
    text = "\n".join(page.get_text() for page in document)
    for section in ("装箱方案总览", "空间视图", "垛结构与一件承托多件",
                    "逐件位置清单", "叠放重量拒绝记录"):
        assert section in text, section
    assert "BALANCE_THRESHOLD_UNSET" in text
    assert "25 kg" in text or "25.0 kg" in text
    # The three drawings must be embedded, not described in words.
    assert sum(len(page.get_images()) for page in document) >= 3
    # The PDF is rendered from the result; it must not rewrite the source file.
    assert _sha256(REAL_SAMPLE) == before


def test_layer_mode_solves_exports_and_rejects_bad_mode(app_env):
    """分层满铺模式可通过 HTTP 求解、导出 Excel/PDF，非法模式仍被拒绝。"""
    parsed = _upload(app_env, REAL_SAMPLE).json()["data"]
    payload = {
        "packages": parsed["packages"],
        "container_code": "40GP",
        "container_count": 1,
        "layout_mode": "layer",
        "include_views": True,
        "parse_session_id": parsed["parse_session_id"],
    }
    solved = app_env.post("/api/v1/loading/simple-packing/solve", json=payload)
    assert solved.status_code == 200, solved.text
    result = solved.json()["data"]
    assert result["layout_mode"] == "layer"
    assert result["status"]["flags"]["LAYER_LAYOUT"] is True
    assert result["verification"]["geometry_violations"] == []
    assert result["verification"]["weight_rule_violations"] == []
    assert result["summary"]["max_layer_count"] >= 1
    assert result["views"]["top"].startswith("<svg")

    pdf = app_env.post("/api/v1/loading/simple-packing/export-pdf", json=payload)
    assert pdf.status_code == 200, pdf.text[:400]
    assert pdf.content[:4] == b"%PDF"

    bad = dict(payload, layout_mode="diagonal")
    refused = app_env.post("/api/v1/loading/simple-packing/solve", json=bad)
    assert refused.status_code == 422
    assert refused.json()["error"]["code"] == "INVALID_LAYOUT_MODE"


def test_shared_mode_solves_exports_and_is_strict(app_env):
    """共同承压模式可通过 HTTP 求解与导出；非法模式仍被拒绝。"""
    parsed = _upload(app_env, REAL_SAMPLE).json()["data"]
    payload = {
        "packages": parsed["packages"],
        "container_code": "40GP",
        "container_count": 1,
        "layout_mode": "shared",
        "include_views": True,
        "parse_session_id": parsed["parse_session_id"],
    }
    solved = app_env.post("/api/v1/loading/simple-packing/solve", json=payload)
    assert solved.status_code == 200, solved.text
    result = solved.json()["data"]
    assert result["layout_mode"] == "shared"
    assert result["status"]["flags"]["SHARED_LAYOUT"] is True
    assert result["verification"]["geometry_violations"] == []
    assert result["verification"]["weight_rule_violations"] == []
    assert result["views"]["top"].startswith("<svg")
    assert isinstance(result["shared_loads"], list)

    exported = app_env.post("/api/v1/loading/simple-packing/export", json=payload)
    assert exported.status_code == 200, exported.text[:400]
    assert exported.content[:2] == b"PK"

    pdf = app_env.post("/api/v1/loading/simple-packing/export-pdf", json=payload)
    assert pdf.status_code == 200, pdf.text[:400]
    assert pdf.content[:4] == b"%PDF"

    bad = dict(payload, layout_mode="shared_load")
    refused = app_env.post("/api/v1/loading/simple-packing/solve", json=bad)
    assert refused.status_code == 422
    assert refused.json()["error"]["code"] == "INVALID_LAYOUT_MODE"


def test_v351_report_ignores_caller_supplied_db(app_env):
    """报告会话只能来自应用依赖，不能被请求体里的 _db 劫持。

    Gate 1: the plan now carries its cargo master so ``/validate`` can re-run
    the independent Validator server-side (it no longer accepts a caller's
    verdict).  The scenario is unchanged — only the snapshot is complete.
    """
    base = "/api/v1/loading/simple-packing/v351"
    package = {
        "cargo_id": "P-1", "cargo_name": "单据会话测试箱",
        "length_mm": 1000, "width_mm": 800, "height_mm": 600,
        "gross_weight_kg": 150, "can_rotate_90": True,
        "stackable": True, "stackable_known": True, "package_count": 1,
    }
    snapshot = {
        "cargo_count": 1,
        "per_bin": [{
            "slot": 0, "code": "20GP", "placed": 1, "unplaced": [],
            "coords": [{
                "cargo_id": "P-1", "x": 0, "y": 0, "z": 0,
                "length_mm": 1000, "width_mm": 800, "height_mm": 600,
                "rotated": False, "tier": 0, "support_below": [], "mass_kg": 150,
            }],
        }],
        "rule_snapshot": {"profile_id": "generic", "version": "unit-test", "profile": None},
    }
    created = app_env.post(f"{base}/plans", json={
        "case_key": "pdf-db-hardening",
        "snapshot": snapshot,
        "packages": [package],
        "algorithm": "UNIT_TEST",
        "solver_version": "V3.5.1",
        "rule_version": "unit-test",
        "container_version": "container_specs.py:_PROFILES",
        # This test predates the parse-session anchor gate and constructs its
        # plan directly (it is about report DB isolation, not input provenance).
        # Declaring the documented legacy path keeps the anchor gate strict
        # while letting the setup reach the endpoint under test.
        "anchor_policy": "legacy",
    })
    assert created.status_code == 200, created.text
    auto = created.json()["data"]

    validated = app_env.post(f"{base}/plans/{auto['id']}/validate", json={
        "validation": {
            "hard_error_codes": [],
            "customer_error_codes": [],
            "support_evidence_verified": False,
            "top_load_evidence_verified": False,
        },
        "operator": "qa",
    })
    assert validated.status_code == 200, validated.text
    validated_plan = validated.json()["data"]
    assert validated_plan["state"] == "VALIDATED_PLAN"

    confirmed = app_env.post(f"{base}/plans/{validated_plan['id']}/confirm", json={
        "operator": "qa", "note": "unit test confirmation",
    })
    assert confirmed.status_code == 200, confirmed.text
    plan = confirmed.json()["data"]

    frozen = {
        "plan_id": plan["id"],
        "plan_hash": plan["plan_hash"],
        "plan_snapshot": plan["snapshot"],
        "_db": {"attacker": "must be ignored"},
    }
    exported = app_env.post(f"{base}/report/client", json={
        "frozen": frozen, "file_name": "db-hardening",
    })
    assert exported.status_code == 200, exported.text[:400]
    assert exported.content[:4] == b"%PDF"
    assert exported.headers["x-plan-hash"] == plan["plan_hash"]
