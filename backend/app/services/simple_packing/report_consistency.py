"""V4 Phase E1 — report vs authoritative Plan consistency (pure, reusable).

The export endpoint already guards this inline (plan_hash + byte-exact snapshot
comparison).  This module extracts that logic into a testable pure function so
it can be reused by CI and by any future report entry point, without weakening
the inline guard.  It never generates a report; it only decides whether a
frozen report payload is faithful to the authoritative plan.
"""
from __future__ import annotations

import json
from typing import Any

CLEAN = "CLEAN"
MISMATCH = "MISMATCH"


def _canon(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)


def check_report_consistency(
    frozen: dict[str, Any],
    authoritative: dict[str, Any],
    *,
    require_state: str | None = "CONFIRMED_PLAN",
) -> dict[str, Any]:
    """Compare a frozen report payload with the authoritative plan record.

    Returns CLEAN only when: state (if required) matches, plan_hash matches, and
    the supplied snapshot is byte-identical to the authoritative snapshot.
    Multiple mismatches are reported together so a caller cannot act on a
    partial pass.
    """
    issues: list[dict[str, str]] = []

    state = str(authoritative.get("state") or "")
    if require_state and state != require_state:
        issues.append({
            "code": "REPORT_REQUIRES_CONFIRMED_PLAN",
            "message": f"报告只能由 {require_state} 生成，当前={state or '未确认'}",
        })

    auth_hash = str(authoritative.get("plan_hash") or "")
    frozen_hash = str(frozen.get("plan_hash") or "")
    if frozen_hash != auth_hash:
        issues.append({
            "code": "FROZEN_PLAN_HASH_MISMATCH",
            "message": "冻结快照 Hash 与正式方案不一致",
        })

    supplied = frozen.get("plan_snapshot")
    if supplied is not None:
        if _canon(supplied) != _canon(authoritative.get("snapshot")):
            issues.append({
                "code": "FROZEN_PLAN_SNAPSHOT_MISMATCH",
                "message": "冻结快照内容与正式方案不一致",
            })

    # Package conservation between the authoritative snapshot's cargo master and
    # its placed coords (a frozen payload may omit plan_snapshot; this check
    # still validates the authoritative record itself).
    snap = authoritative.get("snapshot") or {}
    master = [str(c.get("cargo_id")) for c in (snap.get("cargo_packages") or [])]
    placed: list[str] = []
    for bin_row in snap.get("per_bin") or []:
        placed.extend(str(c.get("cargo_id")) for c in (bin_row.get("coords") or []))
    unplaced: list[str] = []
    seen_unplaced: set[str] = set()
    for bin_row in snap.get("per_bin") or []:
        for u in (bin_row.get("unplaced") or []):
            cid = str(u.get("cargo_id"))
            if cid not in seen_unplaced:
                unplaced.append(cid)
                seen_unplaced.add(cid)
    accounted = set(placed) | set(unplaced)
    if len(placed) != len(set(placed)):
        issues.append({"code": "REPORT_DUPLICATE_PLACEMENT",
                       "message": "正式方案快照存在重复落位"})
    missing = sorted(set(master) - accounted)
    if missing:
        issues.append({"code": "REPORT_CARGO_LOST",
                       "message": f"正式方案有 {len(missing)} 件货未出现在已装/未装清单"})
    foreign = sorted(accounted - set(master))
    if foreign:
        issues.append({"code": "REPORT_FOREIGN_CARGO",
                       "message": f"正式方案出现 {len(foreign)} 件来源不明货物"})

    return {
        "status": CLEAN if not issues else MISMATCH,
        "issues": issues,
        "plan_hash": auth_hash,
        "package_count": len(master),
        "placed_count": len(placed),
        "unplaced_count": len(unplaced),
    }
