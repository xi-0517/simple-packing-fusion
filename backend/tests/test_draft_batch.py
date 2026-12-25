"""W2 atomic draft-batch tests: preview/commit equivalence, idempotency, rollback.

All fixtures are synthetic; every test uses the isolated ``app_env`` SQLite DB.
"""
from __future__ import annotations

from app.models.v351_plan import V351PlanVersion
from app.db.session import get_db

BASE = "/api/v1/loading/simple-packing/v351"


def _cargo(cargo_id: str, *, l=1000, w=800, h=600, mass=120.0):
    return {
        "cargo_id": cargo_id, "cargo_name": f"测试货物 {cargo_id}",
        "length_mm": l, "width_mm": w, "height_mm": h,
        "gross_weight_kg": mass, "can_rotate_90": True,
        "stackable": True, "stackable_known": True, "package_count": 1,
    }


def _snapshot(packages):
    return {
        "cargo_count": len(packages),
        "per_bin": [{
            "slot": 0, "code": "20GP", "coords": [],
            "unplaced": [p["cargo_id"] for p in packages], "placed": 0,
        }],
        "rule_snapshot": {"profile_id": "generic", "version": "unit-test", "profile": None},
    }


def _create(client, case_key: str, packages):
    resp = client.post(f"{BASE}/plans", json={
        "case_key": case_key, "snapshot": _snapshot(packages), "packages": packages,
        "algorithm": "UNIT_TEST", "solver_version": "V3.6", "rule_version": "unit-test",
        "container_version": "container_specs.py:_PROFILES",
        "anchor_policy": "legacy",
    })
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]


def _version_count(case_key: str) -> int:
    db = next(get_db())
    try:
        return db.query(V351PlanVersion).filter(V351PlanVersion.case_key == case_key).count()
    finally:
        db.close()


def _batch(operation_id, expected_hash, operations, **extra):
    body = {
        "operation_id": operation_id,
        "expected_plan_hash": expected_hash,
        "operations": operations,
    }
    body.update(extra)
    return body


def _op(op_id, kind, cargo_id, x=0, y=0, z=0, rotated=False, slot=0):
    return {"op_id": op_id, "type": kind, "cargo_id": cargo_id,
            "slot": slot, "x": x, "y": y, "z": z, "rotated": rotated}


def test_preview_dry_run_matches_commit_and_writes_nothing(app_env):
    packages = [_cargo("A"), _cargo("B")]
    auto = _create(app_env, "batch-preview-ok", packages)
    ops = [_op("o1", "PLACE", "A", 0, 0, 0), _op("o2", "PLACE", "B", 1200, 0, 0)]
    body = _batch("batch-preview-op-0001", auto["plan_hash"], ops)
    before = _version_count("batch-preview-ok")

    prev = app_env.post(f"{BASE}/plans/{auto['id']}/draft-batch/preview", json=body)
    assert prev.status_code == 200, prev.text
    pd = prev.json()["data"]
    assert pd["dry_run"] is True
    assert len(pd["step_results"]) == 2
    assert _version_count("batch-preview-ok") == before

    com = app_env.post(f"{BASE}/plans/{auto['id']}/draft-batch/commit", json=body)
    assert com.status_code == 200, com.text
    cd = com.json()["data"]
    assert cd["dry_run"] is False and cd["replayed"] is False
    assert cd["plan_hash"] == pd["candidate_plan_hash"]
    # Authoritative row flag stays False; top-load evidence is never fabricated.
    assert cd["delivery_eligible"] is False
    assert cd["verdict"]["top_load_evidence_verified"] is False
    assert _version_count("batch-preview-ok") == before + 1


def test_sequential_operations_and_cumulative_support(app_env):
    packages = [_cargo("A"), _cargo("B"), _cargo("C")]
    auto = _create(app_env, "batch-seq-ok", packages)
    ops = [
        _op("o1", "PLACE", "A", 0, 0, 0),
        _op("o2", "PLACE", "B", 0, 0, 600),      # stacked on A
        _op("o3", "PLACE", "C", 1200, 0, 0),
        _op("o4", "SETTLE", "C", 1200, 0, 900),  # explicit gravity landing -> 0
    ]
    resp = app_env.post(f"{BASE}/plans/{auto['id']}/draft-batch/commit",
                        json=_batch("batch-seq-op-0001", auto["plan_hash"], ops))
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    coords = {c["cargo_id"]: c for c in data["snapshot"]["per_bin"][0]["coords"]}
    assert coords["B"]["z"] == 600
    assert coords["C"]["z"] == 0
    assert data["unsupported"] == []


def test_idempotent_replay_and_body_conflict(app_env):
    packages = [_cargo("A")]
    auto = _create(app_env, "batch-idempotent", packages)
    body = _batch("batch-idem-op-0001", auto["plan_hash"], [_op("o1", "PLACE", "A", 0, 0, 0)])
    before = _version_count("batch-idempotent")

    first = app_env.post(f"{BASE}/plans/{auto['id']}/draft-batch/commit", json=body)
    assert first.status_code == 200, first.text
    first_data = first.json()["data"]

    replay = app_env.post(f"{BASE}/plans/{auto['id']}/draft-batch/commit", json=body)
    assert replay.status_code == 200
    assert replay.json()["data"]["replayed"] is True
    assert replay.json()["data"]["id"] == first_data["id"]
    assert _version_count("batch-idempotent") == before + 1

    conflict = app_env.post(f"{BASE}/plans/{auto['id']}/draft-batch/commit",
                            json=_batch("batch-idem-op-0001", auto["plan_hash"],
                                        [_op("o1", "PLACE", "A", 500, 0, 0)]))
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "OPERATION_ID_CONFLICT"


def test_stale_hash_is_rejected(app_env):
    packages = [_cargo("A"), _cargo("B")]
    auto = _create(app_env, "batch-stale", packages)
    first = app_env.post(f"{BASE}/plans/{auto['id']}/draft-batch/commit",
                         json=_batch("batch-stale-op-0001", auto["plan_hash"],
                                     [_op("o1", "PLACE", "A", 0, 0, 0)]))
    assert first.status_code == 200, first.text
    head = first.json()["data"]
    stale = app_env.post(f"{BASE}/plans/{head['id']}/draft-batch/commit",
                         json=_batch("batch-stale-op-0002", auto["plan_hash"],
                                     [_op("o2", "PLACE", "B", 1200, 0, 0)]))
    assert stale.status_code == 409
    assert stale.json()["error"]["code"] == "PLAN_HASH_STALE"
    assert stale.json()["error"]["current_plan_hash"] == head["plan_hash"]


def test_mid_batch_failure_rolls_back_entire_transaction(app_env):
    packages = [_cargo("A"), _cargo("B")]
    auto = _create(app_env, "batch-rollback", packages)
    ops = [
        _op("o1", "PLACE", "A", 0, 0, 0),
        _op("o2", "PLACE", "B", 100, 0, 0),   # overlaps A -> must reject whole batch
    ]
    before = _version_count("batch-rollback")
    resp = app_env.post(f"{BASE}/plans/{auto['id']}/draft-batch/commit",
                        json=_batch("batch-rollback-op-0001", auto["plan_hash"], ops))
    assert resp.status_code == 422, resp.text
    assert resp.json()["error"]["code"] == "DRAFT_BATCH_REJECTED"
    assert resp.json()["error"]["step"] == 1
    assert _version_count("batch-rollback") == before


def test_moving_base_from_under_stack_is_rejected(app_env):
    packages = [_cargo("A"), _cargo("B")]
    auto = _create(app_env, "batch-support", packages)
    placed = app_env.post(f"{BASE}/plans/{auto['id']}/draft-batch/commit",
                          json=_batch("batch-support-op-0001", auto["plan_hash"], [
                              _op("o1", "PLACE", "A", 0, 0, 0),
                              _op("o2", "PLACE", "B", 0, 0, 600),
                          ]))
    assert placed.status_code == 200, placed.text
    head = placed.json()["data"]
    before = _version_count("batch-support")

    bad = app_env.post(f"{BASE}/plans/{head['id']}/draft-batch/commit",
                       json=_batch("batch-support-op-0002", head["plan_hash"], [
                           _op("o3", "MOVE", "A", 2000, 0, 0),
                       ]))
    assert bad.status_code == 422, bad.text
    assert _version_count("batch-support") == before


def test_conditional_customer_errors_require_explicit_opt_in(app_env):
    packages = [_cargo("A")]
    auto = _create(app_env, "batch-unsupported", packages)
    ops = [_op("o1", "PLACE", "A", 0, 0, 900)]  # floating without support
    resp = app_env.post(f"{BASE}/plans/{auto['id']}/draft-batch/commit",
                        json=_batch("batch-unsupported-op-0001", auto["plan_hash"], ops))
    assert resp.status_code == 422, resp.text
