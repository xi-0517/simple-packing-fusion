"""人工装柜：切换柜型（同一份方案换柜体规格）。

为什么需要单独一层
------------------
柜型不是界面上的一个标签，它是快照里 ``container_slots[].code`` 加一份
内部尺寸，Validator 读的就是它（``plan_authority._container_for``）。所以
"切换柜型"必须是一次真正的方案变更：换掉 code 与 interior，让所有已装
坐标在新柜体下重新判定，再追加一个新版本。

早先的实现只有创建时能选柜型，创建后界面上根本没有入口，后端也没有
端点——用户摆了半天想换柜，只能整份重做，"柜型切不了"就是这么来的。

设计原则（对应任务书 §六）
--------------------------
1. 先预检、后落库：``preview_switch`` 只算不写，把新柜型下每一件越界的
   货物、超载量、门高不匹配逐条列出来。
2. 绝不静默改坐标：预检只报告，不改任何 x/y/z。用户要换就整体换柜体，
   货物位置原样保留，越界由 Validator 如实判为不可行。
3. 绝不静默回退成旧柜型：写入失败就报错，界面上的柜型必须是快照里的值。
4. 追加新版本，不改历史：走 lifecycle 的 append-only 链。
"""
from __future__ import annotations

from typing import Any

#: 会让新柜型"不可行"的违规：几何越界与超载。
#: 门高是装入路径约束，不是静止状态的合法性，单列 advisory 让人看见但不
#: 阻断——倾斜入柜在业务上存在，系统不该替客户否定它。
BLOCKING_CODES = ("OUT_OF_CONTAINER", "OVER_PAYLOAD", "UNKNOWN_CONTAINER_CODE")
ADVISORY_CODES = ("DOOR_HEIGHT_EXCEEDED",)


def _num(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _interior_of(profile) -> dict[str, Any]:
    return {
        "length_mm": profile.internal_length_mm,
        "width_mm": profile.internal_width_mm,
        "height_mm": profile.internal_height_mm,
        "door_height_mm": profile.door_height_mm,
        "door_width_mm": profile.door_width_mm,
    }


def preview_switch(snapshot: dict[str, Any],
                   targets: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute what would happen if the plan used ``targets`` as its slots.

    ``targets`` is ``[{"slot": 0, "code": "20GP"}, ...]``.  Slots not named are
    left as they are.  Nothing is written and nothing is moved: every placed
    coordinate is judged against the new interior exactly where it stands.

    Returns a report with ``feasible``, per-slot ``changes`` and a flat list of
    ``violations`` carrying the axis and the overshoot in millimetres, so the
    UI can say "D3 超出柜门方向 320 mm" instead of a generic failure.
    """
    from app.services.loading.container_specs import get_profile

    bins = snapshot.get("per_bin") or []
    slots_in_snapshot = snapshot.get("container_slots") or []

    by_slot: dict[int, dict[str, Any]] = {}
    for index, raw in enumerate(slots_in_snapshot):
        if isinstance(raw, dict):
            by_slot[int(raw.get("slot", index))] = raw

    requested: dict[int, str] = {}
    for raw in targets:
        if not isinstance(raw, dict):
            continue
        try:
            slot_index = int(raw.get("slot"))
        except (TypeError, ValueError):
            continue
        code = str(raw.get("code") or "").strip()
        if code:
            requested[slot_index] = code

    violations: list[dict[str, Any]] = []
    changes: list[dict[str, Any]] = []

    for slot_index, code in sorted(requested.items()):
        current = by_slot.get(slot_index)
        if current is None:
            violations.append({
                "slot": slot_index, "code": "SLOT_NOT_IN_PLAN",
                "severity": "blocking",
                "detail": f"柜位 {slot_index + 1} 不在该方案中，不能指定柜型",
            })
            continue
        try:
            profile = get_profile(code)
        except KeyError:
            violations.append({
                "slot": slot_index, "code": "UNKNOWN_CONTAINER_CODE",
                "severity": "blocking",
                "detail": f"柜型 {code!r} 不在权威柜型表中（未核实规格不得使用）",
            })
            continue

        interior = _interior_of(profile)
        from_code = str(current.get("code") or "")
        changes.append({
            "slot": slot_index,
            "from": from_code,
            "to": code,
            "interior": interior,
            "name": getattr(profile, "name", code),
        })

        bin_row = next((b for b in bins if int(b.get("slot", -1)) == slot_index), None)
        coords = (bin_row or {}).get("coords") or []
        mass_total = 0.0

        for coord in coords:
            cargo_id = str(coord.get("cargo_id") or "")
            x, y, z = _num(coord.get("x")), _num(coord.get("y")), _num(coord.get("z"))
            length = _num(coord.get("length_mm"))
            width = _num(coord.get("width_mm"))
            height = _num(coord.get("height_mm"))
            mass = _num(coord.get("mass_kg"))
            mass_total += mass

            # 三个方向分别检查，报出"哪一头超了多少"，不是一句"放不下"。
            for axis, start, size, limit, label in (
                ("x", x, length, interior["length_mm"], "箱头/柜门方向"),
                ("y", y, width, interior["width_mm"], "左右方向"),
                ("z", z, height, interior["height_mm"], "高度方向"),
            ):
                overshoot = (start + size) - limit
                if overshoot > 1e-6:
                    violations.append({
                        "slot": slot_index, "cargo_id": cargo_id,
                        "code": "OUT_OF_CONTAINER", "severity": "blocking",
                        "axis": axis, "overshoot_mm": round(overshoot, 1),
                        "detail": (f"{cargo_id} 在{label}超出 {code} 内部尺寸 "
                                   f"{round(overshoot, 1)} mm"),
                    })
                elif start < -1e-6:
                    violations.append({
                        "slot": slot_index, "cargo_id": cargo_id,
                        "code": "OUT_OF_CONTAINER", "severity": "blocking",
                        "axis": axis, "overshoot_mm": round(-start, 1),
                        "detail": (f"{cargo_id} 的{label}起点为负 "
                                   f"({round(start, 1)} mm)"),
                    })

            # 门高：单件高于门洞，静止状态不违法，但正着推不进去。
            door_h = _num(interior.get("door_height_mm"))
            if door_h and height > door_h + 1e-6:
                violations.append({
                    "slot": slot_index, "cargo_id": cargo_id,
                    "code": "DOOR_HEIGHT_EXCEEDED", "severity": "advisory",
                    "overshoot_mm": round(height - door_h, 1),
                    "detail": (f"{cargo_id} 高 {height:g} mm，超过 {code} 门高 "
                               f"{door_h:g} mm（需倾斜入柜或换柜型）"),
                })

        payload_limit = _num(getattr(profile, "max_payload_kg", 0))
        if payload_limit and mass_total > payload_limit + 1e-6:
            violations.append({
                "slot": slot_index, "code": "OVER_PAYLOAD", "severity": "blocking",
                "overshoot_kg": round(mass_total - payload_limit, 1),
                "detail": (f"柜 {slot_index + 1} 已装总重 {round(mass_total, 1)} kg，"
                           f"超过 {code} 载重上限 {payload_limit:g} kg"),
            })

    blocking = [v for v in violations if v.get("severity") == "blocking"]
    advisory = [v for v in violations if v.get("severity") != "blocking"]
    return {
        "feasible": not blocking and bool(changes),
        "changes": changes,
        "violations": violations,
        "blocking": blocking,
        "advisory": advisory,
        "counts": {
            "slots_changed": len(changes),
            "blocking": len(blocking),
            "advisory": len(advisory),
            "cargo_affected": len({v.get("cargo_id") for v in blocking if v.get("cargo_id")}),
        },
    }


def apply_switch(snapshot: dict[str, Any],
                 targets: list[dict[str, Any]]) -> dict[str, Any]:
    """Return a copy of ``snapshot`` with the requested slots re-specced.

    Only ``container_slots``/``per_bin.code`` change.  Coordinates are copied
    verbatim: a container swap is not a re-solve, and silently nudging cargo
    would turn a user decision into an unexplained coordinate change.
    """
    from app.services.loading.container_specs import get_profile

    import copy

    edited = copy.deepcopy(snapshot)
    slots = edited.get("container_slots") or []
    by_slot = {int(s.get("slot", i)): s for i, s in enumerate(slots) if isinstance(s, dict)}

    for raw in targets:
        if not isinstance(raw, dict):
            continue
        try:
            slot_index = int(raw.get("slot"))
        except (TypeError, ValueError):
            continue
        code = str(raw.get("code") or "").strip()
        if not code:
            continue
        profile = get_profile(code)
        row = by_slot.get(slot_index)
        if row is None:
            continue
        row["code"] = code
        row["interior"] = _interior_of(profile)
        for bin_row in edited.get("per_bin") or []:
            if int(bin_row.get("slot", -1)) == slot_index:
                bin_row["code"] = code

    # 立面记录：谁在什么时候把哪个柜位换成了什么，写进快照本身，
    # 这样即使只看快照也能解释"为什么柜型变了"。
    history = edited.setdefault("container_switch_history", [])
    if isinstance(history, list):
        for raw in targets:
            if not isinstance(raw, dict):
                continue
            try:
                slot_index = int(raw.get("slot"))
            except (TypeError, ValueError):
                continue
            code = str(raw.get("code") or "").strip()
            if code:
                history.append({"slot": slot_index, "code": code})
    return edited
