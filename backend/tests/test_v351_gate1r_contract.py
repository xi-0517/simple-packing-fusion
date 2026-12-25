"""V3.6 Gate 1R — N-3 history payload + N-4 structured business errors.

N-3: ``/history`` must expose ``op`` / ``operation_id`` / ``can_undo`` /
``can_redo`` (and the operation kind must distinguish PLACE from a generic
DRAFT), so the front-end dropdown does not have to guess from state+hash.

N-4: every lifecycle rejection must arrive as ``error.code``, never as a
``HTTP_ERROR`` wrapper around a "SOMETHING: detail" string.  These tests pin the
codes the UI is allowed to switch on.
"""
from __future__ import annotations

BASE = "/api/v1/loading/simple-packing/v351"


def _cargo(cargo_id: str, *, l=1000, w=800, h=600, mass=120.0, rotate=True):
    return {
        "cargo_id": cargo_id, "cargo_name": f"测试货物 {cargo_id}",
        "length_mm": l, "width_mm": w, "height_mm": h,
        "gross_weight_kg": mass, "can_rotate_90": rotate,
        "stackable": True, "stackable_known": True,
        "package_count": 1,
    }


def _snapshot(coords=None, unplaced=None, packages=None):
    packages = packages if packages is not None else [_cargo("A"), _cargo("B")]
    return {
        "cargo_count": len(packages),
        "per_bin": [{
            "slot": 0, "code": "20GP", "coords": coords or [],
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
        # V3.7 R2: hand-built fixtures, no workbook parse behind them — declare
        # the legacy path rather than letting the server accept an unanchored
        # plan by default.  Anchor enforcement is tested in
        # test_v37_anchor_hardening.py.
        "anchor_policy": "legacy",
    })
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]


def _confirm(client, plan_id: str, plan_hash: str, cargo_id: str, operation_id="op-1r-0001",
             x=0, y=0, z=0, rotated=False, slot=0):
    return client.post(f"{BASE}/plans/{plan_id}/placements/confirm", json={
        "operation_id": operation_id, "expected_plan_hash": plan_hash,
        "cargo_id": cargo_id, "slot": slot, "x": x, "y": y, "z": z,
        "rotated": rotated, "operator": "qa",
    })


def _err(resp):
    """Every business error must be structured; raw strings are a failure."""
    assert resp.json().get("error") is not None, resp.text
    err = resp.json()["error"]
    assert err.get("code") != "HTTP_ERROR", f"仍然是字符串错误：{resp.text}"
    assert isinstance(err.get("code"), str) and err["code"]
    return err


# ---------------------------------------------------------------------------
# N-3: history payload
# ---------------------------------------------------------------------------

def test_history_exposes_operation_metadata_and_capability_bits(app_env):
    packages = [_cargo("A"), _cargo("B")]
    auto = _create(app_env, "1r-history-meta", _snapshot(), packages)
    placed = _confirm(app_env, auto["id"], auto["plan_hash"], "A",
                      operation_id="op-1r-history-1")
    assert placed.status_code == 200, placed.text
    draft = placed.json()["data"]

    hist = app_env.get(f"{BASE}/history", params={"case_key": "1r-history-meta"}).json()["data"]
    assert hist["version_count"] == 2
    first, second = hist["versions"]

    # 每个字段都是 N-3 要求的显式字段，前端不必从 state+hash 猜操作类型
    for row in (first, second):
        for key in ("revision", "state", "plan_hash", "op", "operation_id",
                    "can_undo", "can_redo"):
            assert key in row, f"history 缺少 {key}"

    assert first["op"] == "AUTO"
    assert second["op"] == "PLACE"
    assert second["operation_id"] == "op-1r-history-1"
    # 服务端能力位：AUTO 有父版本可撤销但不可重做
    assert first["can_undo"] is False
    assert second["can_undo"] is True
    assert first["can_redo"] is False
    assert second["can_redo"] is False


def test_history_distinguishes_undo_redo_and_place(app_env):
    packages = [_cargo("A")]
    auto = _create(app_env, "1r-history-kinds", _snapshot(), packages)
    placed = _confirm(app_env, auto["id"], auto["plan_hash"], "A",
                      operation_id="op-1r-kind-place").json()["data"]
    undone = app_env.post(f"{BASE}/plans/{placed['id']}/undo",
                          json={"operator": "qa"}).json()["data"]
    assert undone["op"] == "UNDO"
    redone = app_env.post(f"{BASE}/plans/{undone['id']}/redo",
                          json={"operator": "qa"}).json()["data"]
    assert redone["op"] == "REDO"

    hist = app_env.get(f"{BASE}/history", params={"case_key": "1r-history-kinds"}).json()["data"]
    ops = [v["op"] for v in hist["versions"]]
    assert ops == ["AUTO", "PLACE", "UNDO", "REDO"]
    # 只有 UNDO 产生的版本可以重做
    redo_bits = {v["op"]: v["can_redo"] for v in hist["versions"]}
    assert redo_bits["UNDO"] is True
    assert redo_bits["PLACE"] is False
    assert redo_bits["REDO"] is False


# ---------------------------------------------------------------------------
# N-4: structured business errors
# ---------------------------------------------------------------------------

def test_error_plan_not_found_is_structured(app_env):
    resp = app_env.get(f"{BASE}/plans/does-not-exist")
    assert resp.status_code == 404
    err = _err(resp)
    assert err["code"] == "PLAN_NOT_FOUND"
    assert err["plan_id"] == "does-not-exist"


def test_error_auto_plan_exists_is_structured(app_env):
    packages = [_cargo("A")]
    auto = _create(app_env, "1r-err-auto-exists", _snapshot(), packages)
    again = app_env.post(f"{BASE}/plans", json={
        "case_key": "1r-err-auto-exists", "snapshot": _snapshot(), "packages": packages,
        "algorithm": "UNIT_TEST", "solver_version": "V3.6", "rule_version": "unit-test",
        # 要测的是 AUTO_PLAN_EXISTS 这一条，别让锚点校验先把它挡住。
        "anchor_policy": "legacy",
    })
    assert again.status_code == 409
    err = _err(again)
    assert err["code"] == "AUTO_PLAN_EXISTS"
    assert err["existing_plan_id"] == auto["id"]


def test_error_cannot_edit_archived_plan_is_structured(app_env):
    packages = [_cargo("A")]
    auto = _create(app_env, "1r-err-archived", _snapshot(), packages)
    archived = app_env.post(f"{BASE}/plans/{auto['id']}/archive",
                            json={"operator": "qa"}).json()["data"]
    assert archived["state"] == "ARCHIVED_PLAN"

    resp = app_env.post(f"{BASE}/plans/{archived['id']}/draft", json={
        "snapshot": archived["snapshot"], "expected_plan_hash": archived["plan_hash"],
        "operator": "qa",
    })
    assert resp.status_code == 409
    err = _err(resp)
    assert err["code"] == "CANNOT_EDIT_ARCHIVED_PLAN"
    assert err["state"] == "ARCHIVED_PLAN"


def test_error_confirm_requires_validated_is_structured(app_env):
    packages = [_cargo("A")]
    auto = _create(app_env, "1r-err-confirm-state", _snapshot(), packages)
    resp = app_env.post(f"{BASE}/plans/{auto['id']}/confirm", json={"operator": "qa"})
    assert resp.status_code == 409
    err = _err(resp)
    assert err["code"] == "CONFIRM_REQUIRES_VALIDATED"
    assert err["current_state"] == "AUTO_PLAN"
    assert err["required_state"] == "VALIDATED_PLAN"


def test_error_confirm_requires_operator_is_structured(app_env):
    packages = [_cargo("A")]
    auto = _create(app_env, "1r-err-confirm-operator", _snapshot(), packages)
    validated = app_env.post(f"{BASE}/plans/{auto['id']}/validate",
                             json={"operator": "qa"}).json()["data"]
    resp = app_env.post(f"{BASE}/plans/{validated['id']}/confirm", json={})
    assert resp.status_code == 422
    err = _err(resp)
    assert err["code"] == "CONFIRM_REQUIRES_OPERATOR"


def test_error_no_redo_target_is_structured(app_env):
    packages = [_cargo("A")]
    auto = _create(app_env, "1r-err-redo", _snapshot(), packages)
    resp = app_env.post(f"{BASE}/plans/{auto['id']}/redo", json={"operator": "qa"})
    assert resp.status_code == 409
    err = _err(resp)
    assert err["code"] == "NO_REDO_TARGET"
    assert err["op"] == "AUTO"


def test_error_no_parent_to_undo_is_structured(app_env):
    packages = [_cargo("A")]
    auto = _create(app_env, "1r-err-undo-root", _snapshot(), packages)
    resp = app_env.post(f"{BASE}/plans/{auto['id']}/undo", json={"operator": "qa"})
    assert resp.status_code == 409
    err = _err(resp)
    assert err["code"] == "NO_PARENT_TO_UNDO"
    assert err["state"] == "AUTO_PLAN"


def test_error_placement_rejection_carries_codes_and_writes_nothing(app_env):
    packages = [_cargo("A"), _cargo("B")]
    auto = _create(app_env, "1r-err-reject", _snapshot(), packages)
    first = _confirm(app_env, auto["id"], auto["plan_hash"], "A",
                     operation_id="op-1r-reject-1").json()["data"]
    bad = _confirm(app_env, first["id"], first["plan_hash"], "B",
                   operation_id="op-1r-reject-2")
    assert bad.status_code == 422
    err = _err(bad)
    assert err["code"] == "PLACEMENT_REJECTED"
    assert "OVERLAP" in err["hard_error_codes"]
    # 零写入
    head = app_env.get(f"{BASE}/plans/{first['id']}").json()["data"]
    assert head["plan_hash"] == first["plan_hash"]


def test_error_missing_dimension_is_structured(app_env):
    """V3.7：缺三维的货物在「建计划」阶段就被质量门禁拦下（见下一条测试），
    所以这里要验证的是**另一层**：服务端在 confirm 时对落位目标的独立校验。

    构造方式是真实可达的——求解输入不声明任何包（质量门禁只看 ``packages``，
    空列表判 READY），而快照自带一个缺三维的货物主数据。这正是「快照来自
    别处、浏览器没有重新提交货物清单」的情形，落位必须被服务端自己拒绝。
    """
    packages = [{"cargo_id": "A", "cargo_name": "缺尺寸货物",
                 "length_mm": None, "width_mm": None, "height_mm": None,
                 "gross_weight_kg": 10.0, "package_count": 1}]
    snapshot = _snapshot(packages=packages, unplaced=["A"])
    snapshot["cargo_packages"] = packages
    auto = _create(app_env, "1r-err-nodim", snapshot, [])
    resp = _confirm(app_env, auto["id"], auto["plan_hash"], "A",
                    operation_id="op-1r-nodim")
    assert resp.status_code == 422
    err = _err(resp)
    assert err["code"] == "CARGO_MISSING_DIMENSION"


def test_the_quality_gate_refuses_a_missing_dimension_before_the_plan_exists(app_env):
    """V3.7 质量门禁：缺三维的货物根本进不了方案。

    与上一条不重复：上一条守的是 confirm 的纵深校验，这一条守的是入口。
    前者即便入口放行也仍然有效，两者缺一都不算覆盖。
    """
    packages = [{"cargo_id": "A", "cargo_name": "缺尺寸货物",
                 "length_mm": None, "width_mm": None, "height_mm": None,
                 "gross_weight_kg": 10.0, "package_count": 1}]
    resp = app_env.post(f"{BASE}/plans", json={
        "case_key": "1r-gate-nodim", "snapshot": _snapshot(packages=packages, unplaced=["A"]),
        "packages": packages, "algorithm": "UNIT_TEST", "solver_version": "V3.6",
        "rule_version": "unit-test", "container_version": "container_specs.py:_PROFILES",
        # Hand-built input with no parse behind it: take the legacy path so the
        # gate — not the anchor — is what this test measures.
        "anchor_policy": "legacy",
    })
    assert resp.status_code == 422, resp.text
    err = _err(resp)
    assert err["code"] == "QUALITY_GATE_BLOCKED"
    assert err["verdict"] == "BLOCKED"
    assert err["blocking"][0]["codes"] == ["MISSING_DIMENSION"]


def test_error_cargo_not_in_plan_is_structured(app_env):
    packages = [_cargo("A")]
    auto = _create(app_env, "1r-err-notinplan", _snapshot(packages=packages, unplaced=["A"]),
                   packages)
    resp = _confirm(app_env, auto["id"], auto["plan_hash"], "ZZZ",
                    operation_id="op-1r-notinplan")
    assert resp.status_code == 422
    err = _err(resp)
    assert err["code"] == "CARGO_NOT_IN_PLAN"


def test_error_archived_plan_rejects_placement(app_env):
    packages = [_cargo("A")]
    auto = _create(app_env, "1r-err-place-archived", _snapshot(), packages)
    archived = app_env.post(f"{BASE}/plans/{auto['id']}/archive",
                            json={"operator": "qa"}).json()["data"]
    resp = _confirm(app_env, archived["id"], archived["plan_hash"], "A",
                    operation_id="op-1r-place-archived")
    assert resp.status_code == 409
    err = _err(resp)
    assert err["code"] == "PLAN_ARCHIVED"


# ---------------------------------------------------------------------------
# A3: 六类拒绝场景（缺尺寸 / 非法方向 / 不属于本 Plan / 超边界 / 重叠 / 状态冲突）
# ---------------------------------------------------------------------------

def test_error_stale_hash_is_structured_with_current_hash(app_env):
    """过期 Hash：拒绝，并把当前权威 Hash 回给前端用于刷新。"""
    packages = [_cargo("A")]
    auto = _create(app_env, "1r-a3-stale", _snapshot(), packages)
    resp = _confirm(app_env, auto["id"], "f" * 64, "A", operation_id="op-a3-stale")
    assert resp.status_code == 409
    err = _err(resp)
    assert err["code"] == "PLAN_HASH_STALE"
    assert err["current_plan_hash"] == auto["plan_hash"]


def test_error_orientation_not_allowed_is_structured(app_env):
    """禁止方向：货物声明不可旋转时，rotated=True 必须被拒。"""
    packages = [_cargo("A", rotate=False)]
    auto = _create(app_env, "1r-a3-orient",
                   _snapshot(packages=packages, unplaced=["A"]), packages)
    resp = _confirm(app_env, auto["id"], auto["plan_hash"], "A",
                    rotated=True, operation_id="op-a3-orient")
    assert resp.status_code == 422
    err = _err(resp)
    assert err["code"] == "ORIENTATION_NOT_ALLOWED"
    # 零写入
    head = app_env.get(f"{BASE}/plans/{auto['id']}").json()["data"]
    assert head["plan_hash"] == auto["plan_hash"]


def test_error_out_of_container_is_rejected_by_validator(app_env):
    """超柜边界：Validator 必须硬拦，且不写入任何版本。"""
    packages = [_cargo("A")]
    auto = _create(app_env, "1r-a3-bounds",
                   _snapshot(packages=packages, unplaced=["A"]), packages)
    # 20GP 内长 5850mm；放在 x=9000 已完全在柜外。
    resp = _confirm(app_env, auto["id"], auto["plan_hash"], "A",
                    x=9000, y=0, z=0, operation_id="op-a3-bounds")
    assert resp.status_code == 422, resp.text
    err = _err(resp)
    assert err["code"] == "PLACEMENT_REJECTED"
    assert err["hard_error_codes"], "超柜边界必须产生硬性错误码"
    head = app_env.get(f"{BASE}/plans/{auto['id']}").json()["data"]
    assert head["plan_hash"] == auto["plan_hash"], "被拒后不得产生新版本"


# ---------------------------------------------------------------------------
# Phase 6 (delivered early, because it is the only reachable success path):
# atomic MOVE — same bin and cross-bin
# ---------------------------------------------------------------------------

def _two_bin_snapshot(packages, coords_per_bin):
    return {
        "cargo_count": len(packages),
        "per_bin": [
            {"slot": i, "code": "20GP", "coords": coords or [],
             "unplaced": [p["cargo_id"] for p in packages
                          if p["cargo_id"] not in {c["cargo_id"] for c in (coords or [])}],
             "placed": len(coords or [])}
            for i, coords in enumerate(coords_per_bin)
        ],
        "rule_snapshot": {"profile_id": "generic", "version": "unit-test", "profile": None},
    }


def _coord(pkg, x, y, z):
    return {"cargo_id": pkg["cargo_id"], "x": x, "y": y, "z": z,
            "length_mm": pkg["length_mm"], "width_mm": pkg["width_mm"],
            "height_mm": pkg["height_mm"], "rotated": False, "tier": 0,
            "support_below": [], "mass_kg": pkg["gross_weight_kg"],
            "mass_basis": "unlabelled"}


def _create_two_bins(client, case_key, packages, coords_per_bin):
    snap = _two_bin_snapshot(packages, coords_per_bin)
    resp = client.post(f"{BASE}/plans", json={
        "case_key": case_key, "snapshot": snap, "packages": packages,
        "algorithm": "UNIT_TEST", "solver_version": "V3.6", "rule_version": "unit-test",
        "anchor_policy": "legacy",
    })
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]


def test_move_across_bins_is_atomic_and_appends_move_version(app_env):
    """跨柜移动：一次快照编辑，货物不会同时存在两柜或凭空消失。"""
    # 2800×2300：一个 20GP 沿 X 只放得下 2 件，柜 2 留 1 个空位。
    packages = [_cargo("M1", l=2800, w=2300, h=2200),
                _cargo("M2", l=2800, w=2300, h=2200),
                _cargo("M3", l=2800, w=2300, h=2200)]
    auto = _create_two_bins(app_env, "1r-move-cross", packages,
                            [[_coord(packages[0], 0, 0, 0), _coord(packages[1], 2800, 0, 0)],
                             []])
    assert [c["cargo_id"] for c in auto["snapshot"]["per_bin"][0]["coords"]] == ["M1", "M2"]

    resp = app_env.post(f"{BASE}/plans/{auto['id']}/placements/move", json={
        "operation_id": "op-1r-move-cross-1", "expected_plan_hash": auto["plan_hash"],
        "cargo_id": "M2", "from_slot": 0, "to_slot": 1, "x": 0, "y": 0, "z": 0,
        "rotated": False, "operator": "qa",
    })
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["op"] == "MOVE"
    assert data["state"] == "DRAFT_PLAN"
    bins = data["snapshot"]["per_bin"]
    assert [c["cargo_id"] for c in bins[0]["coords"]] == ["M1"]
    assert [c["cargo_id"] for c in bins[1]["coords"]] == ["M2"]
    # 全局唯一：每件货物只出现一次
    placed = [c["cargo_id"] for b in bins for c in b["coords"]]
    assert sorted(placed) == ["M1", "M2"]
    assert data["from_slot"] == 0 and data["to_slot"] == 1


def test_move_rejected_leaves_plan_untouched(app_env):
    """非法移动必须零写入：不产生"货物消失"的版本。"""
    packages = [_cargo("N1", l=2800, w=2300, h=2200),
                _cargo("N2", l=2800, w=2300, h=2200),
                _cargo("N3", l=2800, w=2300, h=2200)]
    auto = _create_two_bins(app_env, "1r-move-reject", packages,
                            [[_coord(packages[0], 0, 0, 0)], []])
    # 柜 0 已占 0-2800，把 N1 移到 x=500 会与自身旧位无关但与柜体无关…用超边界更明确。
    resp = app_env.post(f"{BASE}/plans/{auto['id']}/placements/move", json={
        "operation_id": "op-1r-move-bad", "expected_plan_hash": auto["plan_hash"],
        "cargo_id": "N1", "from_slot": 0, "to_slot": 0, "x": 9000, "y": 0, "z": 0,
        "rotated": False, "operator": "qa",
    })
    assert resp.status_code == 422, resp.text
    err = _err(resp)
    assert err["code"] == "PLACEMENT_REJECTED"
    head = app_env.get(f"{BASE}/plans/{auto['id']}").json()["data"]
    assert head["plan_hash"] == auto["plan_hash"], "被拒后不得产生新版本"
    assert [c["cargo_id"] for c in head["snapshot"]["per_bin"][0]["coords"]] == ["N1"]


def test_move_requires_placed_cargo(app_env):
    packages = [_cargo("P1")]
    auto = _create(app_env, "1r-move-unplaced", _snapshot(packages=packages, unplaced=["P1"]),
                   packages)
    resp = app_env.post(f"{BASE}/plans/{auto['id']}/placements/move", json={
        "operation_id": "op-1r-move-unplaced", "expected_plan_hash": auto["plan_hash"],
        "cargo_id": "P1", "to_slot": 0, "x": 0, "y": 0, "z": 0, "rotated": False,
    })
    assert resp.status_code == 409
    assert _err(resp)["code"] == "CARGO_NOT_PLACED"


def test_preview_writes_nothing_and_reports_legal(app_env):
    """预览接口：返回真实 verdict，且绝不追加版本。"""
    packages = [_cargo("Q1")]
    auto = _create(app_env, "1r-preview", _snapshot(packages=packages, unplaced=["Q1"]), packages)
    before = app_env.get(f"{BASE}/history",
                         params={"case_key": "1r-preview"}).json()["data"]["version_count"]
    resp = app_env.post(f"{BASE}/plans/{auto['id']}/placements/preview", json={
        "cargo_id": "Q1", "slot": 0, "x": 0, "y": 0, "z": 0, "rotated": False,
        "expected_plan_hash": auto["plan_hash"],
    })
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["legal"] is True
    assert data["written"] is False
    assert data["verdict"]["validation_source"] == "SERVER_VALIDATOR"
    after = app_env.get(f"{BASE}/history",
                        params={"case_key": "1r-preview"}).json()["data"]["version_count"]
    assert after == before, "预览不得产生新版本"


def test_preview_flags_illegal_pose_without_writing(app_env):
    packages = [_cargo("R1")]
    auto = _create(app_env, "1r-preview-bad", _snapshot(packages=packages, unplaced=["R1"]),
                   packages)
    resp = app_env.post(f"{BASE}/plans/{auto['id']}/placements/preview", json={
        "cargo_id": "R1", "slot": 0, "x": 9000, "y": 0, "z": 0, "rotated": False,
    })
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["legal"] is False
    assert data["verdict"]["hard_error_codes"]
    assert data["written"] is False
