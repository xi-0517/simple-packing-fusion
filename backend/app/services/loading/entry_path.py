"""Gate 2D: door aperture and straight horizontal entry-path check.

SCOPE -- read carefully; this is deliberately narrow and honest:

The ONLY loading manoeuvre modelled is a RIGID, AXIS-ALIGNED, STRAIGHT
HORIZONTAL push along -x from the door plane into the final coordinates, with
the cargo kept in its FINAL orientation (no tilt, no rotation during travel,
no forklift manoeuvre, no pallet turn, no vertical drop modelled).

* If a cargo needs any unmodelled manoeuvre to pass, it is NOT marked PASS.
  It is BLOCKED (proven blocked under the modelled straight push) or
  UNVERIFIED (the straight push is clear, but a real reach/tilt/forklift
  requirement has not been assessed).  Nothing here certifies an executable
  loading plan.
* Door aperture uses the REAL door_width_mm / door_height_mm, never the
  internal dimensions.
* Sweep collision is checked against cargo placed EARLIER in the loading order;
  the same support-before-child order as plan_service._loading_order is kept,
  so a support dependency cannot be inverted.
* Additive only: returns a report; never moves, reorders or mutates placements.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable

from .container_specs import ContainerProfile
from .solver import Placement

MODULE_VERSION = "2D.0"

GEOMETRY_FIT = "GEOMETRY_FIT"
ENTRY_PATH_PASS = "ENTRY_PATH_PASS"
ENTRY_PATH_BLOCKED = "ENTRY_PATH_BLOCKED"
ENTRY_PATH_UNVERIFIED = "ENTRY_PATH_UNVERIFIED"

_EPS = 1e-6


@dataclass(frozen=True)
class EntryOptions:
    """Limits for the additive report; no runtime-time-based acceptance."""

    max_sweep_checks: int = 2_000_000
    consider_forklift_clearance: bool = False
    consider_tilt: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {"max_sweep_checks": self.max_sweep_checks,
                "consider_forklift_clearance": self.consider_forklift_clearance,
                "consider_tilt": self.consider_tilt}


def _loading_order(placements: list[Placement]) -> list[Placement]:
    """Reuse the exact support-first, front-first order of plan_service."""
    by_id = {p.cargo_id: p for p in placements}
    ordered: list[Placement] = []
    placed: set[str] = set()
    remaining = list(placements)
    while remaining:
        ready = [p for p in remaining
                 if all(sid in placed for sid in p.support_below if sid in by_id)]
        if not ready:
            ready = list(remaining)
        ready.sort(key=lambda p: (p.x, p.y, p.z, p.tier, p.cargo_id))
        chosen = ready[0]
        ordered.append(chosen)
        placed.add(chosen.cargo_id)
        remaining.remove(chosen)
    return ordered


def _sweep_hits(a: Placement, b: Placement, door_x_mm: float) -> bool:
    """Correct swept-box AABB test from target x to the door plane."""
    swept_x0 = a.x
    swept_x1 = door_x_mm
    return (
        swept_x0 < b.x + b.length_mm - _EPS
        and b.x < swept_x1 - _EPS
        and a.y < b.y + b.width_mm - _EPS
        and b.y < a.y + a.width_mm - _EPS
        and a.z < b.z + b.height_mm - _EPS
        and b.z < a.z + a.height_mm - _EPS
    )


def check_entry_path(
    placements: Iterable[Placement],
    container: ContainerProfile,
    options: EntryOptions | None = None,
    order: list[str] | None = None,
) -> dict[str, Any]:
    """Analyse entry feasibility for a FIXED placement set.  Read-only.

    ``order`` is an optional explicit cargo_id sequence (e.g. a proposed loading
    order to audit).  When omitted, the same front-to-door, support-first order
    as ``plan_service`` is used.  Supplying a bad order is how a "loaded first,
    now blocked" sequence error is surfaced.
    """
    opts = options or EntryOptions()
    all_placements = list(placements)
    if order is None:
        ordered = _loading_order(all_placements)
    else:
        by_id = {p.cargo_id: p for p in all_placements}
        ordered = [by_id[cid] for cid in order if cid in by_id]
        ordered += [p for p in all_placements if p.cargo_id not in set(order)]
    placed_earlier: list[Placement] = []
    door_x = float(container.internal_length_mm)
    results: list[dict[str, Any]] = []
    checks = 0
    budget_hit = False

    for seq, pl in enumerate(ordered, start=1):
        report: dict[str, Any] = {
            "sequence": seq,
            "cargo_id": pl.cargo_id,
            "door_fit": None,
            "support_order_ok": True,
            "blocking_cargo_ids": [],
            "state": ENTRY_PATH_UNVERIFIED,
            "reason": "",
        }
        # 1) Real door aperture, in the FINAL orientation only.
        fits_door = (
            pl.width_mm <= float(container.door_width_mm) + _EPS
            and pl.height_mm <= float(container.door_height_mm) + _EPS
            and pl.width_mm > 0 and pl.height_mm > 0
        )
        report["door_fit"] = {
            "fits": fits_door,
            "width_mm": pl.width_mm, "door_width_mm": container.door_width_mm,
            "height_mm": pl.height_mm, "door_height_mm": container.door_height_mm,
        }
        # 2) Support must be placed before the dependent cargo.
        earlier_ids = {p.cargo_id for p in placed_earlier}
        unsupported = [sid for sid in pl.support_below if sid not in earlier_ids]
        report["support_order_ok"] = not unsupported

        if not fits_door:
            report["state"] = ENTRY_PATH_BLOCKED
            report["reason"] = "最终朝向的横截面超过真实门洞净宽/净高"
        elif unsupported:
            report["state"] = ENTRY_PATH_BLOCKED
            report["reason"] = f"支撑依赖货物尚未装入：{unsupported}"
        else:
            blockers: list[str] = []
            for earlier in placed_earlier:
                checks += 1
                if checks > opts.max_sweep_checks:
                    budget_hit = True
                    break
                if _sweep_hits(pl, earlier, door_x):
                    blockers.append(earlier.cargo_id)
            report["blocking_cargo_ids"] = sorted(set(blockers))
            if blockers:
                report["state"] = ENTRY_PATH_BLOCKED
                report["reason"] = "直线水平进入的扫掠体与已装货物相交"
            elif opts.consider_forklift_clearance or opts.consider_tilt:
                report["state"] = ENTRY_PATH_UNVERIFIED
                report["reason"] = "请求了叉车/倾斜作业，但本模块未建模该动作，不能判为通过"
            else:
                # PASS applies ONLY to the modelled rigid straight horizontal
                # push.  Sea-transport stability / lashing is a separate
                # human-confirmation item and is never covered by this state.
                report["state"] = ENTRY_PATH_PASS
                report["reason"] = (
                    "刚性水平直线推入的扫掠体无阻挡且横截面通过门洞；"
                    "仅对该建模动作成立，不含叉车作业/倾斜/海运动态稳定性与绑扎")
        results.append(report)
        placed_earlier.append(pl)

    counts = {
        GEOMETRY_FIT: sum(1 for r in results if r["state"] == GEOMETRY_FIT),
        ENTRY_PATH_PASS: sum(1 for r in results if r["state"] == ENTRY_PATH_PASS),
        ENTRY_PATH_BLOCKED: sum(1 for r in results if r["state"] == ENTRY_PATH_BLOCKED),
        ENTRY_PATH_UNVERIFIED: sum(1 for r in results
                                   if r["state"] == ENTRY_PATH_UNVERIFIED),
    }
    return {
        "module_version": MODULE_VERSION,
        "status": "ANALYSED",
        "manoeuvre_model": "RIGID_AXIS_ALIGNED_STRAIGHT_HORIZONTAL_PUSH",
        "unmodelled": [
            "倾斜进入", "叉车/托盘回转", "垂直下落", "人工搬运可达性",
            "现场绑扎与海运动态稳定性",
        ],
        "door_basis": "container.door_width_mm / door_height_mm (final orientation)",
        "loading_order": [r["cargo_id"] for r in results],
        "items": results,
        "counts": counts,
        "budget": {"limits": opts.to_dict(), "sweep_checks": checks,
                   "budget_hit": budget_hit},
        "notes": [
            "ENTRY_PATH_PASS 仅对建模的刚性水平直线推入成立，不代表海运绑扎/动态稳定性合格。",
            "GEOMETRY_FIT 表示几何可放入，与门径无关。",
            "本检查不修改任何 placement，也不重排装载顺序。",
            "海运动态稳定性与绑扎始终需要人工工程确认，本模块不作认证。",
        ],
    }
