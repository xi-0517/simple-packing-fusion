"""V3.7 HOTFIX — 空柜人工装柜方案的契约。

这份测试守的是「人工装柜能不能真的开始、能不能真的撤销」，不是界面好不好看。

三个必须钉住的事实：

  1. 空柜方案不是 AUTO_PLAN，也不占用自动方案的历史链；
  2. 物理安全（越界/重叠/悬空/超载）在人工模式下**一律零写入**；
  3. 客户规则在逐件放置的中间态可以显式降级为 CONDITIONAL，
     但降级必须是请求方显式声明、必须写进版本、且最终 confirm 不放宽。
"""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SAMPLE = ROOT / "samples" / "v37" / "gate1r_move_sample.xlsx"
#: 真实单据：80 件、带客户类别规则（ZY/XY…），用来验证「客户规则在逐件
#: 放置时必然先违规」这条边界。小样本里类别规则不生效，跳过就等于没测。
REAL = ROOT / "samples" / "PL-示例贸易-2026029(2).xlsx"

PARSE = "/api/v1/loading/simple-packing/parse"
MANUAL = "/api/v1/loading/simple-packing/v351/manual-plans"
PLANS = "/api/v1/loading/simple-packing/v351/plans"


def _op() -> str:
    return uuid.uuid4().hex


def _parse(client, sample=None) -> dict:
    path = sample or SAMPLE
    data = path.read_bytes()
    resp = client.post(PARSE, files={"file": (path.name, data,
                                             "application/vnd.openxmlformats-"
                                             "officedocument.spreadsheetml.sheet")})
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]


def _manual(client, parsed, *, slots=None, profile_id="generic", case_key=None):
    return client.post(MANUAL, json={
        "case_key": case_key or f"V37:MANUAL:{uuid.uuid4().hex[:8]}",
        "parse_session_id": parsed["parse_session_id"],
        "slots": slots or [{"code": "20GP"}],
        "profile_id": profile_id,
    })


def _confirm(client, plan_id, *, cargo_id, slot=0, x=0, y=0, z=0,
             rotated=False, allow_conditional=False, plan_hash=None):
    return client.post(f"{PLANS}/{plan_id}/placements/confirm", json={
        "operation_id": _op(),
        "expected_plan_hash": plan_hash,
        "cargo_id": cargo_id,
        "slot": slot, "x": x, "y": y, "z": z, "rotated": rotated,
        "allow_conditional": allow_conditional,
    })


def _placeable(packages):
    return [p for p in packages
            if p.get("length_mm") and p.get("width_mm") and p.get("height_mm")]


# ---------------------------------------------------------------------------
# 1. 空柜方案本身
# ---------------------------------------------------------------------------

def test_a_manual_plan_starts_empty_with_every_package_unplaced(app_env):
    client = app_env
    parsed = _parse(client)
    resp = _manual(client, parsed)
    assert resp.status_code == 200, resp.text
    row = resp.json()["data"]

    assert row["state"] == "DRAFT_PLAN"
    assert row["op"] == "MANUAL_INIT"
    assert row["note"] and "人工装柜" in row["note"]

    manual = row["manual"]
    assert manual["mode"] == "MANUAL"
    summary = manual["summary"]
    assert summary["placed_packages"] == 0
    assert summary["unplaced_count"] == len(parsed["packages"])
    assert summary["slot_count"] == 1
    # 空柜方案不是求解结果：不能带任何坐标
    snapshot = row["snapshot"]
    assert all(not b.get("coords") for b in snapshot["per_bin"])


def test_b_manual_plan_does_not_touch_the_auto_case_chain(app_env):
    """人工方案用独立 case_key，自动方案的历史不受影响。"""
    client = app_env
    parsed = _parse(client)
    base = f"V37:ISO:{uuid.uuid4().hex[:8]}"
    auto = client.post(PLANS, json={
        "case_key": base,
        "snapshot": {"per_bin": [{"slot": 0, "coords": []}]},
        "packages": parsed["packages"],
        "slots": [{"code": "20GP"}],
        "parse_session_id": parsed["parse_session_id"],
    })
    assert auto.status_code == 200, auto.text
    manual = _manual(client, parsed, case_key=base)
    assert manual.status_code == 200, manual.text
    assert manual.json()["data"]["case_key"].endswith("|MANUAL")
    assert manual.json()["data"]["case_key"] != base

    # 再建一次空柜方案不会撞 AUTO_PLAN_EXISTS（人工方案不是单例）
    again = _manual(client, parsed, case_key=base)
    assert again.status_code == 200, again.text
    assert again.json()["data"]["revision"] > manual.json()["data"]["revision"]


def test_c_manual_plan_refuses_an_unknown_container(app_env):
    client = app_env
    parsed = _parse(client)
    resp = _manual(client, parsed, slots=[{"code": "99XX"}])
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "MANUAL_PLAN_INVALID"


def test_d_manual_plan_requires_a_recorded_parse(app_env):
    client = app_env
    resp = client.post(MANUAL, json={
        "case_key": "V37:MANUAL:NOSESSION",
        "parse_session_id": "0" * 32,
        "slots": [{"code": "20GP"}],
    })
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "PARSE_SESSION_NOT_FOUND"


# ---------------------------------------------------------------------------
# 2. 第一次 PLACE：这是人工装柜的入口，必须真的能落
# ---------------------------------------------------------------------------

def test_e_the_first_placement_lands_and_returns_a_new_version(app_env):
    client = app_env
    parsed = _parse(client)
    created = _manual(client, parsed).json()["data"]
    pkg = _placeable(parsed["packages"])[0]

    resp = _confirm(client, created["id"], cargo_id=pkg["package_id"],
                    plan_hash=created["plan_hash"], allow_conditional=True)
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["parent_id"] == created["id"]
    assert data["op"] == "PLACE"
    assert data["placement"]["cargo_id"] == pkg["package_id"]
    assert data["placement"]["x"] == 0 and data["placement"]["z"] == 0
    # 支撑关系由服务端从几何推导，不是客户端给的
    assert data["placement"]["support_below"] == []
    assert data["placement"]["tier"] == 0


def test_f_a_physical_violation_is_never_written_even_when_conditional(app_env):
    """物理安全不可协商：越界/重叠在 allow_conditional 下仍然零写入。"""
    client = app_env
    parsed = _parse(client)
    created = _manual(client, parsed).json()["data"]
    pkg = _placeable(parsed["packages"])[0]

    # 远超柜长的 X 一定越界
    resp = _confirm(client, created["id"], cargo_id=pkg["package_id"],
                    x=99999, plan_hash=created["plan_hash"], allow_conditional=True)
    assert resp.status_code == 422, resp.text
    detail = resp.json()["error"]
    assert detail["code"] == "PLACEMENT_REJECTED"
    assert detail["hard_error_codes"], "越界必须报 HARD 码"

    # 零写入：方案仍是空柜，revision 不变
    plan = client.get(f"{PLANS}/{created['id']}").json()["data"]
    assert plan["plan_hash"] == created["plan_hash"]
    assert plan["revision"] == created["revision"]


def test_g_overlap_with_an_existing_cargo_is_refused(app_env):
    client = app_env
    parsed = _parse(client)
    created = _manual(client, parsed).json()["data"]
    placed = _placeable(parsed["packages"])[:2]
    first = _confirm(client, created["id"], cargo_id=placed[0]["package_id"],
                     plan_hash=created["plan_hash"], allow_conditional=True)
    assert first.status_code == 200, first.text
    after = first.json()["data"]

    second = _confirm(client, after["id"], cargo_id=placed[1]["package_id"],
                      x=0, y=0, z=0, plan_hash=after["plan_hash"],
                      allow_conditional=True)
    assert second.status_code == 422, second.text
    assert "OVERLAP" in second.json()["error"]["hard_error_codes"]


def test_h_stacking_on_a_top_face_derives_support(app_env):
    """放在已有货物正上方：支撑与层号由服务端算，不是客户端声明。"""
    client = app_env
    parsed = _parse(client)
    created = _manual(client, parsed).json()["data"]
    placed = _placeable(parsed["packages"])
    if len(placed) < 2:
        pytest.skip("样本不足两件可落位货物")
    bottom = placed[0]
    first = _confirm(client, created["id"], cargo_id=bottom["package_id"],
                     plan_hash=created["plan_hash"], allow_conditional=True)
    assert first.status_code == 200, first.text
    after = first.json()["data"]

    # 找一件底面放得下的货放到它顶上
    top = None
    for cand in placed[1:]:
        if (cand["length_mm"] <= bottom["length_mm"]
                and cand["width_mm"] <= bottom["width_mm"]):
            top = cand
            break
    if top is None:
        pytest.skip("样本中没有能放到第一件顶上的货物")

    resp = _confirm(client, after["id"], cargo_id=top["package_id"],
                    z=bottom["height_mm"], plan_hash=after["plan_hash"],
                    allow_conditional=True)
    if resp.status_code != 200:
        # 承压/质量倒挂被拒也是合法结论，但必须是结构化拒绝而不是崩溃
        assert resp.json()["error"]["code"] in ("PLACEMENT_REJECTED",), resp.text
        return
    coord = resp.json()["data"]["placement"]
    assert coord["support_below"] == [bottom["package_id"]]
    assert coord["tier"] == 1


def test_i_a_customer_rule_violation_needs_an_explicit_opt_in(app_env):
    """客户规则违规：默认拒绝；显式声明后写入但标 CONDITIONAL。

    这条钉的是「不得为了让结果好看偷偷放宽」：默认行为不变，
    放宽必须由请求方写明，并且写进版本的验证结论。

    用真实单据（示例 DEMO2026001，80 件、ZY 类别 min_layers=2）：第一件单独
    落地必然凑不出第二层，所以这正是人工装柜真正会遇到的那个冲突。
    """
    if not REAL.exists():
        pytest.skip("真实样本不存在")
    client = app_env
    parsed = _parse(client, REAL)
    created = _manual(client, parsed, profile_id="sample").json()["data"]
    target = next((p for p in _placeable(parsed["packages"])
                   if str(p["package_id"]).startswith("ZY")), None)
    if target is None:
        pytest.skip("真实样本没有 ZY 类别货物")

    strict = _confirm(client, created["id"], cargo_id=target["package_id"],
                      plan_hash=created["plan_hash"], allow_conditional=False)
    assert strict.status_code == 422, strict.text
    assert strict.json()["error"]["customer_error_codes"], "最少层数必须报 customer 码"

    relaxed = _confirm(client, created["id"], cargo_id=target["package_id"],
                       plan_hash=created["plan_hash"], allow_conditional=True)
    assert relaxed.status_code == 200, relaxed.text
    data = relaxed.json()["data"]
    assert data["conditional"] is True
    assert data["pending_customer_codes"]
    assert data["verdict"]["status"] == "CONDITIONAL"
    # 条件性版本绝不能被当成可交付
    assert data["delivery_eligible"] is False
    assert "条件性" in (data["note"] or "")


def test_i2_a_conditional_placement_still_cannot_become_delivery_ready(app_env):
    """即使全部货物都用条件性方式放入，confirm 也不得出「可交付」。"""
    if not REAL.exists():
        pytest.skip("真实样本不存在")
    client = app_env
    parsed = _parse(client, REAL)
    created = _manual(client, parsed, profile_id="sample").json()["data"]
    target = next((p for p in _placeable(parsed["packages"])
                   if str(p["package_id"]).startswith("ZY")), None)
    if target is None:
        pytest.skip("真实样本没有 ZY 类别货物")
    placed = _confirm(client, created["id"], cargo_id=target["package_id"],
                      plan_hash=created["plan_hash"], allow_conditional=True)
    assert placed.status_code == 200, placed.text
    row = placed.json()["data"]

    confirmed = client.post(f"{PLANS}/{row['id']}/confirm", json={})
    # 有未装件 / 客户规则未满足时，confirm 必须拒绝或退回 VALIDATED 而非可交付
    if confirmed.status_code == 200:
        payload = confirmed.json()["data"]
        assert payload["delivery_eligible"] is False
        assert (payload.get("validation") or {}).get("status") != "FEASIBLE"
    else:
        assert confirmed.status_code in (409, 422), confirmed.text


# ---------------------------------------------------------------------------
# 3. MOVE / UNPLACE / UNDO / REDO
# ---------------------------------------------------------------------------

def test_j_move_is_one_atomic_edit(app_env):
    client = app_env
    parsed = _parse(client)
    created = _manual(client, parsed).json()["data"]
    pkg = _placeable(parsed["packages"])[0]
    first = _confirm(client, created["id"], cargo_id=pkg["package_id"],
                     plan_hash=created["plan_hash"], allow_conditional=True)
    assert first.status_code == 200, first.text
    after = first.json()["data"]

    moved = client.post(f"{PLANS}/{after['id']}/placements/move", json={
        "operation_id": _op(), "expected_plan_hash": after["plan_hash"],
        "cargo_id": pkg["package_id"], "from_slot": 0, "to_slot": 0,
        "x": 300, "y": 0, "z": 0, "allow_conditional": True,
    })
    assert moved.status_code == 200, moved.text
    data = moved.json()["data"]
    assert data["op"] == "MOVE"
    assert data["placement"]["x"] == 300 and data["placement"]["y"] == 0
    # 移动是一步：旧位置不存在，新位置存在，总数不变
    coords = [c for b in data["snapshot"]["per_bin"] for c in (b.get("coords") or [])]
    assert len(coords) == 1
    assert coords[0]["cargo_id"] == pkg["package_id"]


def test_k_unplace_returns_the_cargo_to_the_shared_pool(app_env):
    client = app_env
    parsed = _parse(client)
    created = _manual(client, parsed).json()["data"]
    pkg = _placeable(parsed["packages"])[0]
    first = _confirm(client, created["id"], cargo_id=pkg["package_id"],
                     plan_hash=created["plan_hash"], allow_conditional=True)
    assert first.status_code == 200, first.text
    after = first.json()["data"]

    resp = client.post(f"{PLANS}/{after['id']}/placements/unplace", json={
        "operation_id": _op(), "expected_plan_hash": after["plan_hash"],
        "cargo_id": pkg["package_id"],
    })
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["op"] == "UNPLACE"
    assert data["summary"]["placed_packages"] == 0
    # 未装池是全方案共享的：每个柜位都能看见它
    for bin_row in data["snapshot"]["per_bin"]:
        assert pkg["package_id"] in bin_row["unplaced"]
    assert pkg["package_id"] in data["snapshot"]["unplaced"]


def test_l_undo_and_redo_walk_the_manual_chain(app_env):
    client = app_env
    parsed = _parse(client)
    created = _manual(client, parsed).json()["data"]
    pkg = _placeable(parsed["packages"])[0]
    placed = _confirm(client, created["id"], cargo_id=pkg["package_id"],
                      plan_hash=created["plan_hash"], allow_conditional=True)
    assert placed.status_code == 200, placed.text
    placed_row = placed.json()["data"]
    placed_hash = placed_row["plan_hash"]

    undone = client.post(f"{PLANS}/{placed_row['id']}/undo", json={})
    assert undone.status_code == 200, undone.text
    undone_row = undone.json()["data"]
    assert undone_row["op"] == "UNDO"
    assert undone_row["summary"]["placed_packages"] == 0
    assert undone_row["plan_hash"] != placed_hash

    redone = client.post(f"{PLANS}/{undone_row['id']}/redo", json={})
    assert redone.status_code == 200, redone.text
    redone_row = redone.json()["data"]
    assert redone_row["op"] == "REDO"
    assert redone_row["summary"]["placed_packages"] == 1
    assert redone_row["plan_hash"] == placed_hash


def test_m_the_same_operation_id_replays_instead_of_appending(app_env):
    client = app_env
    parsed = _parse(client)
    created = _manual(client, parsed).json()["data"]
    pkg = _placeable(parsed["packages"])[0]
    op = _op()
    body = {"operation_id": op, "expected_plan_hash": created["plan_hash"],
            "cargo_id": pkg["package_id"], "slot": 0, "x": 0, "y": 0, "z": 0,
            "allow_conditional": True}
    first = client.post(f"{PLANS}/{created['id']}/placements/confirm", json=body)
    assert first.status_code == 200, first.text
    again = client.post(f"{PLANS}/{created['id']}/placements/confirm", json=body)
    assert again.status_code == 200, again.text
    assert again.json()["data"]["id"] == first.json()["data"]["id"]
    assert again.json()["data"]["revision"] == first.json()["data"]["revision"]


def test_n_a_stale_plan_hash_is_refused(app_env):
    client = app_env
    parsed = _parse(client)
    created = _manual(client, parsed).json()["data"]
    pkg = _placeable(parsed["packages"])[0]
    resp = _confirm(client, created["id"], cargo_id=pkg["package_id"],
                    plan_hash="0" * 64, allow_conditional=True)
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "PLAN_HASH_STALE"


def test_o_preview_never_writes(app_env):
    client = app_env
    parsed = _parse(client)
    created = _manual(client, parsed).json()["data"]
    pkg = _placeable(parsed["packages"])[0]
    resp = client.post(f"{PLANS}/{created['id']}/placements/preview", json={
        "cargo_id": pkg["package_id"], "slot": 0, "x": 0, "y": 0, "z": 0,
        "expected_plan_hash": created["plan_hash"]})
    assert resp.status_code == 200, resp.text
    assert resp.json()["data"]["written"] is False
    plan = client.get(f"{PLANS}/{created['id']}").json()["data"]
    assert plan["revision"] == created["revision"]


def test_p_a_package_without_dimensions_can_never_be_placed(app_env):
    """缺三维的货留在清单里，但落位必须被结构化拒绝。"""
    client = app_env
    parsed = _parse(client)
    blocked = [p for p in parsed["packages"]
               if not (p.get("length_mm") and p.get("width_mm") and p.get("height_mm"))]
    if not blocked:
        pytest.skip("样本没有缺尺寸的货物")
    created = _manual(client, parsed).json()["data"]
    resp = _confirm(client, created["id"], cargo_id=blocked[0]["package_id"],
                    plan_hash=created["plan_hash"], allow_conditional=True)
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "CARGO_MISSING_DIMENSION"
