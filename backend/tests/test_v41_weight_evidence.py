"""Gate V4.1-E — G.W./N.W. traceability + top-load evidence blockers."""
from __future__ import annotations

from app.services.loading.manifest import CargoPackage
from app.services.simple_packing.weight_evidence import (
    weight_trace, summarise_weights, append_state_change, blockers,
)
from app.services.simple_packing.top_load_evidence import (
    BLOCKED, VERIFIED, verified_flag,
)


def _pkg(cid, *, gross=None, net=None, basis="per_package", source=None, note=None):
    return CargoPackage(
        cargo_id=cid, description=cid, package_type="CTN", quantity=1,
        package_count=1, length_mm=1000, width_mm=800, height_mm=600,
        gross_weight_kg=gross, net_weight_kg=net,
        stackable=True, stackable_known=True,
        gross_weight_basis=basis, weight_source=source, weight_note=note,
    )


def test_gw_source_traceable_nw_independent():
    p = _pkg("A", gross=120.0, net=100.0, basis="gross", source="PL!B5", note="declared")
    t = weight_trace(p)
    assert t["verified_gross"] is True
    assert t["gross_weight_kg"] == 120.0
    assert t["net_weight_kg"] == 100.0  # N.W. independent, not merged
    assert t["weight_source"] == "PL!B5"
    assert t["weight_class"] == "gross"


def test_net_only_never_promoted_to_gross():
    # basis says net_only although the number sits in the gross field
    p = _pkg("B", gross=88.0, basis="net_only", source="PL!C9")
    t = weight_trace(p)
    assert t["verified_gross"] is False
    assert t["gross_weight_kg"] is None
    assert t["net_weight_kg"] == 88.0
    assert t["planning_mass_kg"] == 88.0  # real mass kept for planning, not as G.W.


def test_unknown_weight_stays_unknown():
    p = _pkg("C", gross=None, net=None)
    t = weight_trace(p)
    assert t["weight_class"] == "missing"
    assert t["verified_gross"] is False
    s = summarise_weights([p])
    assert s["unknown_count"] == 1
    assert s["delivery_mass_gate_open"] is False


def test_no_evidence_never_unblocks_even_with_verified_gross():
    pkgs = [_pkg("A", gross=120.0, basis="gross", source="PL!B5")]
    b = blockers(pkgs, None)
    assert b["blocked"] is True
    assert b["weight"]["delivery_mass_gate_open"] is True  # G.W. OK
    assert b["top_load_verified"] is False                  # but evidence missing
    assert any("顶载证据" in r for r in b["blocking_reasons"])
    assert "禁止生成完整承重通过结论" in b["conclusion"]


def test_forged_true_flag_without_evidence_rejected():
    # A caller-supplied {"top_load_evidence_verified": true} has no evidence record.
    assert verified_flag({"top_load_evidence_verified": True}) is False
    assert verified_flag({"state": VERIFIED, "approved_by": "", "approved_at": ""}) is False


def test_evidence_scope_must_cover_packages():
    ev = {
        "source_object": "spec p.3", "recorded_by": "op", "recorded_at": "2026-12-08",
        "state": VERIFIED, "approved_by": "engineer", "approved_at": "2026-12-08",
        "scope_package_ids": ["A"],
    }
    assert verified_flag(ev, package_ids=["A"]) is True
    assert verified_flag(ev, package_ids=["A", "B"]) is False  # B not covered


def test_state_change_history_is_append_only():
    h = append_state_change(None, from_state=BLOCKED, to_state="PENDING",
                            by="op", at="2026-12-08T10:00:00")
    h2 = append_state_change(h, from_state="PENDING", to_state=VERIFIED,
                             by="engineer", at="2026-12-08T11:00:00")
    assert len(h) == 1 and len(h2) == 2   # original not mutated
    assert h2[0]["seq"] == 1 and h2[1]["seq"] == 2
    assert h2[1]["to_state"] == VERIFIED
