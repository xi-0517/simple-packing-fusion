"""V4 Phase D7 — lab-draft conflict detection tests (pure, no DB)."""
from __future__ import annotations

from app.services.simple_packing.lab_draft import (
    compare_plan_identity, CONFLICT, CLEAN, UNKNOWN,
)


def _draft(**kw):
    base = {"plan_id": "P1", "plan_hash": "abc123", "plan_revision": 2}
    base.update(kw)
    return base


def _plan(**kw):
    base = {"id": "P1", "plan_hash": "abc123", "revision": 2}
    base.update(kw)
    return base


def test_clean_match():
    v = compare_plan_identity(_draft(), _plan())
    assert v["status"] == CLEAN


def test_plan_missing_is_conflict():
    v = compare_plan_identity(_draft(), None)
    assert v["status"] == CONFLICT
    assert v["reason"] == "PLAN_MISSING"


def test_plan_id_mismatch_is_conflict():
    v = compare_plan_identity(_draft(), _plan(id="P2"))
    assert v["status"] == CONFLICT
    assert v["reason"] == "PLAN_ID_MISMATCH"


def test_hash_changed_is_conflict():
    v = compare_plan_identity(_draft(), _plan(plan_hash="xyz999"))
    assert v["status"] == CONFLICT
    assert v["reason"] == "PLAN_HASH_CHANGED"
    assert v["draft_hash"] == "abc123"


def test_revision_changed_is_conflict():
    v = compare_plan_identity(_draft(), _plan(revision=3))
    assert v["status"] == CONFLICT
    assert v["reason"] == "PLAN_REVISION_CHANGED"


def test_missing_hash_is_unknown_not_clean():
    v = compare_plan_identity(_draft(plan_hash=None), _plan())
    assert v["status"] == UNKNOWN
    assert v["reason"] == "HASH_UNAVAILABLE"


def test_legacy_plan_hash_field_alias():
    # live plan may expose plan_id instead of id
    v = compare_plan_identity(_draft(), _plan(id=None, plan_id="P1"))
    assert v["status"] == CLEAN
