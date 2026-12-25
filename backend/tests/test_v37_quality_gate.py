"""V3.7 质量门禁：求解之前先回答「这份货物数据能不能用」。

背景（审计结论）：
    缺尺寸的货物过去会一路走到求解器，再在很深的地方以「NO_VALID_CARGO」
    「NO_KNOWN_MASS」这种内部措辞失败；操作员看到的是算法报错，而不是
    「第 7 行的宽没有读到」。

本文件守住：
1. 三档结论不合并：缺三维是 BLOCKED，缺重量/口径未确认是 CONDITIONAL。
2. CONDITIONAL **不拦**（真实箱单重量口径未确认是常态），但必须被记录。
3. 结论不依赖上游有没有打 issue：直接看数值，少打一个 issue 不能整条门禁失效。
4. 建方案时 BLOCKED 硬拒且零写入；CONDITIONAL 写入快照，不能事后当作数据齐全。
"""

from __future__ import annotations

import pytest

from app.services.simple_packing.quality_gate import (
    VERDICT_BLOCKED,
    VERDICT_CONDITIONAL,
    VERDICT_READY,
    assess,
    assert_solvable,
)


def _pkg(**overrides) -> dict:
    base = dict(package_id="A", length_mm=1200.0, width_mm=1000.0, height_mm=900.0,
                weight_kg=250.0, issues=[])
    base.update(overrides)
    return base


# --------------------------------------------------------------------------
# 1. 判定
# --------------------------------------------------------------------------
def test_complete_cargo_is_ready():
    gate = assess([_pkg(), _pkg(package_id="B")])
    assert gate["verdict"] == VERDICT_READY
    assert gate["blocking_count"] == 0
    assert gate["conditional_count"] == 0
    assert "齐全" in gate["summary"]


@pytest.mark.parametrize("field", ["length_mm", "width_mm", "height_mm"])
def test_a_missing_dimension_blocks_because_nothing_can_be_placed(field):
    gate = assess([_pkg(), _pkg(package_id="B", **{field: None})])
    assert gate["verdict"] == VERDICT_BLOCKED
    assert gate["blocking_count"] == 1
    assert gate["blocking"][0]["package_id"] == "B"
    assert "MISSING_DIMENSION" in gate["blocking"][0]["codes"]


def test_a_zero_dimension_is_as_unusable_as_a_missing_one():
    """0 和 None 在几何上是同一件事：没有体积。"""
    gate = assess([_pkg(height_mm=0)])
    assert gate["verdict"] == VERDICT_BLOCKED


def test_a_missing_weight_conditions_the_result_but_does_not_block():
    gate = assess([_pkg(weight_kg=None)])
    assert gate["verdict"] == VERDICT_CONDITIONAL
    assert gate["blocking_count"] == 0
    assert gate["conditional_count"] == 1
    assert "重量" in gate["summary"]


def test_an_unverified_weight_basis_conditions_the_result():
    gate = assess([_pkg(weight_semantics="unknown")])
    assert gate["verdict"] == VERDICT_CONDITIONAL


def test_implied_package_count_conditions_the_result():
    """件数靠「表内没有件数列，按 1 件算」时，结论本身要带条件。"""
    gate = assess([_pkg()], implied_count_packages=3)
    assert gate["verdict"] == VERDICT_CONDITIONAL
    assert "隐含单件" in gate["summary"]


def test_blocked_outranks_conditional():
    gate = assess([_pkg(weight_kg=None), _pkg(package_id="B", width_mm=None)])
    assert gate["verdict"] == VERDICT_BLOCKED


# --------------------------------------------------------------------------
# 2. 不依赖上游 issue，也不改输入
# --------------------------------------------------------------------------
def test_the_verdict_does_not_depend_on_an_issue_being_recorded():
    """上游少打一个 issue 不能整条门禁失效——直接看数值。"""
    gate = assess([dict(_pkg(), length_mm=None, issues=[])])
    assert gate["verdict"] == VERDICT_BLOCKED


def test_assess_is_read_only():
    row = _pkg(width_mm=None)
    before = dict(row)
    assess([row])
    assert row == before


def test_the_codes_are_reported_not_invented():
    row = dict(_pkg(), issues=[{"code": "MISSING_DIMENSION", "message": "x"}],
               height_mm=None)
    gate = assess([row])
    assert gate["blocking"][0]["codes"] == ["MISSING_DIMENSION"]


def test_assert_solvable_only_raises_for_blocked():
    assert_solvable({"verdict": VERDICT_READY})
    assert_solvable({"verdict": VERDICT_CONDITIONAL})
    with pytest.raises(ValueError):
        assert_solvable({"verdict": VERDICT_BLOCKED, "summary": "缺宽"})


# --------------------------------------------------------------------------
# 3. 接口层：解析返回结论，建方案时硬拒并零写入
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


def test_the_parse_response_states_the_verdict(app_env):
    data = _parse(app_env)
    gate = data.get("quality_gate")
    assert gate and gate["verdict"] in (VERDICT_READY, VERDICT_CONDITIONAL,
                                        VERDICT_BLOCKED)
    # 本轮样本重量口径未确认 → 必须是 CONDITIONAL，不能被四舍五入成 READY。
    assert gate["verdict"] == VERDICT_CONDITIONAL
    assert gate["conditional_count"] >= 1


def test_a_plan_with_a_crippled_package_is_refused_and_nothing_is_written(app_env):
    parsed = _parse(app_env)
    broken = [dict(p) for p in parsed["packages"]]
    broken[0]["width_mm"] = None
    resp = app_env.post("/api/v1/loading/simple-packing/v351/plans", json={
        "case_key": "V351:GATE-TEST",
        "snapshot": {"per_bin": [{"slot": 0, "coords": []}]},
        "packages": broken,
        "slots": [{"code": "20GP"}],
        # This test measures the gate, and its input is deliberately crippled by
        # hand — so it declares the legacy path.  Going through a real parse
        # would require a workbook whose own dimensions are blank, which is a
        # different (and separate) concern; the refusal path is identical.
        "anchor_policy": "legacy",
    })
    assert resp.status_code == 422, resp.text
    error = resp.json()["error"]
    assert error["code"] == "QUALITY_GATE_BLOCKED"
    assert error["blocking_count"] == 1
    assert error["blocking"][0]["package_id"] == broken[0]["package_id"]

    hist = app_env.get("/api/v1/loading/simple-packing/v351/history",
                       params={"case_key": "V351:GATE-TEST"})
    assert hist.json()["data"]["versions"] == []


def test_a_conditional_plan_is_written_and_says_why(app_env):
    parsed = _parse(app_env)
    resp = app_env.post("/api/v1/loading/simple-packing/v351/plans", json={
        "case_key": "V351:GATE-COND",
        "snapshot": {"per_bin": [{"slot": 0, "coords": []}]},
        "packages": parsed["packages"],
        "slots": [{"code": "20GP"}, {"code": "20GP"}],
        # The product path: a real parse, cited by id.  This also proves the
        # anchors and the gate coexist without one masking the other.
        "parse_session_id": parsed["parse_session_id"],
    })
    assert resp.status_code == 200, resp.text
    gate = resp.json()["data"]["snapshot"]["quality_gate"]
    assert gate["verdict"] == VERDICT_CONDITIONAL
    assert gate["conditional_count"] >= 1
    assert gate["summary"]
