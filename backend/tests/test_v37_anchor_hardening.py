"""V3.7 R2 §2 — 求解数据锚点的安全加固。

这一份守的是「数据从哪来」这件事本身，不是求解结果对不对。

上一版的两个洞（本轮被关掉）：

  1. 不带 ``parse_session_id`` 的请求返回 200，只是标一句 ``anchored=false``。
     等于默认放行所有未锚定请求——标注不会阻止任何人把它当成可信数据。
  2. ``edited_after_parse=true`` 由浏览器自己声明，服务端照单全收。
     一个布尔值不是授权：它既不记录改了什么，也不记录谁改的、为什么改。

现在的规则：

  * 缺省 ``anchor_policy="require"``：没有会话就没有正式求解，也没有正式 Plan。
  * 旧客户端必须显式写 ``anchor_policy="legacy"``，且结果上明确标为未锚定。
  * 改数据只能走 ``POST …/parse-sessions/{id}/amendments``，服务端留痕并重算摘要。
  * 摘要覆盖所有影响几何与装载的字段（旋转、可堆叠、易碎、层数、顶载、件数依据）。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SAMPLE = ROOT / "samples" / "v37" / "gate1r_move_sample.xlsx"
PARSE = "/api/v1/loading/simple-packing/parse"
SOLVE = "/api/v1/loading/simple-packing/solve"
PLANS = "/api/v1/loading/simple-packing/v351/plans"


def _parse(client) -> dict:
    data = SAMPLE.read_bytes()
    resp = client.post(PARSE, files={"file": (SAMPLE.name, data,
                                             "application/vnd.openxmlformats-"
                                             "officedocument.spreadsheetml.sheet")})
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]


def _amend(client, session_id: str, **body):
    return client.post(f"/api/v1/loading/simple-packing/v351/parse-sessions/"
                       f"{session_id}/amendments", json=body)


def _solve(client, packages, **extra):
    payload = {"packages": packages, "container_code": "20GP", "container_count": 2}
    payload.update(extra)
    return client.post(SOLVE, json=payload)


def _plan(client, parsed, **extra):
    payload = {
        "case_key": "V37:ANCHOR-HARDEN",
        "snapshot": {"per_bin": [{"slot": 0, "coords": []}]},
        "packages": parsed["packages"],
        "slots": [{"code": "20GP"}, {"code": "20GP"}],
    }
    payload.update(extra)
    return client.post(PLANS, json=payload)


# --------------------------------------------------------------------------
# 1. 正常数据提交通过
# --------------------------------------------------------------------------
def test_the_honest_path_still_works(app_env):
    parsed = _parse(app_env)
    resp = _solve(app_env, parsed["packages"],
                  parse_session_id=parsed["parse_session_id"])
    assert resp.status_code == 200, resp.text
    anchor = resp.json()["data"]["solve_anchor"]
    assert anchor["verified"] is True
    assert anchor["amendment_count"] == 0
    assert anchor["edited_after_parse"] is False


# --------------------------------------------------------------------------
# 2. 新流程缺会话 → 拒绝
# --------------------------------------------------------------------------
def test_a_solve_without_a_session_is_refused_not_merely_labelled(app_env):
    parsed = _parse(app_env)
    resp = _solve(app_env, parsed["packages"])
    assert resp.status_code == 422, resp.text
    assert resp.json()["error"]["code"] == "PARSE_SESSION_REQUIRED"


def test_an_authoritative_plan_without_a_session_is_refused(app_env):
    parsed = _parse(app_env)
    resp = _plan(app_env, parsed)
    assert resp.status_code == 422, resp.text
    assert resp.json()["error"]["code"] == "PARSE_SESSION_REQUIRED"
    # 零写入：没有任何版本被创建
    hist = app_env.get("/api/v1/loading/simple-packing/v351/history",
                       params={"case_key": "V37:ANCHOR-HARDEN"}).json()["data"]
    assert hist["versions"] == []


def test_legacy_must_be_declared_and_is_marked_unanchored(app_env):
    parsed = _parse(app_env)
    resp = _solve(app_env, parsed["packages"], anchor_policy="legacy")
    assert resp.status_code == 200, resp.text
    anchor = resp.json()["data"]["solve_anchor"]
    assert anchor["anchored"] is False
    assert anchor["verified"] is False
    assert anchor["reason"] == "LEGACY_CLIENT_DECLARED"


# --------------------------------------------------------------------------
# 3. 未登记直接改字段 → 拒绝
# --------------------------------------------------------------------------
@pytest.mark.parametrize("field,delta", [
    ("pieces", 1.0),
    ("length_mm", 10.0),
    ("weight_kg", 50.0),
])
def test_an_unrecorded_change_is_refused(app_env, field, delta):
    parsed = _parse(app_env)
    tampered = [dict(p) for p in parsed["packages"]]
    tampered[0][field] = float(tampered[0][field]) + delta
    resp = _solve(app_env, tampered, parse_session_id=parsed["parse_session_id"])
    assert resp.status_code == 409, resp.text
    error = resp.json()["error"]
    assert error["code"] == "PARSE_DIGEST_MISMATCH"
    assert error["amendment_count"] == 0
    assert field in error["differences"][0]["fields"]


# --------------------------------------------------------------------------
# 4. 仅设置 edited_after_parse=true 不能绕过
# --------------------------------------------------------------------------
def test_a_client_flag_alone_does_not_authorise_an_edit(app_env):
    """这是上一版的洞：浏览器说「我改过了」就放行。现在不行。"""
    parsed = _parse(app_env)
    tampered = [dict(p) for p in parsed["packages"]]
    tampered[0]["weight_kg"] = float(tampered[0]["weight_kg"]) + 50
    resp = _solve(app_env, tampered, parse_session_id=parsed["parse_session_id"],
                  edited_after_parse=True)
    assert resp.status_code == 409, resp.text
    error = resp.json()["error"]
    assert error["code"] == "PARSE_DIGEST_MISMATCH"
    assert "amendments" in error["how_to_fix"]


# --------------------------------------------------------------------------
# 5. 服务端登记的修改可以正常求解
# --------------------------------------------------------------------------
def test_a_recorded_amendment_makes_the_solve_match(app_env):
    parsed = _parse(app_env)
    pid = parsed["packages"][0]["package_id"]
    new_weight = float(parsed["packages"][0]["weight_kg"]) + 50

    recorded = _amend(app_env, parsed["parse_session_id"], package_id=pid,
                      changes={"weight_kg": new_weight},
                      reason="客户复核实际毛重", operator="qa")
    assert recorded.status_code == 200, recorded.text
    assert recorded.json()["data"]["amendment_count"] == 1

    edited = [dict(p) for p in parsed["packages"]]
    edited[0]["weight_kg"] = new_weight
    resp = _solve(app_env, edited, parse_session_id=parsed["parse_session_id"])
    assert resp.status_code == 200, resp.text
    anchor = resp.json()["data"]["solve_anchor"]
    assert anchor["verified"] is True
    assert anchor["amendment_count"] == 1
    assert anchor["edited_after_parse"] is True, "改过就必须在锚点里体现"


def test_the_amendment_ledger_names_who_changed_what_and_why(app_env):
    parsed = _parse(app_env)
    pid = parsed["packages"][0]["package_id"]
    before = float(parsed["packages"][0]["length_mm"])
    _amend(app_env, parsed["parse_session_id"], package_id=pid,
           changes={"length_mm": before + 20}, reason="卷尺复测", operator="张工")

    chain = app_env.get(f"/api/v1/loading/simple-packing/v351/parse-sessions/"
                        f"{parsed['parse_session_id']}/amendments").json()["data"]
    assert chain["amendment_count"] == 1
    item = chain["items"][0]
    assert item["operator"] == "张工"
    assert item["reason"] == "卷尺复测"
    assert item["package_id"] == pid
    assert item["changes"][0]["field"] == "length_mm"
    assert item["changes"][0]["before"] == before
    assert item["changes"][0]["after"] == before + 20
    assert item["before_digest"] != item["resulting_digest"]


# --------------------------------------------------------------------------
# 6. 修改后旧摘要失效
# --------------------------------------------------------------------------
def test_the_old_digest_goes_stale_after_an_amendment(app_env):
    parsed = _parse(app_env)
    pid = parsed["packages"][0]["package_id"]
    new_weight = float(parsed["packages"][0]["weight_kg"]) + 30

    _amend(app_env, parsed["parse_session_id"], package_id=pid,
           changes={"weight_kg": new_weight}, reason="复测", operator="qa")

    # 仍按旧数据提交：必须被拒，旧摘要不再有效
    stale = _solve(app_env, parsed["packages"],
                   parse_session_id=parsed["parse_session_id"])
    assert stale.status_code == 409, stale.text
    assert stale.json()["error"]["code"] == "PARSE_DIGEST_MISMATCH"

    # 按新数据提交：通过
    fresh = [dict(p) for p in parsed["packages"]]
    fresh[0]["weight_kg"] = new_weight
    ok = _solve(app_env, fresh, parse_session_id=parsed["parse_session_id"])
    assert ok.status_code == 200, ok.text


# --------------------------------------------------------------------------
# 7. 非修改字段不能被静默改写
# --------------------------------------------------------------------------
def test_an_amendment_cannot_touch_a_field_outside_the_whitelist(app_env):
    parsed = _parse(app_env)
    pid = parsed["packages"][0]["package_id"]
    resp = _amend(app_env, parsed["parse_session_id"], package_id=pid,
                  changes={"issues": []}, reason="想清掉告警", operator="qa")
    assert resp.status_code == 422, resp.text
    assert resp.json()["error"]["code"] == "FIELD_NOT_AMENDABLE"


def test_an_amendment_cannot_zero_a_dimension(app_env):
    parsed = _parse(app_env)
    pid = parsed["packages"][0]["package_id"]
    resp = _amend(app_env, parsed["parse_session_id"], package_id=pid,
                  changes={"length_mm": 0}, reason="试试", operator="qa")
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "INVALID_AMENDMENT_VALUE"


def test_an_amendment_must_be_reasoned_and_signed(app_env):
    parsed = _parse(app_env)
    pid = parsed["packages"][0]["package_id"]

    no_reason = _amend(app_env, parsed["parse_session_id"], package_id=pid,
                       changes={"weight_kg": 999}, operator="qa")
    assert no_reason.status_code == 422, no_reason.text

    # 空白不是署名。上一版这里漏了：``"  "`` 是真值字符串，会被原样记成
    # 一个「有人签过字」的修改。
    blank = _amend(app_env, parsed["parse_session_id"], package_id=pid,
                   changes={"weight_kg": 998}, reason="复测", operator="   ")
    assert blank.status_code == 422, blank.text
    assert blank.json()["error"]["code"] == "AMENDMENT_REQUIRES_OPERATOR"

    named = _amend(app_env, parsed["parse_session_id"], package_id=pid,
                   changes={"weight_kg": 997}, reason="复测", operator="张工")
    assert named.status_code == 200, named.text
    chain = app_env.get(f"/api/v1/loading/simple-packing/v351/parse-sessions/"
                        f"{parsed['parse_session_id']}/amendments").json()["data"]
    assert chain["items"][-1]["operator"] == "张工"


def test_an_amendment_to_an_unknown_package_is_refused(app_env):
    parsed = _parse(app_env)
    resp = _amend(app_env, parsed["parse_session_id"], package_id="NOT-A-PACKAGE",
                  changes={"weight_kg": 100}, reason="复测", operator="qa")
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "PACKAGE_NOT_IN_PARSE"


def test_an_amendment_that_changes_nothing_is_refused(app_env):
    parsed = _parse(app_env)
    row = parsed["packages"][0]
    resp = _amend(app_env, parsed["parse_session_id"], package_id=row["package_id"],
                  changes={"weight_kg": row["weight_kg"]},
                  reason="重复提交", operator="qa")
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "AMENDMENT_CHANGES_NOTHING"


# --------------------------------------------------------------------------
# 8. 历史会话无摘要不得伪造摘要
# --------------------------------------------------------------------------
def test_a_session_without_a_digest_cannot_be_amended(app_env):
    import uuid

    from app.db import session as db_session
    from app.models.entities import CargoParseSession

    db = next(db_session.get_db())
    try:
        legacy = CargoParseSession(
            id=str(uuid.uuid4()), file_name="old.xlsx", parser_version="legacy",
            parse_status="READY", status="DRAFT",
            package_digest=None, packages_json=None, current_digest=None,
            amendment_count=0,
        )
        db.add(legacy)
        db.commit()
        legacy_id = legacy.id
    finally:
        db.close()

    resp = _amend(app_env, legacy_id, package_id="A",
                  changes={"weight_kg": 10}, reason="复测", operator="qa")
    assert resp.status_code == 409, resp.text
    assert resp.json()["error"]["code"] == "PARSE_SESSION_NOT_ANCHORABLE"

    # 也没有被偷偷补上摘要
    db = next(db_session.get_db())
    try:
        row = db.get(CargoParseSession, legacy_id)
        assert row.package_digest is None
        assert row.current_digest is None
    finally:
        db.close()


# --------------------------------------------------------------------------
# 9. 摘要必须覆盖几何与装载约束（本轮补的白名单）
# --------------------------------------------------------------------------
@pytest.mark.parametrize("field,value", [
    ("can_rotate_90", False),
    ("fragile", True),
    ("max_stack_layers", 5),
    ("min_stack_layers", 3),
    ("exact_stack_layers", 4),
    ("declared_top_load_kg", 500),
    ("stackable_declared", False),
    ("package_count_basis", "INFERRED"),
])
def test_geometry_and_loading_constraints_are_inside_the_digest(field, value):
    """这些字段改一个就可能让方案从「能装」变成「违规」。

    上一版白名单漏掉了它们：数字没变、摘要没变，方案却已经不可行。
    """
    from app.services.simple_packing.parse_anchor import packages_digest

    base = [{
        "package_id": "A", "cargo_name": "木箱", "quantity": 12, "pieces": 3,
        "length_mm": 2050, "width_mm": 1020, "height_mm": 1600, "weight_kg": 250,
        "weight_semantics": "gross", "can_rotate_90": True, "fragile": False,
        "max_stack_layers": 2, "min_stack_layers": 1, "exact_stack_layers": 2,
        "declared_top_load_kg": 300, "stackable_declared": True,
        "package_count_basis": "EXPLICIT",
    }]
    changed = [dict(base[0], **{field: value})]
    assert packages_digest(base) != packages_digest(changed), \
        f"{field} 改动后摘要没有变化，等于这个约束可以被静默改写"


def test_a_missing_constraint_and_an_explicit_one_are_different():
    """UNKNOWN ≠ 允许：未声明的可堆叠性与明确声明必须区分开。"""
    from app.services.simple_packing.parse_anchor import packages_digest

    base = [{"package_id": "A", "length_mm": 1000, "width_mm": 800,
             "height_mm": 600, "stackable_declared": None}]
    declared_no = [dict(base[0], stackable_declared=False)]
    declared_yes = [dict(base[0], stackable_declared=True)]
    digests = {packages_digest(base), packages_digest(declared_no),
               packages_digest(declared_yes)}
    assert len(digests) == 3


def test_the_legacy_basis_label_hashes_like_the_new_one():
    """词表升级不能让历史会话看起来被篡改过。"""
    from app.services.simple_packing.parse_anchor import packages_digest

    old = [{"package_id": "A", "pieces": 3, "package_count_basis": "declared"}]
    new = [{"package_id": "A", "pieces": 3, "package_count_basis": "EXPLICIT"}]
    assert packages_digest(old) == packages_digest(new)
