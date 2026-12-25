"""V3.7 — 从空柜开始的人工装柜方案（不依赖自动求解器）。

为什么需要单独一个模块
----------------------
现有 ``create_auto`` 的语义是「自动求解的一个结果」，它的状态是 AUTO_PLAN，
并且同一 ``case_key`` 只允许存在一条 AUTO 主链（再提交就是 409 AUTO_PLAN_EXISTS）。
人工装柜恰恰相反：用户从空柜开始，一件一件放，没有求解器参与，也不该
占用、污染或覆盖自动方案的历史。

因此人工方案：

* 走 ``DRAFT_PLAN`` 状态 + ``op="MANUAL_INIT"``，是合法的可编辑起点；
* 使用独立的 ``case_key``（见 ``manual_case_key``），与自动方案的历史链分离；
* 快照里**没有**任何坐标，全部货物在方案级未装池里，状态是 UNPLACED；
* 仍然携带完整货物主数据与柜型配置，因此后续 PLACE / MOVE 仍由服务端
  用同一套 ``plan_authority`` 算术复核 —— 人工入口不绕过任何校验。

所有货物都「未装」既不代表丢失，也不代表验证通过：验证状态由
``validate_snapshot`` 现算，空柜的结论是 CONDITIONAL（有未装件），
不会被写成 FEASIBLE。
"""
from __future__ import annotations

from typing import Any

#: 人工方案的 case_key 后缀。用 ``|`` 而不是 ``#``：``#`` 在部分前端
#: 路由与日志里会被当成锚点截断，``|`` 不会。
MANUAL_SUFFIX = "|MANUAL"


def manual_case_key(base: str) -> str:
    """人工方案的历史链键：与自动方案分开，互不覆盖。"""
    text = str(base or "").strip() or "UNNAMED"
    return text if text.endswith(MANUAL_SUFFIX) else text + MANUAL_SUFFIX


def is_manual_case(case_key: str) -> bool:
    return str(case_key or "").endswith(MANUAL_SUFFIX)


def _slot_code(slot: dict[str, Any], index: int) -> str:
    code = str(slot.get("code") or slot.get("container_code") or "").strip()
    if not code:
        raise ValueError(f"柜位 {index} 未指定柜型")
    return code


def _validate_slots(slots: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """柜型必须在权威表里，并且至少一个柜位。

    ``container_specs._PROFILES`` 是唯一权威：人工装柜不能凭空造柜型，
    否则后面 ``_container_for`` 会在第一次校验时 422，而那时用户已经摆了很久。
    """
    from app.services.loading.container_specs import get_profile

    if not slots:
        raise ValueError("至少需要一个柜位")
    out: list[dict[str, Any]] = []
    for index, raw in enumerate(slots):
        if not isinstance(raw, dict):
            raise ValueError(f"柜位 {index} 配置格式非法")
        code = _slot_code(raw, index)
        try:
            spec = get_profile(code)
        except KeyError as exc:
            raise ValueError(f"柜型 {code!r} 不在权威柜型表中") from exc
        row: dict[str, Any] = {
            "slot": index,
            "code": code,
            "interior": {
                "length_mm": spec.internal_length_mm,
                "width_mm": spec.internal_width_mm,
                "height_mm": spec.internal_height_mm,
                "door_height_mm": spec.door_height_mm,
                "door_width_mm": getattr(spec, "door_width_mm", None),
            },
        }
        overrides = raw.get("overrides")
        if isinstance(overrides, dict):
            fields = set(spec.__dataclass_fields__)
            row["overrides"] = {k: v for k, v in overrides.items() if k in fields}
        out.append(row)
    return out


def _cargo_id(row: dict[str, Any]) -> str:
    return str(row.get("cargo_id") or row.get("package_id") or "")


def build_empty_snapshot(*, packages: list[dict[str, Any]],
                         slots: list[dict[str, Any]],
                         rule_snapshot: dict[str, Any],
                         parse_session_id: str | None = None,
                         file_name: str | None = None,
                         anchor: dict[str, Any] | None = None,
                         operator: str | None = None,
                         note: str | None = None) -> dict[str, Any]:
    """Build the snapshot of an empty manual plan.

    Every physical package is recorded once in ``cargo_packages`` (the master
    the server re-derives dimensions/weights from) and every bin starts with
    empty ``coords``.  The unplaced pool is shared across bins on purpose: in
    manual mode the user decides which bin a package goes into, so "unplaced"
    is a property of the plan, not of a particular container.
    """
    master: list[dict[str, Any]] = []
    seen: set[str] = set()
    skipped: list[dict[str, Any]] = []
    for row in packages:
        if not isinstance(row, dict):
            continue
        cid = _cargo_id(row)
        if not cid:
            continue
        if cid in seen:
            # 重复的 cargo_id 会让「移一件」变成「移一组」，宁可拒绝。
            raise ValueError(f"货物清单中出现重复的 cargo_id：{cid}")
        seen.add(cid)
        if not (row.get("length_mm") and row.get("width_mm") and row.get("height_mm")):
            # 缺三维的货可以留在清单里（用户能看到它），但它永远落不了位：
            # apply_placement 会以 CARGO_MISSING_DIMENSION 拒绝。这里先记下来，
            # 前端据此显示「不可落位」而不是让用户白拖一次。
            skipped.append({"cargo_id": cid,
                            "reason": "CARGO_MISSING_DIMENSION"})
        master.append(row)

    if not master:
        raise ValueError("该解析会话没有可用的货物记录")

    slot_rows = _validate_slots(slots)
    all_ids = [_cargo_id(r) for r in master]

    per_bin = []
    for slot in slot_rows:
        per_bin.append({
            "slot": slot["slot"],
            "code": slot["code"],
            "coords": [],
            "unplaced": list(all_ids),
            "placed": 0,
            "count": 0,
            "volume_m3": 0.0,
            "mass_kg": 0.0,
            "stack_height_mm": 0.0,
            "hard_errors": [],
            "customer_errors": [],
            "blocking_errors": [],
        })

    return {
        # 显式标注这是人工方案，不是求解结果。
        "mode": "MANUAL",
        "algorithm": "MANUAL_LOADING",
        "per_bin": per_bin,
        "cargo_packages": master,
        "container_slots": slot_rows,
        "rule_snapshot": rule_snapshot,
        "placed": 0,
        # 方案级共享未装池（校验器按柜看 unplaced，这里是给前端与报告用的真值）
        "unplaced": all_ids,
        "unplaceable": skipped,
        "source": {
            "parse_session_id": parse_session_id,
            "file_name": file_name,
        },
        "solve_anchor": anchor,
        "created_by": operator,
        "created_note": note,
        "manual_loading": {
            "schema": "V3.7-MANUAL-1",
            "package_count": len(all_ids),
            "slot_count": len(slot_rows),
            "placeable_count": len(all_ids) - len(skipped),
            # 空柜 Plan 从来没有被验证过：这里从一开始就写明，避免任何
            # 下游把「还没放完」误读成「已经通过」。
            "validated": False,
        },
    }


def summarize_snapshot(snapshot: dict[str, Any]) -> dict[str, Any]:
    """真实计数（服务端算，不信快照里的陈年字段）。

    ``per_bin.unplaced`` 在每个柜里都列出同一批未装货（见模块注释），
    直接求和会把一件货算成 N 件，所以计数一律在这里重新做。
    """
    master = snapshot.get("cargo_packages") or []
    total = len(master)
    placed_ids: list[str] = []
    per_bin: list[dict[str, Any]] = []
    for bin_row in snapshot.get("per_bin") or []:
        coords = bin_row.get("coords") or []
        ids = [str(c.get("cargo_id")) for c in coords]
        placed_ids.extend(ids)
        per_bin.append({
            "slot": int(bin_row.get("slot", 0)),
            "code": bin_row.get("code"),
            "placed": len(ids),
            "volume_m3": round(sum(
                float(c.get("length_mm") or 0) * float(c.get("width_mm") or 0)
                * float(c.get("height_mm") or 0) for c in coords) / 1e9, 3),
            "mass_kg": round(sum(float(c.get("mass_kg") or 0) for c in coords), 1),
            "stack_height_mm": round(max(
                [float(c.get("z") or 0) + float(c.get("height_mm") or 0) for c in coords],
                default=0.0), 0),
        })
    placed_set = set(placed_ids)
    unplaced = [str(r.get("cargo_id") or r.get("package_id")) for r in master
                if str(r.get("cargo_id") or r.get("package_id")) not in placed_set]
    return {
        "total_packages": total,
        "placed_packages": len(placed_set),
        "unplaced_packages": unplaced,
        "unplaced_count": len(unplaced),
        "per_bin": per_bin,
        "slot_count": len(snapshot.get("per_bin") or []),
    }
