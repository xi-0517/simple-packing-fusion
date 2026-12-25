"""V4 Phase E1 — report vs authoritative Plan consistency tests."""
from __future__ import annotations

from app.services.simple_packing.report_consistency import (
    check_report_consistency, CLEAN, MISMATCH,
)


def _authoritative(**over):
    snap = {
        "cargo_packages": [{"cargo_id": "A"}, {"cargo_id": "B"}, {"cargo_id": "C"}],
        "per_bin": [{
            "coords": [{"cargo_id": "A", "x": 0, "y": 0, "z": 0},
                       {"cargo_id": "B", "x": 500, "y": 0, "z": 0}],
            "unplaced": [{"cargo_id": "C"}],
        }],
    }
    base = {"state": "CONFIRMED_PLAN", "plan_hash": "hash123", "snapshot": snap}
    base.update(over)
    return base


def _frozen(**over):
    base = {"plan_hash": "hash123"}
    base.update(over)
    return base


def test_clean_when_hash_matches_and_no_snapshot_supplied():
    r = check_report_consistency(_frozen(), _authoritative())
    assert r["status"] == CLEAN
    assert r["placed_count"] == 2 and r["unplaced_count"] == 1


def test_clean_when_snapshot_supplied_matches():
    auth = _authoritative()
    r = check_report_consistency(
        _frozen(plan_snapshot=auth["snapshot"]), auth)
    assert r["status"] == CLEAN


def test_hash_mismatch_is_detected():
    r = check_report_consistency(_frozen(plan_hash="WRONG"), _authoritative())
    assert r["status"] == MISMATCH
    assert any(i["code"] == "FROZEN_PLAN_HASH_MISMATCH" for i in r["issues"])


def test_snapshot_mismatch_is_detected():
    auth = _authoritative()
    tampered = {"cargo_packages": [], "per_bin": []}
    r = check_report_consistency(_frozen(plan_snapshot=tampered), auth)
    assert r["status"] == MISMATCH
    assert any(i["code"] == "FROZEN_PLAN_SNAPSHOT_MISMATCH" for i in r["issues"])


def test_unconfirmed_plan_is_rejected():
    r = check_report_consistency(_frozen(), _authoritative(state="AUTO_PLAN"))
    assert r["status"] == MISMATCH
    assert any(i["code"] == "REPORT_REQUIRES_CONFIRMED_PLAN" for i in r["issues"])


def test_cargo_lost_is_detected():
    auth = _authoritative()
    auth["snapshot"]["per_bin"][0]["unplaced"] = []
    r = check_report_consistency(_frozen(), auth)
    assert any(i["code"] == "REPORT_CARGO_LOST" for i in r["issues"])


def test_duplicate_placement_is_detected():
    auth = _authoritative()
    auth["snapshot"]["per_bin"][0]["coords"].append(
        {"cargo_id": "A", "x": 999, "y": 0, "z": 0})
    r = check_report_consistency(_frozen(), auth)
    assert any(i["code"] == "REPORT_DUPLICATE_PLACEMENT" for i in r["issues"])


def test_foreign_cargo_is_detected():
    auth = _authoritative()
    auth["snapshot"]["per_bin"][0]["coords"].append(
        {"cargo_id": "X", "x": 999, "y": 0, "z": 0})
    r = check_report_consistency(_frozen(), auth)
    assert any(i["code"] == "REPORT_FOREIGN_CARGO" for i in r["issues"])


def test_multiple_issues_reported_together():
    r = check_report_consistency(
        _frozen(plan_hash="WRONG", plan_snapshot={}),
        _authoritative(state="AUTO_PLAN"))
    assert r["status"] == MISMATCH
    codes = {i["code"] for i in r["issues"]}
    assert "REPORT_REQUIRES_CONFIRMED_PLAN" in codes
    assert "FROZEN_PLAN_HASH_MISMATCH" in codes
