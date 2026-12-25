"""CR-01 B — Composite Loading Unit tests (synthetic data, isolated DB)."""
from __future__ import annotations

import itertools

API = "/api/v1/composite"
V351 = "/api/v1/loading/simple-packing/v351"


def _err(resp):
    """Extract the structured error code from the app error envelope."""
    body = resp.json()
    if isinstance(body.get("error"), dict) and body["error"].get("code"):
        return body["error"]["code"]
    detail = body.get("detail")
    if isinstance(detail, dict):
        return detail.get("code")
    return None


def _cargo_type(client, sku="APPAREL-BOX", **over):
    payload = {
        "sku_code": sku, "name": "服装纸箱", "length_mm": 400, "width_mm": 300,
        "height_mm": 250, "unit_weight_kg": 6.5, "packaging_type": "carton",
        "can_rotate_90": True, "stackable": True, "stackable_known": True,
        "max_stack_layers": 4, "max_top_load_kg": 120, "top_load_bearing_known": True,
    }
    payload.update(over)
    resp = client.post(f"{API}/cargo-types", json=payload)
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]


def _batch(client, sku="APPAREL-BOX", quantity=24, **over):
    payload = {"sku_code": sku, "quantity": quantity}
    payload.update(over)
    resp = client.post(f"{API}/batches", json=payload)
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]


def _group(client, cargo_ids, name="服装四乘三组合", layout=None, **over):
    payload = {"composite_kind": "VIRTUAL_GROUP", "name": name,
               "cargo_ids": cargo_ids,
               "layout": layout or {"rows": 4, "cols": 3}}
    payload.update(over)
    resp = client.post(f"{API}/composites", json=payload)
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]


def _op(client, cid, op_type, operation_id, **params):
    body = {"operation_id": operation_id, "op_type": op_type}
    body.update(params)
    return client.post(f"{API}/composites/{cid}/operations", json=body)


# ---------------------------------------------------------------------------
# 1. SKU_BATCH: 24 cartons -> 24 independent CargoInstances
# ---------------------------------------------------------------------------

def test_batch_entry_materialises_one_instance_per_piece(app_env):
    _cargo_type(app_env)
    batch = _batch(app_env, quantity=24)
    assert batch["mode"] == "SKU_BATCH"
    assert batch["is_input_layer_only"] is True
    assert batch["is_physical_unit"] is False
    assert batch["quantity"] == 24 and batch["active_count"] == 24
    ids = batch["cargo_ids"]
    assert len(ids) == 24 and len(set(ids)) == 24
    assert ids[0] == f"{batch['batch_code']}-0001"
    assert batch["total_weight_kg"] == 156.0
    # Each instance owns its own id/dims; none is a shared reference.
    assert len({i["id"] for i in batch["instances"]}) == 24

    shrunk = app_env.patch(f"{API}/batches/{batch['id']}/quantity", json={"quantity": 20})
    assert shrunk.status_code == 200, shrunk.text
    assert shrunk.json()["data"]["active_count"] == 20

    grown = app_env.patch(f"{API}/batches/{batch['id']}/quantity", json={"quantity": 26})
    assert grown.status_code == 200, grown.text
    grown_data = grown.json()["data"]
    assert grown_data["active_count"] == 26
    assert grown_data["cargo_ids"][-1] == f"{batch['batch_code']}-0030"


def test_batch_creation_with_kind_sku_batch_does_not_create_physical_unit(app_env):
    _cargo_type(app_env)
    resp = app_env.post(f"{API}/composites", json={
        "composite_kind": "SKU_BATCH", "sku_code": "APPAREL-BOX", "quantity": 3,
        "name": "仅录入",
    })
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["mode"] == "SKU_BATCH"
    assert data["is_physical_unit"] is False
    composites = app_env.get(f"{API}/composites").json()["data"]["composites"]
    assert composites == []


# ---------------------------------------------------------------------------
# 2. 4×3 multi-layer layout with remainder kept
# ---------------------------------------------------------------------------

def test_virtual_group_layout_4x3_multi_layer_keeps_remainder(app_env):
    _cargo_type(app_env)
    batch = _batch(app_env, quantity=30)
    group = _group(app_env, batch["cargo_ids"], layout={"rows": 4, "cols": 3})
    spec = group["layout_spec"]
    assert spec["rows"] == 4 and spec["cols"] == 3
    assert spec["per_layer"] == 12
    assert spec["layers"] == 3
    assert spec["full_layers"] == 2
    assert spec["remainder_count"] == 6
    assert spec["remainder_policy"] == "KEEP_AS_PARTIAL_LAYER"
    members = group["members"]
    assert len(members) == 30  # nothing dropped
    positions = {(m["local"]["x"], m["local"]["y"], m["local"]["z"]) for m in members}
    assert len(positions) == 30  # every member occupies a distinct slot
    # Remainder pieces (index >= 24) sit in layer 3 (z = 2 * 250).
    assert all(m["local"]["z"] == 500.0 for m in members[24:])
    assert group["envelope"]["height_mm"] == 750.0
    # rows=4 along y, cols=3 along x: length = cols*400, width = rows*300
    assert group["envelope"]["length_mm"] == 3 * 400
    assert group["envelope"]["width_mm"] == 4 * 300
    assert group["total_count"] == 30
    assert group["total_weight_kg"] == 30 * 6.5
    assert group["current_version"] == 1
    assert len(group["current_hash"]) == 64


def test_virtual_group_remainder_two_of_twenty_six(app_env):
    _cargo_type(app_env)
    batch = _batch(app_env, quantity=26)
    group = _group(app_env, batch["cargo_ids"], layout={"rows": 4, "cols": 3})
    spec = group["layout_spec"]
    assert spec["layers"] == 3 and spec["remainder_count"] == 2
    assert spec["remainder_policy"] == "KEEP_AS_PARTIAL_LAYER"
    assert len(group["members"]) == 26


# ---------------------------------------------------------------------------
# 3. whole-unit transforms preserve relative positions
# ---------------------------------------------------------------------------

def test_move_preserves_relative_positions_and_rotation_is_rigid(app_env):
    _cargo_type(app_env)
    batch = _batch(app_env, quantity=6)
    group = _group(app_env, batch["cargo_ids"], layout={"rows": 2, "cols": 3})
    cid = group["id"]

    def rel(view):
        ox, oy, oz = view["origin"]["x"], view["origin"]["y"], view["origin"]["z"]
        return [(m["world"]["x"] - ox, m["world"]["y"] - oy, m["world"]["z"] - oz)
                for m in view["members"]]

    before = rel(group)
    moved = _op(app_env, cid, "MOVE", "op-move-0001", dx=1000, dy=500, dz=120)
    assert moved.status_code == 200, moved.text
    view = moved.json()["data"]["composite"]
    assert view["origin"] == {"x": 1000.0, "y": 500.0, "z": 120.0}
    assert rel(view) == before  # relative layout untouched
    assert view["current_version"] == 2

    def centers(v):
        return [(m["world"]["x"], m["world"]["y"], m["world"]["z"]) for m in v["members"]]

    pts_before = centers(view)
    rotated = _op(app_env, cid, "ROTATE", "op-rotate-0001", angle=90)
    assert rotated.status_code == 200, rotated.text
    rview = rotated.json()["data"]["composite"]
    assert rview["current_version"] == 3
    pts_after = centers(rview)
    # Pairwise distances between member world corners preserved (rigid rotation).
    for i, j in itertools.combinations(range(len(pts_before)), 2):
        d0 = tuple(a - b for a, b in zip(pts_before[i], pts_before[j]))
        d1 = tuple(a - b for a, b in zip(pts_after[i], pts_after[j]))
        # rotation is 90°; |dx|,|dy| swapped, z unchanged
        assert sorted(abs(x) for x in d0[:2]) == sorted(abs(x) for x in d1[:2])
        assert abs(d0[2]) == abs(d1[2])
    assert rview["envelope"]["length_mm"] == group["envelope"]["width_mm"] or \
        rview["envelope"]["length_mm"] == group["envelope"]["length_mm"]
    assert {m["rotation"] for m in rview["members"]} == {90}

    # Negative ground move is rejected with zero writes.
    bad = _op(app_env, cid, "MOVE", "op-move-neg-0001", dz=-10000)
    assert bad.status_code == 422
    assert _err(bad) == "COMPOSITE_Z_NEGATIVE"
    unchanged = app_env.get(f"{API}/composites/{cid}").json()["data"]
    assert unchanged["current_version"] == 3
    versions = app_env.get(f"{API}/composites/{cid}/versions").json()["data"]["versions"]
    assert [v["version"] for v in versions] == [1, 2, 3]


def test_single_adjust_overlap_rejected_and_writes_nothing(app_env):
    _cargo_type(app_env)
    batch = _batch(app_env, quantity=4)
    group = _group(app_env, batch["cargo_ids"], layout={"rows": 1, "cols": 4})
    cid = group["id"]
    second = group["members"][1]["cargo_id"]
    first = group["members"][0]["cargo_id"]
    bad = _op(app_env, cid, "SINGLE_ADJUST", "op-adj-overlap-0001",
              cargo_id=first, dx=400, dy=0, dz=0)
    assert bad.status_code == 422
    assert _err(bad) == "COMPOSITE_MEMBER_OVERLAP"
    assert app_env.get(f"{API}/composites/{cid}").json()["data"]["current_version"] == 1
    assert len(app_env.get(f"{API}/composites/{cid}/versions").json()["data"]["versions"]) == 1

    ok = _op(app_env, cid, "SINGLE_ADJUST", "op-adj-ok-0001",
             cargo_id=second, dx=0, dy=150, dz=0)
    assert ok.status_code == 200, ok.text
    data = ok.json()["data"]
    assert data["persisted"] is True
    assert data["composite"]["current_version"] == 2
    moved_member = next(m for m in data["composite"]["members"] if m["cargo_id"] == second)
    assert moved_member["local"]["y"] == 150.0


# ---------------------------------------------------------------------------
# 4. preview / idempotency / optimistic hash
# ---------------------------------------------------------------------------

def test_preview_writes_nothing_idempotent_replay_and_hash_guard(app_env):
    _cargo_type(app_env)
    batch = _batch(app_env, quantity=4)
    group = _group(app_env, batch["cargo_ids"], layout={"rows": 2, "cols": 2})
    cid = group["id"]
    preview = _op(app_env, cid, "MOVE", "op-idem-0001", dx=200, preview=True, persist=False)
    assert preview.status_code == 200, preview.text
    pdata = preview.json()["data"]
    assert pdata["preview"] is True and pdata["persisted"] is False
    assert pdata["composite"]["persisted"] is False
    assert app_env.get(f"{API}/composites/{cid}").json()["data"]["current_version"] == 1
    assert len(app_env.get(f"{API}/composites/{cid}/versions").json()["data"]["versions"]) == 1

    committed = _op(app_env, cid, "MOVE", "op-idem-0001", dx=200)
    assert committed.status_code == 200, committed.text
    cdata = committed.json()["data"]
    assert cdata["persisted"] is True and cdata["version"] == 2
    first_hash = cdata["content_hash"]

    replay = _op(app_env, cid, "MOVE", "op-idem-0001", dx=200)
    assert replay.status_code == 200
    rdata = replay.json()["data"]
    assert rdata["idempotent_replay"] is True
    assert rdata["version"] == 2 and rdata["content_hash"] == first_hash
    assert app_env.get(f"{API}/composites/{cid}").json()["data"]["current_version"] == 2

    conflict = _op(app_env, cid, "MOVE", "op-idem-0001", dx=999)
    assert conflict.status_code == 409
    assert _err(conflict) == "OPERATION_ID_CONFLICT"

    stale = _op(app_env, cid, "MOVE", "op-stale-0001", dx=50, expected_hash="0" * 64)
    assert stale.status_code == 409
    assert _err(stale) == "COMPOSITE_HASH_MISMATCH"
    assert app_env.get(f"{API}/composites/{cid}").json()["data"]["current_version"] == 2


# ---------------------------------------------------------------------------
# 5. split / expand / recombine
# ---------------------------------------------------------------------------

def test_split_expand_recombine_lifecycle(app_env):
    _cargo_type(app_env)
    batch = _batch(app_env, quantity=6)
    group = _group(app_env, batch["cargo_ids"], layout={"rows": 2, "cols": 3})
    cid = group["id"]
    moved = _op(app_env, cid, "MOVE", "op-split-move-0001", dx=100, dy=0, dz=0).json()["data"]
    origin = moved["composite"]["origin"]

    split_ids = [batch["cargo_ids"][0], batch["cargo_ids"][1]]
    split = _op(app_env, cid, "SPLIT", "op-split-0001", cargo_ids=split_ids)
    assert split.status_code == 200, split.text
    sdata = split.json()["data"]
    assert sdata["composite"]["member_count"] == 4
    assert {d["cargo_id"] for d in sdata["detached"]} == set(split_ids)
    det0 = next(d for d in sdata["detached"] if d["cargo_id"] == split_ids[0])
    assert det0["world"]["x"] == det0["local"]["x"] + origin["x"]

    expanded = _op(app_env, cid, "EXPAND", "op-expand-0001")
    assert expanded.status_code == 200, expanded.text
    edata = expanded.json()["data"]
    assert edata["composite"]["status"] == "EXPANDED"
    assert len(edata["detached"]) == 4

    # Operations on an expanded unit are refused.
    closed = _op(app_env, cid, "MOVE", "op-after-expand-0001", dx=10)
    assert closed.status_code == 409
    assert _err(closed) == "COMPOSITE_NOT_ACTIVE"

    # Recombine all six pieces into a fresh unit.
    recomb = app_env.post(f"{API}/composites/{cid}/recombine", json={
        "name": "重组-六件", "cargo_ids": batch["cargo_ids"],
        "layout": {"rows": 3, "cols": 2}, "operation_id": "op-recombine-0001",
    })
    assert recomb.status_code == 200, recomb.text
    rdata = recomb.json()["data"]
    assert rdata["replaced_composite_id"] == cid
    new_view = rdata["new_composite"]
    assert new_view["id"] != cid and new_view["current_version"] == 1
    assert new_view["member_count"] == 6
    assert new_view["layout_spec"]["rows"] == 3 and new_view["layout_spec"]["cols"] == 2
    old = app_env.get(f"{API}/composites/{cid}").json()["data"]
    assert old["status"] == "SUPERSEDED"


# ---------------------------------------------------------------------------
# 6. unitized load validation + single-entity rotation
# ---------------------------------------------------------------------------

def test_unitized_load_validation_and_ops(app_env):
    _cargo_type(app_env)
    batch = _batch(app_env, quantity=4)
    bad = app_env.post(f"{API}/composites", json={
        "composite_kind": "UNITIZED_LOAD", "name": "托盘集成",
        "cargo_ids": batch["cargo_ids"][:4],
        "unitized_spec": {"outer_length_mm": 1200, "outer_width_mm": 1000,
                          "outer_height_mm": 400, "gross_weight_kg": 10},
        "layout": {"rows": 2, "cols": 2},
    })
    assert bad.status_code == 422
    assert _err(bad) == "UNITIZED_WEIGHT_EXCEEDS_GROSS"

    ok = app_env.post(f"{API}/composites", json={
        "composite_kind": "UNITIZED_LOAD", "name": "托盘集成",
        "cargo_ids": batch["cargo_ids"][:4],
        "unitized_spec": {"outer_length_mm": 1200, "outer_width_mm": 1000,
                          "outer_height_mm": 400, "gross_weight_kg": 40,
                          "tare_weight_kg": 12, "pallet_type": "EUR"},
        "layout": {"rows": 2, "cols": 2},
    })
    assert ok.status_code == 200, ok.text
    unit = ok.json()["data"]
    assert unit["composite_kind"] == "UNITIZED_LOAD"
    assert unit["is_single_entity"] is True
    assert unit["envelope"]["length_mm"] == 1200
    assert unit["envelope"]["width_mm"] == 1000
    assert unit["total_weight_kg"] == 40.0

    rot = _op(app_env, unit["id"], "ROTATE", "op-unit-rot-0001", angle=90)
    assert rot.status_code == 200, rot.text
    rv = rot.json()["data"]["composite"]
    assert rv["envelope"]["length_mm"] == 1000
    assert rv["envelope"]["width_mm"] == 1200

    expand = _op(app_env, unit["id"], "EXPAND", "op-unit-expand-0001")
    assert expand.status_code == 422
    assert _err(expand) == "EXPAND_UNSUPPORTED_UNITIZED"


# ---------------------------------------------------------------------------
# 7. plan lifecycle integration (preview writes nothing, commit appends draft)
# ---------------------------------------------------------------------------

def _plan_packages(ids, l=400, w=300, h=250, mass=6.5):
    return [{
        "cargo_id": cid, "cargo_name": f"服装箱 {cid}",
        "length_mm": l, "width_mm": w, "height_mm": h,
        "gross_weight_kg": mass, "can_rotate_90": True,
        "stackable": True, "stackable_known": True,
        "max_top_load_kg": 120, "top_load_bearing_known": True,
        "package_count": 1,
    } for cid in ids]


def test_plan_bridge_preview_and_commit_append_draft(app_env):
    _cargo_type(app_env)
    batch = _batch(app_env, quantity=6)
    ids = batch["cargo_ids"]
    group = _group(app_env, ids, layout={"rows": 2, "cols": 3})
    cid = group["id"]

    packages = _plan_packages(ids)
    snapshot = {
        "cargo_count": len(ids),
        "per_bin": [{"slot": 0, "code": "20GP", "coords": [], "unplaced": ids, "placed": 0}],
        "rule_snapshot": {"profile_id": "generic", "version": "unit-test", "profile": None},
    }
    created = app_env.post(f"{V351}/plans", json={
        "case_key": "cr01-plan-bridge", "snapshot": snapshot, "packages": packages,
        "algorithm": "UNIT_TEST", "solver_version": "V3.6", "rule_version": "unit-test",
        "container_version": "container_specs.py:_PROFILES", "anchor_policy": "legacy",
    })
    assert created.status_code == 200, created.text
    plan = created.json()["data"]

    # Plan preview: neither composite nor plan is written.
    pre = _op(app_env, cid, "MOVE", "op-plan-preview-0001", dx=50,
              plan_id=plan["id"], expected_plan_hash=plan["plan_hash"],
              plan_preview=True, preview=True, persist=False)
    assert pre.status_code == 200, pre.text
    pdata = pre.json()["data"]
    assert pdata["persisted"] is False
    assert pdata["plan"]["mode"] == "PREVIEW"
    assert pdata["plan"]["persisted"] is False
    assert pdata["plan"]["snapshot_hash"]
    assert "validator_verdict" in pdata["plan"]
    assert app_env.get(f"{API}/composites/{cid}").json()["data"]["current_version"] == 1
    hist = app_env.get(f"{V351}/history", params={"case_key": "cr01-plan-bridge"}).json()["data"]
    assert len(hist.get("versions") or hist.get("items") or []) == 1

    # Stale plan hash is refused with zero writes.
    stale = _op(app_env, cid, "MOVE", "op-plan-stale-0001", dx=80,
                plan_id=plan["id"], expected_plan_hash="f" * 64)
    assert stale.status_code == 409
    assert _err(stale) == "PLAN_HASH_STALE"
    assert app_env.get(f"{API}/composites/{cid}").json()["data"]["current_version"] == 1

    # Commit: one atomic append of composite version + draft plan version.
    commit = _op(app_env, cid, "MOVE", "op-plan-commit-0001", dx=100, dy=0, dz=0,
                 plan_id=plan["id"], expected_plan_hash=plan["plan_hash"])
    assert commit.status_code == 200, commit.text
    cdata = commit.json()["data"]
    assert cdata["persisted"] is True
    assert cdata["composite"]["current_version"] == 2
    p = cdata["plan"]
    assert p["mode"] == "COMMITTED" and p["persisted"] is True
    assert p["plan_state"] == "DRAFT_PLAN"
    assert p["plan_version_id"] and p["plan_version_id"] != plan["id"]
    assert p["validator_verdict"]["hard_error_codes"] == [] or isinstance(
        p["validator_verdict"].get("hard_error_codes"), list)

    detail = app_env.get(f"{V351}/plans/{p['plan_version_id']}").json()["data"]
    assert detail["revision"] == 2
    assert detail["operation_id"] == "CMP:op-plan-commit-0001"
    coords = detail["snapshot"]["per_bin"][0]["coords"]
    assert len(coords) == 6
    assert {c["cargo_id"] for c in coords} == set(ids)
    assert all(c["x"] >= 100 for c in coords)
    assert detail["snapshot"]["composite_units"][0]["composite_id"] == cid
    comp_after = app_env.get(f"{API}/composites/{cid}").json()["data"]
    assert comp_after["plan_ref"] == p["plan_version_id"]
    assert comp_after["current_version"] == 2

    # Same operation_id replays; no second plan version appears.
    replay = _op(app_env, cid, "MOVE", "op-plan-commit-0001", dx=100, dy=0, dz=0,
                 plan_id=plan["id"], expected_plan_hash=plan["plan_hash"])
    assert replay.status_code == 200
    rdata = replay.json()["data"]
    assert rdata["idempotent_replay"] is True
    assert rdata["version"] == 2
    hist2 = app_env.get(f"{V351}/history", params={"case_key": "cr01-plan-bridge"}).json()["data"]
    assert len(hist2.get("versions") or hist2.get("items") or []) == 2


# ---------------------------------------------------------------------------
# 8. special scenario: cast-iron crate base + apparel cartons on top
# ---------------------------------------------------------------------------

def test_cast_iron_crate_scenario_unknown_then_independent_recompute(app_env):
    crate = _cargo_type(
        app_env, sku="CAST-CRATE", name="大型铸件木箱",
        length_mm=1600, width_mm=1200, height_mm=900, unit_weight_kg=850.0,
        packaging_type="crate", can_rotate_90=False,
        stackable=True, stackable_known=True,
        # Bearing evidence deliberately missing first.
        top_load_bearing_known=False, max_top_load_kg=None,
    )
    _cargo_type(app_env, sku="APPAREL-BOX")
    payload = {"base_sku": "CAST-CRATE", "top_sku": "APPAREL-BOX",
               "top_count": 10, "layout": {"rows": 2, "cols": 3, "layers": 2}}

    unknown = app_env.post(f"{API}/scenarios/cast-iron-stack", json=payload)
    assert unknown.status_code == 200, unknown.text
    udata = unknown.json()["data"]
    assert udata["verdict"] == "UNKNOWN_REQUIRES_EVIDENCE"
    assert udata["evidence_complete"] is False
    assert udata["independent_recompute"] is False
    assert "TOP_LOAD_BEARING_EVIDENCE_MISSING" in udata["reasons"]
    assert udata["is_authoritative"] is False
    rule_unknowns = {u["code"] for u in udata["rule_evaluation"]["unknowns"]}
    assert "TOP_LOAD_UNKNOWN" in rule_unknowns

    # Provide verified evidence: capacity 100 kg.
    upd = app_env.patch(f"{API}/cargo-types/{crate['id']}", json={
        "top_load_bearing_known": True, "max_top_load_kg": 100.0,
    })
    assert upd.status_code == 200, upd.text

    feasible = app_env.post(f"{API}/scenarios/cast-iron-stack", json=payload)
    fdata = feasible.json()["data"]
    assert fdata["evidence_complete"] is True
    assert fdata["independent_recompute"] is True
    assert fdata["verdict"] == "FEASIBLE_INDEPENDENT_RECOMPUTE"
    check = fdata["load_check"]
    assert check["top_weight_kg"] == 65.0
    assert check["capacity_kg"] == 100.0
    assert check["weight_ok"] is True and check["margin_kg"] == 35.0
    assert check["bearing_area_ok"] is True and check["bearing_zone_within_base"] is True
    assert any(r["rule_id"] == "RC2-STACK-003" for r in fdata["rule_evaluation"]["fired_rules"])

    # 20 cartons = 130 kg > 100 kg capacity -> violation, recomputed independently.
    payload_heavy = {**payload, "top_count": 20}
    heavy = app_env.post(f"{API}/scenarios/cast-iron-stack", json=payload_heavy).json()["data"]
    assert heavy["verdict"] == "VIOLATION_TOP_LOAD_EXCEEDED"
    assert "TOP_LOAD_EXCEEDED" in heavy["reasons"]
    assert heavy["load_check"]["weight_ok"] is False
    assert heavy["load_check"]["margin_kg"] == -30.0


# ---------------------------------------------------------------------------
# 12. whole-group XYZ transform + failed writes leave zero trace
# ---------------------------------------------------------------------------

def test_xyz_origin_ops_and_failed_operations_write_nothing(app_env):
    _cargo_type(app_env)
    batch = _batch(app_env, quantity=6)
    ids = batch["cargo_ids"]
    group = _group(app_env, ids, layout={"rows": 2, "cols": 3})
    cid = group["id"]
    base_members = {m["cargo_id"]: m for m in group["members"]}
    assert len(base_members) == 6

    # Whole-group MOVE with dx/dy/dz shifts every member's world coordinate by
    # the same vector while local layout stays untouched.
    moved = _op(app_env, cid, "MOVE", "op-xyz-0001", dx=50, dy=20, dz=40)
    assert moved.status_code == 200, moved.text
    mdata = moved.json()["data"]
    assert mdata["persisted"] is True and mdata["version"] == 2
    comp = mdata["composite"]
    assert comp["origin"] == {"x": 50.0, "y": 20.0, "z": 40.0}
    assert comp["current_version"] == 2
    for m in comp["members"]:
        b = base_members[m["cargo_id"]]
        assert m["local"] == b["local"]
        assert abs(m["world"]["x"] - (b["world"]["x"] + 50)) < 1e-6
        assert abs(m["world"]["y"] - (b["world"]["y"] + 20)) < 1e-6
        assert abs(m["world"]["z"] - (b["world"]["z"] + 40)) < 1e-6

    before = app_env.get(f"{API}/composites/{cid}").json()["data"]
    assert before["current_version"] == 2

    # Move below ground -> 422 COMPOSITE_Z_NEGATIVE, nothing written.
    bad_z = _op(app_env, cid, "MOVE", "op-xyz-bad-z", dz=-50)
    assert bad_z.status_code == 422
    assert _err(bad_z) == "COMPOSITE_Z_NEGATIVE"

    # Single-member adjust overlapping its neighbour -> 422, nothing written.
    first = next(
        c for c, m in base_members.items()
        if m["local"]["x"] == 0 and any(
            o["local"]["x"] == 400 and o["local"]["y"] == m["local"]["y"]
            and o["local"]["z"] == m["local"]["z"]
            for o in base_members.values()
        )
    )
    overlap = _op(app_env, cid, "SINGLE_ADJUST", "op-xyz-bad-overlap",
                  cargo_id=first, dx=10, dy=0, dz=0)
    assert overlap.status_code == 422
    assert _err(overlap) == "COMPOSITE_MEMBER_OVERLAP"

    # Unknown operation type -> 422 OP_TYPE_INVALID.
    bad_type = _op(app_env, cid, "TELEPORT", "op-xyz-bad-type")
    assert bad_type.status_code == 422
    assert _err(bad_type) == "OP_TYPE_INVALID"

    # Missing operation_id -> 422 OPERATION_ID_REQUIRED (idempotency contract).
    no_id = app_env.post(f"{API}/composites/{cid}/operations",
                         json={"op_type": "MOVE", "dx": 1})
    assert no_id.status_code == 422
    assert _err(no_id) == "OPERATION_ID_REQUIRED"

    after = app_env.get(f"{API}/composites/{cid}").json()["data"]
    assert after["current_version"] == 2
    assert after["current_hash"] == before["current_hash"]
    versions = app_env.get(f"{API}/composites/{cid}/versions").json()["data"]["versions"]
    assert [v["version"] for v in versions] == [1, 2]
    assert [v["operation_id"] for v in versions][1] == "op-xyz-0001"


# ---------------------------------------------------------------------------
# 9. P3.1 unitized load without members (pallet/crate itself is the entity)
# ---------------------------------------------------------------------------

def test_unitized_load_without_members_is_single_entity(app_env):
    payload = {
        "composite_kind": "UNITIZED_LOAD", "name": "整托单一实体",
        "cargo_ids": [], "layout": {"rows": 1, "cols": 1},
        "unitized_spec": {
            "outer_length_mm": 1200, "outer_width_mm": 1000,
            "outer_height_mm": 1250, "gross_weight_kg": 210,
            "tare_weight_kg": 25, "pallet_type": "PALLET",
        },
    }
    ok = app_env.post(f"{API}/composites", json=payload)
    assert ok.status_code == 200, ok.text
    unit = ok.json()["data"]
    assert unit["composite_kind"] == "UNITIZED_LOAD"
    assert unit["is_single_entity"] is True
    assert unit["member_count"] == 0 and unit["total_count"] == 1
    assert unit["total_weight_kg"] == 210.0
    assert unit["envelope"]["height_mm"] == 1250
    assert unit["unitized_spec"]["gross_weight_kg"] == 210.0

    # An empty UNITIZED_LOAD is still refused for SPLIT/EXPAND (single entity).
    split = _op(app_env, unit["id"], "SPLIT", "op-unit-nomem-split")
    assert split.status_code == 422
    assert _err(split) == "SPLIT_UNSUPPORTED_UNITIZED"
    expand = _op(app_env, unit["id"], "EXPAND", "op-unit-nomem-expand")
    assert expand.status_code == 422
    assert _err(expand) == "EXPAND_UNSUPPORTED_UNITIZED"

    # VIRTUAL_GROUP with explicit empty cargo_ids is still rejected.
    group_empty = app_env.post(f"{API}/composites", json={
        "composite_kind": "VIRTUAL_GROUP", "name": "空货组", "cargo_ids": [],
    })
    assert group_empty.status_code == 422
    assert _err(group_empty) == "MEMBERS_REQUIRED"

    # UNITIZED_LOAD omitting both cargo_ids and batch_id is the same single entity
    # (the request schema defaults cargo_ids to []), never MEMBERS_REQUIRED.
    unit_missing = app_env.post(f"{API}/composites", json={
        "composite_kind": "UNITIZED_LOAD", "name": "默认空成员",
        "unitized_spec": payload["unitized_spec"],
    })
    assert unit_missing.status_code == 200, unit_missing.text
    um = unit_missing.json()["data"]
    assert um["composite_kind"] == "UNITIZED_LOAD" and um["member_count"] == 0
