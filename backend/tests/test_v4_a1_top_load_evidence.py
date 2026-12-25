"""V4 Phase A1 — top-load evidence cannot be forged.

The lifecycle used to accept a caller-supplied ``top_load_evidence_verified``.
These tests lock the rule: only a real, approved, in-scope evidence record may
produce a True flag; everything else is False and the plan stays CONDITIONAL.
"""
from __future__ import annotations

from app.services.simple_packing.top_load_evidence import (
    BLOCKED, PENDING, VERIFIED, TopLoadEvidence,
    describe, status_of, verified_flag,
)


def _approved(**over):
    base = dict(
        source_object="规格书 p.3 最大顶载 600kg",
        recorded_by="operator-a", recorded_at="2026-12-08T10:00:00",
        approved_by="engineer-b", approved_at="2026-12-08T11:00:00",
        state=VERIFIED, scope_package_ids=["P1", "P2"],
    )
    base.update(over)
    return base


def test_no_evidence_is_never_verified():
    assert verified_flag(None) is False
    assert verified_flag({}) is False
    assert status_of(None) == BLOCKED


def test_caller_supplied_true_without_record_is_ignored():
    # The old forgery channel: a bare boolean from the client.
    assert verified_flag({"top_load_evidence_verified": True}) is False


def test_pending_is_never_verified():
    assert verified_flag(_approved(state=PENDING)) is False


def test_verified_without_approver_is_never_verified():
    assert verified_flag(_approved(approved_by="")) is False
    assert verified_flag(_approved(approved_at="")) is False


def test_verified_without_source_or_recorder_is_never_verified():
    assert verified_flag(_approved(source_object="")) is False
    assert verified_flag(_approved(recorded_by="")) is False


def test_approved_in_scope_is_verified():
    assert verified_flag(_approved(), package_ids=["P1", "P2"]) is True
    assert verified_flag(_approved()) is True


def test_out_of_scope_cargo_is_not_covered():
    assert verified_flag(_approved(), package_ids=["P1", "P3"]) is False


def test_unknown_state_falls_back_to_blocked():
    assert verified_flag(_approved(state="FORGED")) is False


def test_dataclass_roundtrip():
    rec = TopLoadEvidence.from_dict(_approved())
    assert rec is not None
    assert verified_flag(rec) is True
    assert rec.to_dict()["state"] == VERIFIED


def test_describe_never_overstates():
    assert describe(None)["verified"] is False
    assert describe(None)["state"] == BLOCKED
    assert describe(_approved(state=PENDING))["verified"] is False
    assert describe(_approved())["verified"] is True
