"""V3.7 P0-6：求解数据锚点——服务端必须能证明「求解用的货物就是它读到的货物」。

背景（审计结论，不是推测）：
    ``/simple-packing/parse`` 解析完就忘，响应里没有 ``file_sha256``，也不留
    任何会话记录；``/solve`` 与 ``/v351/plans`` 直接使用浏览器回传的
    ``packages``。 于是浏览器把件数从 1 改成 9、把尺寸从 1400 改成 1410，
    服务端既发现不了，事后也无法回答「这份方案是哪一次解析的产物」。

本文件守住四件事：
1. 解析会留下可引用的会话（id + 文件摘要 + 包摘要 + 三种计数）。
2. 摘要只对身份字段敏感：真实改动会被抓出并给出逐字段差异，而
   「同样的数字换一种写法」不会被误判为篡改。
3. 不一致默认拒绝（409，结构化），人工修正必须显式声明，并被记录成
   「已修改」而不是当作解析结果。
4. 未声明会话的旧请求仍然可用，但必须被记录为「未锚定」，不能看起来
   和已校验的一样可信。
"""

from __future__ import annotations

import json

import pytest

from app.services.simple_packing.parse_anchor import (
    diff_packages,
    packages_digest,
    unanchored_block,
)

PACKAGES = [
    {
        "package_id": "M1",
        "cargo_name": "测试设备 M1",
        "quantity": 1,
        "pieces": 1.0,
        "length_mm": 1400.0,
        "width_mm": 1000.0,
        "height_mm": 800.0,
        "weight_kg": 400.0,
        "weight_semantics": "gross",
        "package_count_basis": "declared",
    },
    {
        "package_id": "M2",
        "cargo_name": "测试设备 M2",
        "quantity": 2,
        "pieces": 3.0,
        "length_mm": 1200.0,
        "width_mm": 900.0,
        "height_mm": 700.0,
        "weight_kg": 260.0,
        "weight_semantics": "gross",
        "package_count_basis": "declared",
    },
]


# --------------------------------------------------------------------------
# 1. 摘要本身：只在真改动时变
# --------------------------------------------------------------------------
def test_the_digest_ignores_how_a_number_is_written():
    """``1400`` / ``1400.0`` / ``"1400"`` 是同一个事实，不能算篡改。"""
    spelled_out = [dict(p) for p in PACKAGES]
    spelled_out[0]["length_mm"] = "1400"
    spelled_out[0]["width_mm"] = 1000
    spelled_out[1]["pieces"] = "3"
    assert packages_digest(spelled_out) == packages_digest(PACKAGES)


def test_the_digest_ignores_presentational_fields_that_a_round_trip_rebuilds():
    """``issues`` / ``volume_m3`` / ``footprint_mm2`` 每次往返都会重算，
    把它们算进摘要会让每个诚实客户端都像在改数据。"""
    noisy = [dict(p) for p in PACKAGES]
    noisy[0]["issues"] = [{"code": "X", "message": "重新计算的提示"}]
    noisy[0]["volume_m3"] = 1.12
    noisy[0]["footprint_mm2"] = 1400000
    noisy[1]["source_refs"] = [{"file": "a.xlsx", "sheet": "S", "row": 9}]
    assert packages_digest(noisy) == packages_digest(PACKAGES)


@pytest.mark.parametrize("field,value", [
    ("pieces", 9.0),
    ("quantity", 7),
    ("length_mm", 1410.0),
    ("width_mm", 1001.0),
    ("height_mm", 801.0),
    ("weight_kg", 401.0),
])
def test_the_digest_changes_when_a_physical_number_changes(field, value):
    tampered = [dict(p) for p in PACKAGES]
    tampered[0][field] = value
    assert packages_digest(tampered) != packages_digest(PACKAGES)


def test_a_removed_package_is_reported_as_removed_not_as_silence():
    fewer = [PACKAGES[0]]
    changes = diff_packages(PACKAGES, fewer)
    assert any(c["package_id"] == "M2" and c["change"] == "removed" for c in changes)


def test_the_difference_names_the_field_and_both_values():
    tampered = [dict(p) for p in PACKAGES]
    tampered[0]["pieces"] = 9.0
    changes = diff_packages(PACKAGES, tampered)
    assert len(changes) == 1
    entry = changes[0]
    assert entry["package_id"] == "M1"
    assert "pieces" in entry["fields"]
    assert entry["before"]["pieces"] == 1
    assert entry["after"]["pieces"] == 9


def test_an_unanchored_block_never_claims_to_be_verified():
    block = unanchored_block(PACKAGES)
    assert block["anchored"] is False
    assert block["verified"] is False
    assert block["reason"] == "NO_PARSE_SESSION_SUPPLIED"
    # 仍然带摘要：未锚定不等于没有指纹，事后比对还需要它。
    assert block["package_digest"] == packages_digest(PACKAGES)


# --------------------------------------------------------------------------
# 2. 解析留下会话
# --------------------------------------------------------------------------
def _parse(app_env, path="samples/v37/gate1r_move_sample.xlsx"):
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    data = (root / path).read_bytes()
    resp = app_env.post(
        "/api/v1/loading/simple-packing/parse",
        files={"file": (Path(path).name, data,
                        "application/vnd.openxmlformats-officedocument"
                        ".spreadsheetml.sheet")},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]


def test_a_parse_is_recorded_and_citable(app_env):
    data = _parse(app_env)
    assert data.get("parse_session_id"), "解析必须留下可引用的会话 id"
    assert len(data.get("file_sha256") or "") == 64
    assert data.get("package_digest") == packages_digest(data["packages"])


def test_the_summary_now_states_the_three_counts(app_env):
    """以前连「读到几行货物」都拿不到，与表尾对账无从谈起。"""
    summary = _parse(app_env)["summary"]
    for key in ("cargo_item_line_count", "package_group_count",
                "physical_package_count"):
        assert key in summary and summary[key] is not None
    assert summary["cargo_item_line_count"] >= 1


def test_the_recorded_session_carries_the_same_digest(app_env):
    from app.models.entities import CargoParseSession

    data = _parse(app_env)
    db = next(__import__("app.db.session", fromlist=["get_db"]).get_db())
    try:
        row = db.get(CargoParseSession, data["parse_session_id"])
        assert row is not None
        assert row.package_digest == data["package_digest"]
        assert row.file_sha256 == data["file_sha256"]
        assert json.loads(row.packages_json)[0]["package_id"] \
            == data["packages"][0]["package_id"]
    finally:
        db.close()


# --------------------------------------------------------------------------
# 3. 求解必须对得上会话
# --------------------------------------------------------------------------
def _solve(app_env, packages, **extra):
    payload = {"packages": packages, "container_code": "20GP", "container_count": 2}
    payload.update(extra)
    resp = app_env.post("/api/v1/loading/simple-packing/solve", json=payload)
    return resp


def test_an_honest_round_trip_is_verified(app_env):
    parsed = _parse(app_env)
    resp = _solve(app_env, parsed["packages"],
                  parse_session_id=parsed["parse_session_id"])
    assert resp.status_code == 200, resp.text
    anchor = resp.json()["data"]["solve_anchor"]
    assert anchor["anchored"] is True
    assert anchor["verified"] is True
    assert anchor["edited_after_parse"] is False
    assert anchor["file_sha256"] == parsed["file_sha256"]


def test_a_changed_carton_count_is_refused_with_the_reason(app_env):
    parsed = _parse(app_env)
    tampered = [dict(p) for p in parsed["packages"]]
    tampered[0]["pieces"] = 9.0
    resp = _solve(app_env, tampered, parse_session_id=parsed["parse_session_id"])
    assert resp.status_code == 409, resp.text
    error = resp.json()["error"]
    assert error["code"] == "PARSE_DIGEST_MISMATCH"
    assert error["expected_digest"] != error["received_digest"]
    assert error["differences"][0]["package_id"] == tampered[0]["package_id"]
    assert "pieces" in error["differences"][0]["fields"]


def test_a_changed_dimension_is_refused(app_env):
    parsed = _parse(app_env)
    tampered = [dict(p) for p in parsed["packages"]]
    tampered[0]["length_mm"] = float(tampered[0]["length_mm"]) + 10
    resp = _solve(app_env, tampered, parse_session_id=parsed["parse_session_id"])
    assert resp.status_code == 409
    assert "length_mm" in resp.json()["error"]["differences"][0]["fields"]


def test_a_declared_manual_edit_is_recorded_instead_of_refused(app_env):
    """人工改重量是真实业务，不能一刀切拒绝；但它必须走服务端登记。

    V3.7 R2 改变了这条的语义：修改不再由请求里的布尔值授权，而是先在
    ``/parse-sessions/{id}/amendments`` 留下「谁、为什么、把哪个字段从多少
    改到多少」的记录，摘要随之更新，之后求解才对得上。
    """
    parsed = _parse(app_env)
    pid = parsed["packages"][0]["package_id"]
    before = float(parsed["packages"][0]["weight_kg"])

    recorded = app_env.post(
        f"/api/v1/loading/simple-packing/v351/parse-sessions/"
        f"{parsed['parse_session_id']}/amendments",
        json={"package_id": pid, "changes": {"weight_kg": before + 50},
              "reason": "客户电话确认实际毛重", "operator": "qa"})
    assert recorded.status_code == 200, recorded.text
    body = recorded.json()["data"]
    assert body["previous_digest"] != body["current_digest"]

    edited = [dict(p) for p in parsed["packages"]]
    edited[0]["weight_kg"] = before + 50
    resp = _solve(app_env, edited, parse_session_id=parsed["parse_session_id"])
    assert resp.status_code == 200, resp.text
    anchor = resp.json()["data"]["solve_anchor"]
    assert anchor["verified"] is True
    assert anchor["edited_after_parse"] is True
    assert anchor["amendment_count"] == 1


def test_an_unknown_session_is_a_structured_404(app_env):
    parsed = _parse(app_env)
    resp = _solve(app_env, parsed["packages"],
                  parse_session_id="00000000-0000-0000-0000-000000000000")
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "PARSE_SESSION_NOT_FOUND"


def test_a_request_without_a_session_is_refused_by_default(app_env):
    """V3.7 R2 §2.1：新流程不允许「没有会话」的正式求解。

    旧行为是 200 + anchored=false，等于默认放行所有未锚定请求。现在缺省
    策略是 require，必须显式声明 legacy 才走旧路。
    """
    parsed = _parse(app_env)
    resp = _solve(app_env, parsed["packages"])
    assert resp.status_code == 422, resp.text
    error = resp.json()["error"]
    assert error["code"] == "PARSE_SESSION_REQUIRED"
    assert error["anchor_policy"] == "require"


def test_a_legacy_client_that_declares_itself_is_recorded_as_unanchored(app_env):
    """兼容旧客户端，但必须自己说出来，且结果上明确标为未锚定。"""
    parsed = _parse(app_env)
    resp = _solve(app_env, parsed["packages"], anchor_policy="legacy")
    assert resp.status_code == 200, resp.text
    anchor = resp.json()["data"]["solve_anchor"]
    assert anchor["anchored"] is False
    assert anchor["reason"] == "LEGACY_CLIENT_DECLARED"
    assert anchor["verified"] is False


def test_an_unknown_anchor_policy_is_refused(app_env):
    parsed = _parse(app_env)
    resp = _solve(app_env, parsed["packages"], anchor_policy="whatever")
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "INVALID_ANCHOR_POLICY"


def test_a_session_recorded_before_the_anchor_existed_is_not_faked(app_env):
    """老会话没有摘要，唯一诚实的答案是不能锚定——而不是现在补算一个。"""
    import uuid

    from app.db import session as db_session
    from app.models.entities import CargoParseSession

    parsed = _parse(app_env)
    db = next(db_session.get_db())
    try:
        legacy = CargoParseSession(
            id=str(uuid.uuid4()), file_name="old.xlsx", parser_version="legacy",
            parse_status="READY", status="DRAFT",
            package_digest=None, packages_json=None,
        )
        db.add(legacy)
        db.commit()
        legacy_id = legacy.id
    finally:
        db.close()

    resp = _solve(app_env, parsed["packages"], parse_session_id=legacy_id)
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "PARSE_SESSION_NOT_ANCHORABLE"


# --------------------------------------------------------------------------
# 4. 计划快照里必须带着锚点
# --------------------------------------------------------------------------
def _create_plan(app_env, parsed, **extra):
    payload = {
        "case_key": "V351:ANCHOR-TEST",
        "snapshot": {"per_bin": [{"slot": 0, "coords": []}]},
        "packages": parsed["packages"],
        "slots": [{"code": "20GP"}, {"code": "20GP"}],
    }
    payload.update(extra)
    return app_env.post("/api/v1/loading/simple-packing/v351/plans", json=payload)


def test_the_plan_snapshot_records_which_parse_it_came_from(app_env):
    parsed = _parse(app_env)
    resp = _create_plan(app_env, parsed,
                        parse_session_id=parsed["parse_session_id"])
    assert resp.status_code == 200, resp.text
    snapshot = resp.json()["data"]["snapshot"]
    anchor = snapshot["solve_anchor"]
    assert anchor["anchored"] is True
    assert anchor["verified"] is True
    assert anchor["session_id"] == parsed["parse_session_id"]
    assert anchor["file_sha256"] == parsed["file_sha256"]


def test_a_tampered_plan_is_never_written(app_env):
    parsed = _parse(app_env)
    tampered = [dict(p) for p in parsed["packages"]]
    tampered[0]["pieces"] = 5.0
    resp = _create_plan(app_env, {**parsed, "packages": tampered},
                        parse_session_id=parsed["parse_session_id"])
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "PARSE_DIGEST_MISMATCH"
    # 拒绝必须是零写入：链上没有这条 plan。
    hist = app_env.get("/api/v1/loading/simple-packing/v351/history",
                       params={"case_key": "V351:ANCHOR-TEST"})
    assert hist.status_code == 200
    assert hist.json()["data"]["versions"] == []


def test_a_legacy_plan_without_a_session_is_recorded_as_unanchored(app_env):
    parsed = _parse(app_env)
    resp = _create_plan(app_env, parsed, anchor_policy="legacy")
    assert resp.status_code == 200, resp.text
    anchor = resp.json()["data"]["snapshot"]["solve_anchor"]
    assert anchor["anchored"] is False
    assert anchor["reason"] == "LEGACY_CLIENT_DECLARED"


def test_a_plan_without_an_explicit_policy_is_refused(app_env):
    """建计划是权威产物的起点，缺省必须要求会话。"""
    parsed = _parse(app_env)
    resp = _create_plan(app_env, parsed)
    assert resp.status_code == 422, resp.text
    assert resp.json()["error"]["code"] == "PARSE_SESSION_REQUIRED"


# --------------------------------------------------------------------------
# 5. 输入模型不许再把契约字段吃掉
# --------------------------------------------------------------------------
def test_the_api_input_model_keeps_the_declared_constraints():
    """摘要最初就栽在这里：``SimplePackageIn`` 没有这些字段，往返即丢。"""
    from app.api.simple_packing import SimplePackageIn

    fields = set(SimplePackageIn.model_fields)
    for name in ("fragile", "max_stack_layers", "min_stack_layers",
                 "exact_stack_layers", "package_count_basis"):
        assert name in fields, f"{name} 未进入 SimplePackageIn，往返会静默丢失"


def test_the_constraints_survive_the_model_round_trip():
    from app.api.simple_packing import SimplePackageIn

    row = dict(PACKAGES[0], fragile=True, max_stack_layers=2,
               min_stack_layers=1, exact_stack_layers=2)
    dumped = SimplePackageIn(**row).model_dump()
    assert dumped["fragile"] is True
    assert dumped["max_stack_layers"] == 2
    assert dumped["package_count_basis"] == "declared"
