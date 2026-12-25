"""三维物理操控实验室 · 业务校验（无副作用）

实验室此前只回答两件事：几何站不站得住、底面被撑住多少。这两件事都**不是**
正式装柜合法性。G.W. 承重、最大堆叠层数、客户 HARD 规则一条都没跑，屏幕上却
容易读成"装好了"。

这里补上的不是第二套规则，而是把实验布局还原成一份**临时快照**，交给与正式
方案完全相同的 `validate_snapshot` 裁决：

    lab placements ──▶ 临时快照（copy）──▶ validate_snapshot ──▶ 业务结论
                                              │
                                              └─ 不写库、不追加版本、不动正式 Plan

几条硬口径：

* `support_below` / `tier` 由服务端按几何重算（`recompute_supports`），
  不接受客户端声称"下面有东西撑着"。实验里那件货真的是自由落体停下来的，
  支撑就是几何接触，正好由几何推导。
* 只替换目标柜位的 coords，其它柜位原样保留：一次实验只研究一个柜。
* 业务结论三态：`BUSINESS_FEASIBLE` / `BUSINESS_INFEASIBLE` / `BUSINESS_UNKNOWN`。
  快照本身不一致（例如货物不在清单里）只能报 UNKNOWN，不能猜"通过"。
* 支撑比例阈值从方案快照的客户档案读；档案未下发时如实标 `default`（100%），
  不在这里偷偷放宽。
"""

from __future__ import annotations

import copy
from typing import Any

from fastapi import HTTPException

from .plan_authority import (
    _constraints,
    _container_for,
    _coord_from_master,
    _fail,
    _package,
    _placement,
    cargo_master,
    recompute_supports,
    validate_snapshot,
)

#: 结论词表。前端只认这三个，别再造同义词。
FEASIBLE = "BUSINESS_FEASIBLE"
INFEASIBLE = "BUSINESS_INFEASIBLE"
UNKNOWN = "BUSINESS_UNKNOWN"


def _first_present(*values: Any) -> Any:
    for value in values:
        if value is not None:
            return value
    return None


def support_threshold(snapshot: dict[str, Any]) -> dict[str, Any]:
    """有效支撑比例阈值 + 来源。

    与 Validator 内部读取的是同一个字段（`support_ratio_threshold`）。档案没
    下发时它是 1.0——这是既有权威口径，不是前端自己编的数。前端此前把这个
    100% 写死在组件里，客户档案一旦下发就会两边不一致，所以这里把**来源**
    一起返回，界面才能说清"这个 100% 是哪来的"。
    """
    rule_snapshot = snapshot.get("rule_snapshot") or {}
    profile = rule_snapshot.get("profile") if isinstance(rule_snapshot, dict) else None
    defaults = (profile or {}).get("defaults") if isinstance(profile, dict) else None
    raw = (defaults or {}).get("support_ratio_threshold") if isinstance(defaults, dict) else None
    try:
        value = float(raw) if raw is not None else 1.0
    except (TypeError, ValueError):
        return {"min_support_ratio": 1.0, "source": "default",
                "note": f"档案值 {raw!r} 无法解析，按权威默认 100% 处理"}
    return {
        "min_support_ratio": value,
        "source": "profile" if raw is not None else "default",
        "note": ("客户档案下发" if raw is not None
                 else "客户档案未下发，按权威默认 100%（未放宽）"),
    }


def _target_index(bins: list[dict[str, Any]], slot: int) -> int:
    for index, row in enumerate(bins):
        if int(row.get("slot", index)) == slot:
            return index
    _fail(422, "LAB_SLOT_NOT_FOUND", f"柜位 {slot} 不在该 Plan 中，无法校验实验布局")
    raise AssertionError("unreachable")


def build_lab_snapshot(snapshot: dict[str, Any], *, slot: int,
                       placements: list[dict[str, Any]]) -> dict[str, Any]:
    """把实验布局拼成一份临时快照（深拷贝，正式快照一个字段都不改）。"""
    master = cargo_master(snapshot)
    by_id = {str(row.get("cargo_id") or row.get("package_id")): row for row in master}
    if not isinstance(snapshot.get("per_bin"), list) or not snapshot["per_bin"]:
        _fail(422, "PLAN_HAS_NO_BIN", "该 Plan 快照没有柜位记录，无法校验实验布局")

    edited = copy.deepcopy(snapshot)
    index = _target_index(edited["per_bin"], slot)
    target = edited["per_bin"][index]

    coords: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in placements:
        cargo_id = str(raw.get("cargo_id") or "").strip()
        if not cargo_id:
            _fail(422, "LAB_PLACEMENT_NO_CARGO", "实验布局中存在没有 cargo_id 的货物")
        if cargo_id in seen:
            _fail(422, "LAB_PLACEMENT_DUPLICATE",
                  f"{cargo_id} 在实验布局里出现了两次（同一件货不能占两个位置）")
        seen.add(cargo_id)
        pkg = by_id.get(cargo_id)
        if pkg is None:
            _fail(422, "LAB_CARGO_NOT_IN_PLAN", f"{cargo_id} 不在该 Plan 的货物清单里")
        for key in ("length_mm", "width_mm", "height_mm"):
            if not pkg.get(key):
                _fail(422, "LAB_CARGO_MISSING_DIMENSION", f"{cargo_id} 缺少 {key}，无法校验")
        rotated = bool(raw.get("rotated"))
        if rotated and not bool(pkg.get("can_rotate_90", True)):
            _fail(422, "LAB_ORIENTATION_NOT_ALLOWED", f"{cargo_id} 的规则不允许 90° 旋转")
        try:
            x = float(raw.get("x") or 0)
            y = float(raw.get("y") or 0)
            z = float(raw.get("z") or 0)
        except (TypeError, ValueError):
            _fail(422, "LAB_PLACEMENT_BAD_POSE", f"{cargo_id} 的坐标不是数字")
        coord = _coord_from_master(pkg, x=x, y=y, z=z, rotated=rotated,
                                   placed_by="physics_lab")
        coords.append(coord)

    # 支撑/层数一律按几何重算：实验室里没有"客户端说它被撑着"这回事。
    recompute_supports(coords)
    target["coords"] = coords
    target["placed"] = len(coords)

    placed_elsewhere: set[str] = set()
    for i, row in enumerate(edited["per_bin"]):
        if i == index:
            continue
        placed_elsewhere |= {str(c.get("cargo_id")) for c in (row.get("coords") or [])}

    # 未装池是方案级状态：只有"既不在实验布局、也不在其它柜"的货才是未装。
    unplaced = [cid for cid in by_id if cid not in seen and cid not in placed_elsewhere]
    for i, row in enumerate(edited["per_bin"]):
        if i == index:
            row["unplaced"] = unplaced
        else:
            row["unplaced"] = [str(x) for x in (row.get("unplaced") or [])
                               if str(x) not in seen and str(x) not in placed_elsewhere]
    edited["placed"] = sum(len(row.get("coords") or []) for row in edited["per_bin"])
    edited["unplaced"] = []
    return edited


def _findings_for(snapshot: dict[str, Any], *, slot: int,
                  coords: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """单独跑一遍目标柜的 `validate()`，只为拿到人话级的违规说明。

    结论本身（哪些维度、算不算可行）仍由 `validate_snapshot` 给；这里不参与
    判定，避免出现"两套规则各说各话"。
    """
    from ..loading.validator import validate

    master = cargo_master(snapshot)
    by_id = {str(row.get("cargo_id") or row.get("package_id")): row for row in master}
    if not coords:
        # 空布局（实验刚开始、或用户清空过）没有"违规"可言。直接跑 validate()
        # 会因为 packages=[] 报 NO_PACKAGES，把"还没装"说成"清单里没货",
        # 与权威结论（空布局不是不可行）自相矛盾。
        return []
    ids = {str(c.get("cargo_id")) for c in coords}
    packages = [_package(by_id[cid]) for cid in ids if cid in by_id]
    placements = [_placement(c) for c in coords]
    bins = snapshot.get("per_bin") or []
    index = _target_index(bins, slot)
    profile = _container_for(bins[index], snapshot.get("container_slots"), index)
    unplaced = [{"cargo_id": cid, "reason": "实验未放入"}
                for cid in by_id if cid not in ids]
    result = validate(packages, placements, unplaced, profile,
                      stack_trial=True, constraints=_constraints(snapshot))
    out: list[dict[str, Any]] = []
    for finding in result.findings:
        out.append({
            "code": finding.code,
            "severity": finding.severity,
            "message": finding.message,
            "cargo_ids": list(finding.cargo_ids or []),
        })
    return out


def validate_lab_layout(snapshot: dict[str, Any], *, slot: int,
                        placements: list[dict[str, Any]]) -> dict[str, Any]:
    """实验布局 → 业务结论。不写库、不追加版本、不改正式 Plan。"""
    threshold = support_threshold(snapshot)
    # 请求本身不成立（柜位不存在、同一件货出现两次、货物不属于该 Plan）是
    # 调用方的错，直接 422；只有"快照/主数据不足以让 Validator 下结论"才降级
    # 成 UNKNOWN —— 两者混在一起会把程序错误伪装成"未知"。
    edited = build_lab_snapshot(snapshot, slot=slot, placements=placements)
    try:
        verdict = validate_snapshot(edited)
    except HTTPException as exc:
        detail = exc.detail if isinstance(exc.detail, dict) else {}
        return {
            "status": UNKNOWN,
            "severity": None,
            "reason": str(detail.get("code") or "BUSINESS_VALIDATION_UNAVAILABLE"),
            "message": str(detail.get("message") or "业务校验无法完成，结论未知"),
            "support": threshold,
            "hard_error_codes": [], "customer_error_codes": [],
            "evidence_codes": [], "warning_codes": [],
            "findings": [], "per_container": [],
            "placed_count": len(placements),
        }

    hard = [str(c) for c in (verdict.get("hard_error_codes") or [])]
    customer = [str(c) for c in (verdict.get("customer_error_codes") or [])]
    evidence = [str(c) for c in (verdict.get("evidence_codes") or [])]
    warnings = [str(c) for c in (verdict.get("warning_codes") or [])]
    per_container = [row for row in (verdict.get("per_container") or [])
                     if str(row.get("label")) == f"slot-{slot}"] or list(
                         verdict.get("per_container") or [])
    placed_codes = sorted({str(c) for row in per_container
                           for c in (row.get("error_codes") or [])} | set(hard) | set(customer))

    findings: list[dict[str, Any]] = []
    try:
        findings = _findings_for(edited, slot=slot, coords=edited["per_bin"][
            _target_index(edited["per_bin"], slot)]["coords"])
    except HTTPException:
        findings = []
    # 只保留与权威结论同码的说明，避免教学文案与判定对不上。
    # 不能放行"任意 error 级"——那会让界面把 NO_PACKAGES 之类的旁支错误当成
    # 判定理由（实测：真实原因是 MISSING_DIMENSION，界面却只列出 NO_PACKAGES）。
    findings = [f for f in findings if f["code"] in placed_codes]

    if hard:
        status, severity = INFEASIBLE, "hard"
        message = "业务校验未通过：存在物理/安全硬错误，实验布局不能作为候选方案"
    elif customer:
        status, severity = INFEASIBLE, "customer"
        message = ("业务校验未通过：违反客户规则（承重/层数/叠放等），"
                   "物理上站得住不等于业务允许承载")
    else:
        status, severity = FEASIBLE, None
        message = ("业务校验通过：硬规则与客户规则均未报错"
                   + ("；存在待确认证据 " + "、".join(evidence) if evidence else ""))

    return {
        "status": status,
        "severity": severity,
        "reason": "OK" if status == FEASIBLE else (hard[0] if hard else customer[0]),
        "message": message,
        "support": threshold,
        "hard_error_codes": hard,
        "customer_error_codes": customer,
        "evidence_codes": evidence,
        "warning_codes": warnings,
        "findings": findings,
        "per_container": per_container,
        "placed_count": len(placements),
        "geometry_valid": bool(verdict.get("geometry_valid")),
        "physical_safety_ok": bool(verdict.get("physical_safety_ok")),
    }
