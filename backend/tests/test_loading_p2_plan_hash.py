"""V3.0 P2: one verified plan from solve to save, reload, diagrams and exports.

These tests do not invent expected coordinates.  Every coordinate compared here
comes from the same build_plan result the API actually saved.  The hash is
checked as a content fingerprint: stable for identical content, sensitive to
coordinate/status changes, independent of record ids and timestamps.
"""

from __future__ import annotations

import copy
import json
import re

from sqlalchemy import create_engine, text

from app.db import session as db_session
from app.db.migrations import apply_lightweight_migrations
from app.models.entities import LoadingPlan
from app.services.loading.container_specs import get_profile
from app.services.loading.manifest import CargoPackage
from app.services.loading.plan_hash import compute_plan_hash, verify_plan_hash
from app.services.loading.plan_service import build_plan


def _pkg(cid: str, length: int, width: int, height: int, mass: float) -> CargoPackage:
    return CargoPackage(
        cargo_id=cid, description=cid, package_type="Box", quantity=1,
        package_count=1, length_mm=length, width_mm=width, height_mm=height,
        gross_weight_kg=mass, net_weight_kg=None, can_rotate_90=True,
        stackable=True, stackable_known=True,
        max_top_load_kg=800, max_stack_layers=3,
    )


def _samples(n: int = 4):
    return [_pkg(f"P{i}", 1200, 800, 700, 180) for i in range(n)]


def _jsonable(plan: dict) -> dict:
    return json.loads(json.dumps(plan, ensure_ascii=False))


def test_plan_hash_is_stable_and_content_sensitive():
    first = build_plan([], _samples(), get_profile("20GP"))
    second = build_plan([], _samples(), get_profile("20GP"))

    assert re.fullmatch(r"[0-9a-f]{64}", first["plan_hash"])
    assert first["plan_hash"] == second["plan_hash"]

    # Record metadata and export-time stamps are not plan content.
    with_meta = copy.deepcopy(first)
    with_meta.update({
        "plan_id": "b6f4b3c0-0000-4000-8000-000000000000",
        "name": "另一个保存名",
        "revision": 9,
        "created_at": "2099-01-01T00:00:00+00:00",
        "generated_at": "2099-01-02T00:00:00+00:00",
    })
    assert compute_plan_hash(with_meta) == first["plan_hash"]

    # A coordinate change is a different final plan and must break the seal.
    moved = copy.deepcopy(first)
    moved["solve"]["placements"][0]["x"] += 1
    assert compute_plan_hash(moved) != first["plan_hash"]

    changed_status = copy.deepcopy(first)
    changed_status["status"] = "CONDITIONAL"
    assert compute_plan_hash(changed_status) != first["plan_hash"]

    assert verify_plan_hash(first)["status"] == "MATCH"
    assert verify_plan_hash(moved)["status"] == "MISMATCH"
    without_hash = dict(first)
    without_hash.pop("plan_hash")
    assert verify_plan_hash(without_hash)["status"] == "MISSING"


def test_candidate_plan_hash_is_reproducible():
    opts = {"candidate_optimization": True}
    first = build_plan([], _samples(5), get_profile("20GP"), strategy_options=opts)
    second = build_plan([], _samples(5), get_profile("20GP"), strategy_options=opts)
    assert "candidate_selection" in first
    assert first["candidate_selection"]["chosen_strategy"] == second["candidate_selection"]["chosen_strategy"]
    assert first["plan_hash"] == second["plan_hash"]


def test_lightweight_migration_adds_plan_hash_without_rewriting_rows(tmp_path):
    database = tmp_path / "legacy.db"
    engine = create_engine(f"sqlite:///{database.as_posix()}")
    with engine.begin() as connection:
        connection.execute(text(
            "CREATE TABLE loading_plans (id VARCHAR(36) PRIMARY KEY, plan_json TEXT)"))
        connection.execute(text(
            "INSERT INTO loading_plans (id, plan_json) VALUES ('legacy-1', '{}')"))

    applied = apply_lightweight_migrations(engine)
    assert "ALTER TABLE loading_plans ADD COLUMN plan_hash VARCHAR(64)" in applied

    with engine.begin() as connection:
        columns = {row[1] for row in connection.execute(text("PRAGMA table_info(loading_plans)"))}
        row = connection.execute(text("SELECT id, plan_json FROM loading_plans")).fetchone()
    assert "plan_hash" in columns
    assert row == ("legacy-1", "{}")


def test_save_reload_and_exports_share_the_same_hashed_plan(app_env, monkeypatch):
    plan = _jsonable(build_plan([], _samples(4), get_profile("20GP")))
    expected_hash = plan["plan_hash"]

    saved = app_env.post("/api/v1/loading/plans", json={
        "name": "P2 一致性验证", "container_code": "20GP", "plan": plan,
    })
    assert saved.status_code == 201, saved.text
    saved_data = saved.json()["data"]
    assert saved_data["plan_hash"] == expected_hash
    plan_id = saved_data["plan_id"]

    fetched = app_env.get(f"/api/v1/loading/plans/{plan_id}")
    assert fetched.status_code == 200, fetched.text
    fetched_data = fetched.json()["data"]
    assert fetched_data["plan_hash_check"]["status"] == "MATCH"
    assert (fetched_data["plan"]["solve"]["placements"]
            == plan["solve"]["placements"])
    assert (fetched_data["plan"]["cargo_coordinates"]
            == plan["cargo_coordinates"])

    # Formal exports must read the saved plan_json. If anything re-solved here,
    # this patch would turn the request into an error.
    import app.api.loading as loading_api

    def _forbidden_resolve(*_args, **_kwargs):
        raise AssertionError("formal export must not re-solve")

    monkeypatch.setattr(loading_api, "build_plan", _forbidden_resolve)

    xlsx = app_env.get(f"/api/v1/loading/plans/{plan_id}/export.xlsx")
    assert xlsx.status_code == 200, xlsx.text
    assert xlsx.headers.get("X-Plan-Hash") == expected_hash

    diagram = app_env.get(f"/api/v1/loading/plans/{plan_id}/diagram?view=top")
    assert diagram.status_code == 200, diagram.text
    assert diagram.headers.get("X-Plan-Hash") == expected_hash

    archive = app_env.get(f"/api/v1/loading/plans/{plan_id}/export.zip")
    assert archive.status_code == 200, archive.text
    assert archive.headers.get("X-Plan-Hash") == expected_hash


def test_stale_client_hash_is_recomputed_at_save(app_env):
    plan = _jsonable(build_plan([], _samples(3), get_profile("20GP")))
    plan["plan_hash"] = "0" * 64
    plan["status"] = "CONDITIONAL"
    expected_hash = compute_plan_hash(plan)

    response = app_env.post("/api/v1/loading/plans", json={
        "name": "P2 服务端重算哈希", "container_code": "20GP", "plan": plan,
    })
    assert response.status_code == 201, response.text
    saved_data = response.json()["data"]
    assert saved_data["plan_hash"] == expected_hash
    assert saved_data["plan_hash"] != "0" * 64

    fetched = app_env.get(f"/api/v1/loading/plans/{saved_data['plan_id']}")
    assert fetched.json()["data"]["plan_hash_check"]["status"] == "MATCH"


def test_tampered_saved_plan_reports_mismatch_and_blocks_exports(app_env):
    plan = _jsonable(build_plan([], _samples(4), get_profile("20GP")))
    saved = app_env.post("/api/v1/loading/plans", json={
        "name": "P2 篡改检测", "container_code": "20GP", "plan": plan,
    })
    assert saved.status_code == 201, saved.text
    plan_id = saved.json()["data"]["plan_id"]

    with db_session.SessionLocal() as db:
        record = db.get(LoadingPlan, plan_id)
        stored = json.loads(record.plan_json)
        stored["solve"]["placements"][0]["x"] += 1
        record.plan_json = json.dumps(stored, ensure_ascii=False)
        db.commit()

    fetched = app_env.get(f"/api/v1/loading/plans/{plan_id}")
    assert fetched.status_code == 200
    assert fetched.json()["data"]["plan_hash_check"]["status"] == "MISMATCH"

    blocked_xlsx = app_env.get(f"/api/v1/loading/plans/{plan_id}/export.xlsx")
    assert blocked_xlsx.status_code == 409
    assert blocked_xlsx.json()["error"]["code"] == "PLAN_HASH_MISMATCH"

    blocked_diagram = app_env.get(f"/api/v1/loading/plans/{plan_id}/diagram?view=top")
    assert blocked_diagram.status_code == 409
    assert blocked_diagram.json()["error"]["code"] == "PLAN_HASH_MISMATCH"
