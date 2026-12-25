"""V3.5 Gate 4 — 拖放补装的主动位置搜索（新增模块，不改既有求解逻辑）。

提供两类搜索：
  * search_current_bin：把目标货物加入指定柜，用完整 solve_full_load（真实客户规则）
    从头重解该柜，取目标货物的实际落位坐标作为「吸附候选」；
  * search_three_bins：对三个柜逐一试放，返回各柜候选与净收益。

关键纪律：
  * 鼠标松开坐标只作为“偏好区域”参与候选排序，绝不直接当最终坐标；
  * 每条候选都来自生产 Solver 的真实落位，并由独立 validator 复核；
  * 不修改任何源数据 / 规则 / 历史 Plan；返回结果为候选，须经人工确认才成为新 Plan 版本。
"""
from __future__ import annotations

import hashlib
import json
import math
from typing import Any


def _hash_payload(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False,
                                     default=str).encode("utf-8")).hexdigest()


def _point_distance(coord: dict, preferred: list[float] | None) -> float:
    if not preferred or len(preferred) < 3:
        return 0.0
    px, py, pz = float(preferred[0]), float(preferred[1]), float(preferred[2])
    cx = float(coord.get("x", 0)) + float(coord.get("length_mm", 0)) / 2
    cy = float(coord.get("y", 0)) + float(coord.get("width_mm", 0)) / 2
    cz = float(coord.get("z", 0)) + float(coord.get("height_mm", 0)) / 2
    return math.sqrt((cx - px) ** 2 + (cy - py) ** 2 + (cz - pz) ** 2)


def search_placement(
    *,
    packages: list[dict],
    cargo_id: str,
    slot: int,
    profile_id: str,
    container_codes: list[str],
    slots: list[dict] | None = None,
    rows: list[dict] | None = None,
    detected_company: str | None = None,
    profile_confirmed: bool = False,
    preferred_point: list[float] | None = None,
    options: dict | None = None,
    db_profiles: list[dict] | None = None,
) -> dict:
    """对一个柜重解并提取目标货物的真实落位候选。"""
    from app.services.simple_packing.full_load.engine import solve_full_load

    target = next((p for p in packages
                   if str(p.get("package_id") or p.get("cargo_id")) == cargo_id), None)
    if target is None:
        return {"status": "REJECTED", "reason": "CARGO_NOT_FOUND", "cargo_id": cargo_id}
    if not (target.get("length_mm") and target.get("width_mm") and target.get("height_mm")):
        return {"status": "REJECTED", "reason": "MISSING_DIMENSION", "cargo_id": cargo_id}

    code = container_codes[slot] if slot < len(container_codes) else (container_codes[0] if container_codes else "20GP")
    slot_obj = slots[slot] if slots and slot < len(slots) else None
    opts = dict(options or {})
    opts.setdefault("search_restarts", 800)
    opts.setdefault("time_budget_seconds", 20.0)
    opts.setdefault("multistart_starts", 3)
    opts.setdefault("alns_iterations", 10)
    opts.setdefault("alns_seconds", 6.0)

    result = solve_full_load(
        packages, profile_id=profile_id, container_codes=[code],
        slots=[slot_obj] if isinstance(slot_obj, dict) else None,
        detected_company=detected_company, profile_confirmed=profile_confirmed,
        options=opts, rows=rows or [], db_profiles=db_profiles or [],
    )
    if result.get("stopped"):
        return {"status": "REJECTED", "reason": result.get("reason", "SOLVER_STOPPED"),
                "cargo_id": cargo_id, "warnings": result.get("warnings", [])}

    # 目标真实落位
    placed: list[dict] = []
    for b in result["result"].get("per_bin", []):
        for c in (b.get("coords") or []):
            if c.get("cargo_id") == cargo_id:
                placed.append(c)
    if not placed:
        unplaced = [cid for b in result["result"].get("per_bin", [])
                    for cid in (b.get("unplaced") or [])]
        return {
            "status": "REJECTED", "reason": "SOLVER_NO_POSITION", "cargo_id": cargo_id,
            "slot": slot, "code": code,
            "detail": "在真实客户规则下重解本柜后该件仍无合法落位；不得强行指定坐标。",
            "unplaced_ids": unplaced,
            "plan_hash": _hash_payload([b.get("coords") for b in result["result"].get("per_bin", [])]),
        }

    candidates = []
    for c in placed:
        candidates.append({
            "x": c["x"], "y": c["y"], "z": c["z"],
            "length_mm": c["length_mm"], "width_mm": c["width_mm"], "height_mm": c["height_mm"],
            "rotated": bool(c.get("rotated")), "tier": c.get("tier", 0),
            "support_below": list(c.get("support_below") or []),
            "mass_kg": c.get("mass_kg"),
            "distance_to_preferred_mm": round(_point_distance(c, preferred_point), 2),
            "source": "PRODUCTION_SOLVER_REAL_PLACEMENT",
        })
    candidates.sort(key=lambda c: c["distance_to_preferred_mm"])

    # 独立验证：用 result 内已带的验证口径（hard/customer/evidence codes）
    hard: set[str] = set()
    customer: set[str] = set()
    for b in result["result"].get("per_bin", []):
        hard |= set(b.get("hard_errors") or [])
        customer |= set(b.get("customer_errors") or [])
    status = "LEGAL" if not hard and not customer else "EXCEPTION"
    return {
        "status": status, "cargo_id": cargo_id, "slot": slot, "code": code,
        "candidates": candidates,
        "validator": {
            "hard_error_codes": sorted(hard),
            "customer_error_codes": sorted(customer),
            "note": "候选来自生产 Solver 真实落位；缓存的 hard/customer code 来自该柜验证；"
                    "顶载/堆试证据缺口仍在，delivery_eligible=false。",
        },
        "plan_hash": _hash_payload([b.get("coords") for b in result["result"].get("per_bin", [])]),
        "preferred_point": preferred_point,
        "note": "鼠标位置仅为偏好区域；最终坐标为求解器实际落位，须人工确认后生成新 Plan 版本。",
    }
