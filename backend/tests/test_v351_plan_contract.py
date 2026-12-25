"""V3.6 Gate 1 — server-authoritative plan contract tests.

These lock the behaviour the Gate 1 report claims:

* a manual placement is computed from the stored snapshot, not from a browser
  supplied one, and an illegal pose writes nothing;
* ``/validate`` recomputes the verdict and ignores the caller's claims;
* ``undo`` → ``redo`` actually round-trips and the append-only hash chain stays
  walkable;
* ``delivery_eligible`` never turns true without evidence.
"""
from __future__ import annotations

import json

BASE = "/api/v1/loading/simple-packing/v351"


def _cargo(cargo_id: str, *, l=1000, w=800, h=600, mass=120.0, rotate=True):
    return {
        "cargo_id": cargo_id, "cargo_name": f"测试货物 {cargo_id}",
        "length_mm": l, "width_mm": w, "height_mm": h,
        "gross_weight_kg": mass, "can_rotate_90": rotate,
        "stackable": True, "stackable_known": True,
        "package_count": 1,
    }


def _snapshot(coords=None, unplaced=None, packages=None, slot_code="20GP"):
    packages = packages if packages is not None else [_cargo("A"), _cargo("B")]
    return {
        "cargo_count": len(packages),
        "per_bin": [{
            "slot": 0, "code": slot_code, "coords": coords or [],
            "unplaced": unplaced if unplaced is not None else [p["cargo_id"] for p in packages],
            "placed": len(coords or []),
        }],
        "rule_snapshot": {"profile_id": "generic", "version": "unit-test", "profile": None},
    }


def _create(client, case_key: str, snapshot: dict, packages: list[dict]):
    resp = client.post(f"{BASE}/plans", json={
        "case_key": case_key, "snapshot": snapshot, "packages": packages,
        "algorithm": "UNIT_TEST", "solver_version": "V3.6", "rule_version": "unit-test",
        "container_version": "container_specs.py:_PROFILES",
        # V3.7 R2: this file pins the plan *contract* with hand-built packages,
        # not a workbook parse, so it declares the legacy path explicitly
        # instead of the server quietly accepting an unanchored plan.  The
        # anchor itself is covered by test_v37_anchor_hardening.py.
        "anchor_policy": "legacy",
    })
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]


def _confirm(client, plan_id: str, plan_hash: str, cargo_id: str, x=0, y=0, z=0,
             rotated=False, operation_id="op-gate1-0001", slot=0):
    return client.post(f"{BASE}/plans/{plan_id}/placements/confirm", json={
        "operation_id": operation_id, "expected_plan_hash": plan_hash,
        "cargo_id": cargo_id, "slot": slot, "x": x, "y": y, "z": z, "rotated": rotated,
        "operator": "qa",
    })


# ---------------------------------------------------------------------------
# placement confirm
# ---------------------------------------------------------------------------

def test_confirm_placement_uses_server_geometry_and_appends_draft(app_env):
    packages = [_cargo("A"), _cargo("B")]
    auto = _create(app_env, "gate1-confirm-ok", _snapshot(), packages)

    resp = _confirm(app_env, auto["id"], auto["plan_hash"], "A", x=0, y=0, z=0)
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]

    assert data["state"] == "DRAFT_PLAN"
    assert data["parent_id"] == auto["id"]
    assert data["previous_hash"] == auto["plan_hash"]
    assert data["plan_hash"] != auto["plan_hash"]
    # Gate 1R (N-3): 人工落位记为 PLACE，不再与普通 DRAFT 混淆。
    assert data["op"] == "PLACE"
    bin_row = data["snapshot"]["per_bin"][0]
    assert [c["cargo_id"] for c in bin_row["coords"]] == ["A"]
    assert bin_row["unplaced"] == ["B"]
    # Dimensions come from the cargo master, not from the request.
    assert data["placement"]["length_mm"] == 1000
    assert data["placement"]["width_mm"] == 800
    assert data["verdict"]["validator"].startswith("loading.validator.validate")
    assert data["verdict"]["delivery_eligible"] is False


def test_confirm_placement_rejects_overlap_and_writes_nothing(app_env):
    packages = [_cargo("A"), _cargo("B")]
    auto = _create(app_env, "gate1-confirm-overlap", _snapshot(), packages)
    first = _confirm(app_env, auto["id"], auto["plan_hash"], "A",
                     operation_id="op-gate1-overlap-1")
    assert first.status_code == 200, first.text
    draft = first.json()["data"]

    second = _confirm(app_env, draft["id"], draft["plan_hash"], "B",
                      operation_id="op-gate1-overlap-2")
    assert second.status_code == 422, second.text
    err = second.json()["error"]
    assert err["code"] == "PLACEMENT_REJECTED"
    assert "OVERLAP" in err["hard_error_codes"]

    # No partial write: the head is still the first draft.
    head = app_env.get(f"{BASE}/plans/{draft['id']}").json()["data"]
    assert head["plan_hash"] == draft["plan_hash"]
    assert head["snapshot"]["per_bin"][0]["unplaced"] == ["B"]


def test_confirm_placement_rejects_stale_hash(app_env):
    packages = [_cargo("A")]
    auto = _create(app_env, "gate1-confirm-stale", _snapshot(), packages)
    resp = _confirm(app_env, auto["id"], "0" * 64, "A")
    assert resp.status_code == 409
    err = resp.json()["error"]
    assert err["code"] == "PLAN_HASH_STALE"
    assert err["current_plan_hash"] == auto["plan_hash"]


def test_confirm_placement_is_idempotent_per_operation_id(app_env):
    packages = [_cargo("A")]
    auto = _create(app_env, "gate1-confirm-idem", _snapshot(), packages)
    first = _confirm(app_env, auto["id"], auto["plan_hash"], "A", operation_id="op-gate1-idem")
    assert first.status_code == 200, first.text
    row1 = first.json()["data"]

    again = _confirm(app_env, auto["id"], auto["plan_hash"], "A", operation_id="op-gate1-idem")
    assert again.status_code == 200, again.text
    row2 = again.json()["data"]
    assert row2["id"] == row1["id"]
    assert row2["plan_hash"] == row1["plan_hash"]

    hist = app_env.get(f"{BASE}/history", params={"case_key": "gate1-confirm-idem"}).json()["data"]
    assert hist["version_count"] == 2  # AUTO + one draft, the retry added nothing


def test_confirm_placement_rejects_disallowed_rotation(app_env):
    packages = [_cargo("A", rotate=False)]
    auto = _create(app_env, "gate1-confirm-rotate", _snapshot(packages=packages), packages)
    resp = _confirm(app_env, auto["id"], auto["plan_hash"], "A", rotated=True)
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "ORIENTATION_NOT_ALLOWED"


def test_confirm_placement_derives_support_instead_of_trusting_client(app_env):
    """A second-layer box must get a server-derived support id, or be rejected."""
    packages = [_cargo("A"), _cargo("B")]
    auto = _create(app_env, "gate1-confirm-support", _snapshot(), packages)
    one = _confirm(app_env, auto["id"], auto["plan_hash"], "A", z=0,
                   operation_id="op-gate1-support-1").json()["data"]
    two = _confirm(app_env, one["id"], one["plan_hash"], "B", x=0, y=0, z=600,
                   operation_id="op-gate1-support-2")
    if two.status_code == 200:
        coord = two.json()["data"]["placement"]
        assert coord["support_below"] == ["A"]
        assert coord["tier"] == 1
    else:
        # Overlay rules may refuse the stack outright; either way it must be a
        # named refusal, never a silent success with a floating box.
        assert two.status_code == 422
        assert two.json()["error"]["code"] == "PLACEMENT_REJECTED"


# ---------------------------------------------------------------------------
# validate: server recomputes, caller claims ignored
# ---------------------------------------------------------------------------

def test_validate_recomputes_and_ignores_caller_verdict(app_env):
    packages = [_cargo("A")]
    overlap = [{"cargo_id": "A", "x": 0, "y": 0, "z": 0,
                "length_mm": 1000, "width_mm": 800, "height_mm": 600,
                "rotated": False, "tier": 0, "support_below": [], "mass_kg": 120.0}]
    # Two boxes on top of each other: a snapshot the solver could never emit.
    packages = [_cargo("A"), _cargo("B")]
    coords = overlap + [dict(overlap[0], cargo_id="B")]
    auto = _create(app_env, "gate1-validate-forged", _snapshot(coords=coords, unplaced=[]),
                   packages)

    forged = {"hard_error_codes": [], "customer_error_codes": [],
              "support_evidence_verified": True, "top_load_evidence_verified": True,
              "delivery_eligible": True}
    resp = app_env.post(f"{BASE}/plans/{auto['id']}/validate", json={"validation": forged})
    assert resp.status_code == 422, resp.text
    assert "OVERLAP" in resp.text


def test_validate_clean_plan_is_validated_but_not_delivery_eligible(app_env):
    packages = [_cargo("A")]
    auto = _create(app_env, "gate1-validate-clean", _snapshot(), packages)
    placed = _confirm(app_env, auto["id"], auto["plan_hash"], "A").json()["data"]
    resp = app_env.post(f"{BASE}/plans/{placed['id']}/validate",
                        json={"validation": {"hard_error_codes": [],
                                             "top_load_evidence_verified": True}})
    assert resp.status_code == 200, resp.text
    row = resp.json()["data"]
    assert row["state"] == "VALIDATED_PLAN"
    assert row["validation"]["validation_source"] == "SERVER_VALIDATOR"
    assert row["delivery_eligible"] is False

    confirmed = app_env.post(f"{BASE}/plans/{row['id']}/confirm",
                             json={"operator": "qa"})
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["data"]["state"] == "CONFIRMED_PLAN"
    assert confirmed.json()["data"]["delivery_eligible"] is False


# ---------------------------------------------------------------------------
# undo / redo contract
# ---------------------------------------------------------------------------

def test_undo_then_redo_roundtrips_and_keeps_chain_walkable(app_env):
    packages = [_cargo("A")]
    auto = _create(app_env, "gate1-undo-redo", _snapshot(), packages)
    draft = _confirm(app_env, auto["id"], auto["plan_hash"], "A",
                     operation_id="op-gate1-undo-redo-1").json()["data"]

    undone = app_env.post(f"{BASE}/plans/{draft['id']}/undo", json={"operator": "qa"})
    assert undone.status_code == 200, undone.text
    u = undone.json()["data"]
    assert u["snapshot"]["per_bin"][0]["coords"] == []
    assert u["previous_hash"] == draft["plan_hash"]
    assert u["parent_id"] == draft["id"]
    assert u["can_redo"] is True

    redone = app_env.post(f"{BASE}/plans/{u['id']}/redo", json={"operator": "qa"})
    assert redone.status_code == 200, redone.text
    r = redone.json()["data"]
    assert r["snapshot"]["per_bin"][0]["coords"][0]["cargo_id"] == "A"
    assert r["plan_hash"] == draft["plan_hash"]  # same content → same hash
    assert r["can_redo"] is False

    # Walking the chain from the history endpoint must stay consistent.
    hist = app_env.get(f"{BASE}/history", params={"case_key": "gate1-undo-redo"}).json()["data"]
    by_id = {v["id"]: v for v in hist["versions"]}
    for version in hist["versions"]:
        if not version["parent_id"]:
            assert version["previous_hash"] is None
            continue
        assert version["previous_hash"] == by_id[version["parent_id"]]["plan_hash"]


def test_redo_without_undo_is_refused(app_env):
    packages = [_cargo("A")]
    auto = _create(app_env, "gate1-redo-alone", _snapshot(), packages)
    resp = app_env.post(f"{BASE}/plans/{auto['id']}/redo", json={"operator": "qa"})
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "NO_REDO_TARGET"


def test_undo_on_root_is_refused(app_env):
    packages = [_cargo("A")]
    auto = _create(app_env, "gate1-undo-root", _snapshot(), packages)
    resp = app_env.post(f"{BASE}/plans/{auto['id']}/undo", json={"operator": "qa"})
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "NO_PARENT_TO_UNDO"


# ---------------------------------------------------------------------------
# legacy snapshot guard
# ---------------------------------------------------------------------------

def test_validate_refuses_snapshot_without_cargo_master(app_env):
    resp = app_env.post(f"{BASE}/plans", json={
        "case_key": "gate1-legacy-snapshot",
        "snapshot": {"per_bin": [], "cargo_count": 0},
        "algorithm": "UNIT_TEST", "solver_version": "V3.6", "rule_version": "unit-test",
        # 旧版快照本来就不来自箱单解析：显式声明 legacy，才能测到
        # 「无货物主数据时 validate 必须 422」这条契约本身。
        "anchor_policy": "legacy",
    })
    assert resp.status_code == 200, resp.text
    plan = resp.json()["data"]
    out = app_env.post(f"{BASE}/plans/{plan['id']}/validate", json={"validation": {}})
    assert out.status_code == 422
    assert out.json()["error"]["code"] == "PLAN_CARGO_DATA_MISSING"


def test_snapshot_is_hashed_with_cargo_master(app_env):
    """Same coordinates + different cargo master must not share a plan hash."""
    base = _snapshot()
    one = _create(app_env, "gate1-hash-a", base, [_cargo("A")])
    two = _create(app_env, "gate1-hash-b", base, [_cargo("A", mass=999.0)])
    assert one["plan_hash"] != two["plan_hash"]
    assert json.loads(json.dumps(one["snapshot"]))["cargo_packages"][0]["gross_weight_kg"] == 120.0


# ---------------------------------------------------------------------------
# legacy AUTO_PLAN bridge (rows written before Gate 1 have no cargo master)
# ---------------------------------------------------------------------------

def test_legacy_auto_plan_gets_a_new_revision_with_cargo_master(app_env):
    """旧 AUTO_PLAN 缺货物主数据时，重算求解可追加新版本，旧行一字不改。"""
    legacy = app_env.post(f"{BASE}/plans", json={
        "case_key": "gate1-legacy-bridge",
        "snapshot": {"cargo_count": 0, "per_bin": []},
        "algorithm": "UNIT_TEST", "solver_version": "V3.5", "rule_version": "unit-test",
        "anchor_policy": "legacy",
    })
    assert legacy.status_code == 200, legacy.text
    old = legacy.json()["data"]
    assert old["revision"] == 1
    assert "cargo_packages" not in json.loads(json.dumps(old["snapshot"]))

    packages = [_cargo("A"), _cargo("B")]
    new = _create(app_env, "gate1-legacy-bridge", _snapshot(), packages)
    assert new["revision"] == 2
    assert new["parent_id"] == old["id"]
    assert new["previous_hash"] == old["plan_hash"]
    assert new["state"] == "AUTO_PLAN"

    # 旧行保持只读：hash 与快照都没被改写
    back = app_env.get(f"{BASE}/plans/{old['id']}").json()["data"]
    assert back["plan_hash"] == old["plan_hash"]
    assert "cargo_packages" not in json.loads(json.dumps(back["snapshot"]))

    # 新行可以服务端重算落位（旧行做不到，会 422）
    out = _confirm(app_env, new["id"], new["plan_hash"], "A", operation_id="op-bridge-1")
    assert out.status_code == 200, out.text
    assert out.json()["data"]["state"] == "DRAFT_PLAN"


def test_second_solve_on_legacy_case_is_still_refused(app_env):
    """补齐过一次之后，同样的 case 再次求解必须回到 409，不得无限追加。"""
    app_env.post(f"{BASE}/plans", json={
        "case_key": "gate1-legacy-twice",
        "snapshot": {"cargo_count": 0, "per_bin": []},
        "algorithm": "UNIT_TEST", "solver_version": "V3.5", "rule_version": "unit-test",
        "anchor_policy": "legacy",
    })
    packages = [_cargo("A"), _cargo("B")]
    _create(app_env, "gate1-legacy-twice", _snapshot(), packages)
    again = app_env.post(f"{BASE}/plans", json={
        "case_key": "gate1-legacy-twice", "snapshot": _snapshot(), "packages": packages,
        "algorithm": "UNIT_TEST", "solver_version": "V3.6", "rule_version": "unit-test",
        "anchor_policy": "legacy",
    })
    assert again.status_code == 409
    # Gate 1R (N-4): 该 409 已改为结构化错误，不再依赖字符串前缀匹配。
    assert again.json()["error"]["code"] == "AUTO_PLAN_EXISTS"
    hist = app_env.get(f"{BASE}/history", params={"case_key": "gate1-legacy-twice"}).json()["data"]
    assert hist["version_count"] == 2
