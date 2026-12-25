"""FINAL-POLISH CLOSEOUT V1.0 / F-01 — authoritative customer-rule snapshot.

Root cause (defect F-01): AUTO plans stored only a bare ``rule_version`` string;
``snapshot.rule_snapshot`` was never written, so the server revalidation path
(``plan_authority.validate_snapshot`` -> ``_constraints`` -> ``profile``) read
``None`` and silently degraded to an unrestricted profile.  Customer HARD rules
never fired on "AUTO -> manual tweak -> /validate" flows.

The fix: on ``v351_create_plan`` the server re-loads the profile by ``profile_id``
via ``load_profile`` and writes the authoritative snapshot into
``snapshot.rule_snapshot``; a client-supplied profile *content* is never trusted.
Unresolvable legacy versions get an explicit ``UNRESOLVED`` marker (honest), not
a fake "no restrictions".  ``validate_snapshot`` surfaces that marker in verdict.

Seven adversarial items A-G, all error codes taken from real TestClient runs:
  A  authoritative profile fill + version-mismatch flag (client rule_version forged)
  B  UNKNOWN_PROFILE reject (no silent fallback to generic)
  C  UNRESOLVED honest marker (no fake profile, verdict flags it)
  D  client-supplied profile CONTENT not trusted (overwritten by load_profile)
  E  customer HARD rules still fire through the v351 snapshot revalidation chain
  F  manual-plan profile preserved (must NOT be deleted to "align" shapes)
  G  physical-dimension verdict unchanged by the rule-snapshot fix
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(ROOT / "backend"))

from app.services.simple_packing.full_load.profiles import load_profile  # noqa: E402
from app.services.simple_packing.plan_authority import validate_snapshot  # noqa: E402
from app.services.simple_packing.manual_plan import build_empty_snapshot  # noqa: E402

BASE = "/api/v1/loading/simple-packing/v351"
PENG_LAI_VERSION = load_profile("sample")["snapshot"]["version"]  # real: json@adfb5091ccee


# --------------------------------------------------------------------------- #
# fixtures / helpers
# --------------------------------------------------------------------------- #
def _cargo(cid: str, *, h: int = 600, l: int = 1000, w: int = 800, mass: float = 100.0):
    return {
        "cargo_id": cid, "cargo_name": cid,
        "length_mm": l, "width_mm": w, "height_mm": h,
        "gross_weight_kg": mass, "stackable": True, "stackable_known": True,
        "package_count": 1,
    }


def _empty_snapshot(pkg):
    return {
        "cargo_count": 1,
        "per_bin": [{
            "slot": 0, "code": "20GP", "coords": [], "unplaced": [pkg["cargo_id"]],
            "placed": 0, "count": 0, "volume_m3": 0.0, "mass_kg": 0.0,
            "stack_height_mm": 0.0, "hard_errors": [], "customer_errors": [],
            "blocking_errors": [],
        }],
        "cargo_packages": [pkg],
    }


def _create(client, case_key: str, pkg, *, rule_snapshot=None, **extra):
    snap = _empty_snapshot(pkg)
    if rule_snapshot is not None:
        snap["rule_snapshot"] = rule_snapshot
    body = {
        "case_key": case_key, "snapshot": snap, "packages": [pkg],
        "algorithm": "UNIT_TEST", "solver_version": "V3.5.1",
        "container_version": "x", "anchor_policy": "legacy",
    }
    body.update(extra)
    return client.post(f"{BASE}/plans", json=body)


def _stack_snapshot(ids, *, height: int, rule_snapshot):
    """A single 20GP with ``ids`` stacked straight up (each ``height`` mm)."""
    pkgs = [_cargo(cid, h=height) for cid in ids]
    coords = [{
        "cargo_id": ids[i], "x": 0, "y": 0, "z": i * height,
        "length_mm": 1000, "width_mm": 800, "height_mm": height,
        "rotated": False, "tier": i,
        "support_below": ([ids[i - 1]] if i else []), "mass_kg": 100.0,
    } for i in range(len(ids))]
    return {
        "cargo_count": len(ids), "cargo_packages": pkgs,
        "per_bin": [{"slot": 0, "code": "20GP", "coords": coords,
                     "unplaced": [], "placed": len(ids)}],
        "container_slots": [{"code": "20GP"}],
        "rule_snapshot": rule_snapshot,
    }


# --------------------------------------------------------------------------- #
# A — authoritative profile fill (client rule_version forged)
# --------------------------------------------------------------------------- #
def test_A_authoritative_profile_filled(app_env):
    resp = _create(app_env, "f01-A-authoritative", _cargo("A1"),
                   profile_id="sample", rule_version="json@client-forged")
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    rs = data["snapshot"]["rule_snapshot"]
    # 服务端用 load_profile 重载真实档案并写入快照
    assert isinstance(rs.get("profile"), dict)
    assert rs["profile_id"] == "sample"
    assert rs.get("resolution") != "UNRESOLVED"
    assert rs["profile"]["defaults"]["hard_height_limit_mm"] == 2150
    # 客户端伪造的 rule_version 不被采信；存权威版本并标记不一致
    assert data["rule_version"] == PENG_LAI_VERSION
    assert data["rule_version"] != "json@client-forged"
    mismatch = rs["rule_snapshot_version_mismatch"]
    assert mismatch["client_rule_version"] == "json@client-forged"
    assert mismatch["authoritative_version"] == PENG_LAI_VERSION


# --------------------------------------------------------------------------- #
# B — UNKNOWN_PROFILE reject (no silent fallback)
# --------------------------------------------------------------------------- #
def test_B_unknown_profile_rejected(app_env):
    resp = _create(app_env, "f01-B-unknown", _cargo("B1"),
                   profile_id="NO_SUCH_PROFILE", rule_version="x")
    assert resp.status_code == 422, resp.text
    err = resp.json()["error"]
    # 真实运行输出：422 UNKNOWN_PROFILE
    assert err["code"] == "UNKNOWN_PROFILE"


# --------------------------------------------------------------------------- #
# C — UNRESOLVED honest marker (legacy unresolvable version)
# --------------------------------------------------------------------------- #
def test_C_unresolved_honest_marker(app_env):
    resp = _create(app_env, "f01-C-unresolved", _cargo("C1"),
                   rule_version="totally-unknown")
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    rs = data["snapshot"]["rule_snapshot"]
    assert rs["resolution"] == "UNRESOLVED"
    assert not isinstance(rs.get("profile"), dict), "不得伪造一个空/无限制档案"
    assert rs["profile_id"] is None
    assert data["rule_version"] == "totally-unknown"

    # 复验结论把"客户规则来源未解析"诚实标记，而非静默判为"无规则违规"
    vresp = app_env.post(f"{BASE}/plans/{data['id']}/validate", json={"validation": {}})
    assert vresp.status_code == 200, vresp.text
    verdict = vresp.json()["data"]["validation"]
    assert verdict["rule_snapshot_status"] == "UNRESOLVED"
    assert "RULE_SNAPSHOT_UNRESOLVED" in verdict["rule_snapshot_warning_codes"]


# --------------------------------------------------------------------------- #
# D — client-supplied profile CONTENT never trusted
# --------------------------------------------------------------------------- #
def test_D_client_profile_content_not_trusted(app_env):
    forged = {
        "profile_id": "sample", "version": "json@client-forged",
        "profile": {"defaults": {"hard_height_limit_mm": 99999,
                                 "group_prefixes": ["Forged"]}},
    }
    resp = _create(app_env, "f01-D-content", _cargo("D1"),
                   rule_snapshot=forged, profile_id="sample")
    assert resp.status_code == 200, resp.text
    rs = resp.json()["data"]["snapshot"]["rule_snapshot"]
    # 客户端塞入的 99999 / Forged 被 load_profile 权威快照整体覆盖
    assert rs["profile"]["defaults"]["hard_height_limit_mm"] == 2150
    assert "Forged" not in rs["profile"]["defaults"].get("group_prefixes", [])
    assert rs["version"] == PENG_LAI_VERSION
    assert "rule_snapshot_version_mismatch" in rs


# --------------------------------------------------------------------------- #
# E — customer HARD rules fire through the v351 snapshot revalidation chain
# --------------------------------------------------------------------------- #
def test_E_customer_hard_rules_fire_via_snapshot(app_env):
    # 权威档案 + ZY 三层（客户要求恰好两层）→ 落库时插入真实 profile
    snap = _stack_snapshot(["ZY1", "ZY2", "ZY3"], height=500,
                           rule_snapshot={"profile_id": "sample"})
    body = {
        "case_key": "f01-E-hard", "snapshot": snap,
        "packages": snap["cargo_packages"], "algorithm": "UNIT_TEST",
        "solver_version": "V3.5.1", "container_version": "x",
        "profile_id": "sample", "anchor_policy": "legacy",
    }
    created = app_env.post(f"{BASE}/plans", json=body)
    assert created.status_code == 200, created.text
    plan = created.json()["data"]
    assert isinstance(plan["snapshot"]["rule_snapshot"].get("profile"), dict)

    # 快照链复验：未经审批的客户规则例外 → 真实 422 + 客户层错误码
    vresp = app_env.post(f"{BASE}/plans/{plan['id']}/validate", json={"validation": {}})
    assert vresp.status_code == 422, vresp.text
    err = vresp.json()["error"]
    assert err["code"] == "VALIDATION_FAILED_CUSTOMER_UNAPPROVED"
    codes = set(err["customer_error_codes"])
    assert "CUSTOMER_LAYER_LIMIT_EXCEEDED" in codes
    assert "CUSTOMER_EXACT_LAYERS_VIOLATED" in codes

    # 直接验证：STACK_INCOMPATIBLE 同样经权威档案触发
    snap2 = _stack_snapshot(["JS1", "JS2"], height=500,
                            rule_snapshot=load_profile("sample")["snapshot"])
    direct = validate_snapshot(snap2)
    assert "CUSTOMER_LAYER_LIMIT_EXCEEDED" in direct["customer_error_codes"]
    assert direct["rule_snapshot_status"] == "RESOLVED"


# --------------------------------------------------------------------------- #
# F — manual-plan profile preserved (do NOT delete it to "align" shapes)
# --------------------------------------------------------------------------- #
def test_F_manual_plan_profile_preserved():
    pkg = _cargo("F1")
    rs = load_profile("sample")["snapshot"]
    snap = build_empty_snapshot(packages=[pkg], slots=[{"code": "20GP"}],
                                rule_snapshot=rs)
    assert isinstance(snap.get("rule_snapshot"), dict)
    assert snap["rule_snapshot"]["profile_id"] == "sample"
    assert isinstance(snap["rule_snapshot"].get("profile"), dict)
    # 与 AUTO 写入的形状一致：都带完整 profile
    auto_rs = load_profile("sample")["snapshot"]
    assert snap["rule_snapshot"]["profile"] == auto_rs["profile"]


# --------------------------------------------------------------------------- #
# G — physical-dimension verdict unchanged by the rule-snapshot fix
# --------------------------------------------------------------------------- #
def test_G_physical_dimensions_unchanged():
    # 同一超 physically-high 堆叠：3000mm 装不进 20GP，物理码必须照样触发，
    # 且不受"是否写入 rule_snapshot"影响。
    with_profile = validate_snapshot(
        _stack_snapshot(["ZY1", "ZY2", "ZY3"], height=1000,
                        rule_snapshot=load_profile("sample")["snapshot"]))
    without_profile = validate_snapshot(
        _stack_snapshot(["ZY1", "ZY2", "ZY3"], height=1000, rule_snapshot=None))
    assert "HEIGHT_OVERFLOW" in with_profile["hard_error_codes"]
    assert "HEIGHT_OVERFLOW" in without_profile["hard_error_codes"]
    # 物理安全维度不因客户档案修复而被放宽
    assert with_profile["physical_safety_ok"] is False
    assert without_profile["physical_safety_ok"] is False
    # 客户层码只在有权威档案时出现 —— 这正是 F-01 修复的增量
    assert with_profile["customer_error_codes"] != []
    assert without_profile["customer_error_codes"] == []
