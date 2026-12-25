"""V4 Phase D7 — lab-draft HTTP API (isolated DB via app_env)."""
from __future__ import annotations


def _save(client, *, plan_id="P1", plan_hash="abc123", plan_revision=2,
          snapshot=None, label="草稿A"):
    return client.post("/api/v1/loading/simple-packing/v351/lab-drafts", json={
        "plan_id": plan_id, "plan_hash": plan_hash,
        "plan_revision": plan_revision,
        "snapshot": snapshot if snapshot is not None else {"placements": [{"id": "A"}]},
        "label": label,
    })


def test_save_and_list_lab_draft(app_env):
    r = _save(app_env)
    assert r.status_code == 200, r.text
    d = r.json()["data"]
    assert d["plan_id"] == "P1"
    assert d["id"]
    # plan P1 doesn't exist → identity UNKNOWN, never CLEAN (honest)
    assert d["identity_at_save"]["status"] in ("UNKNOWN", "CONFLICT")

    listing = app_env.get("/api/v1/loading/simple-packing/v351/lab-drafts?plan_id=P1")
    assert listing.status_code == 200
    assert any(x["id"] == d["id"] for x in listing.json()["data"]["drafts"])


def test_restore_returns_no_snapshot_when_plan_missing(app_env):
    d = _save(app_env).json()["data"]
    r = app_env.get(f"/api/v1/loading/simple-packing/v351/lab-drafts/{d['id']}")
    assert r.status_code == 200
    data = r.json()["data"]
    assert data["restore_allowed"] is False
    assert data["snapshot"] is None
    assert data["identity"]["reason"] == "PLAN_MISSING"


def test_delete_lab_draft(app_env):
    d = _save(app_env).json()["data"]
    r = app_env.delete(f"/api/v1/loading/simple-packing/v351/lab-drafts/{d['id']}")
    assert r.status_code == 200
    assert r.json()["data"]["deleted"] == d["id"]
    listing = app_env.get("/api/v1/loading/simple-packing/v351/lab-drafts?plan_id=P1")
    assert all(x["id"] != d["id"] for x in listing.json()["data"]["drafts"])


def test_restore_missing_draft_returns_404(app_env):
    r = app_env.get("/api/v1/loading/simple-packing/v351/lab-drafts/nonexistent")
    assert r.status_code == 404


def test_multiple_drafts_isolated_by_plan_id(app_env):
    _save(app_env, plan_id="P1", label="草稿1")
    _save(app_env, plan_id="P2", label="草稿2")
    l1 = app_env.get("/api/v1/loading/simple-packing/v351/lab-drafts?plan_id=P1").json()["data"]["drafts"]
    l2 = app_env.get("/api/v1/loading/simple-packing/v351/lab-drafts?plan_id=P2").json()["data"]["drafts"]
    assert len(l1) == 1 and len(l2) == 1
    assert l1[0]["plan_id"] == "P1" and l2[0]["plan_id"] == "P2"
