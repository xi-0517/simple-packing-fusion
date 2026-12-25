"""V4 Phase D7 — lab-draft conflict logic (pure, DB-agnostic).

A draft is a working copy of a 3D lab session.  It is NEVER a formal plan and
can never be confirmed into one.  The only security-relevant behaviour here is
*conflict detection*: a draft saved against plan hash/revision H must not be
silently restored onto a plan that has since moved to H'.

This module holds the pure comparison; the API layer persists it.
"""
from __future__ import annotations

from typing import Any

CONFLICT = "CONFLICT"
CLEAN = "CLEAN"
UNKNOWN = "UNKNOWN"


def compare_plan_identity(
    draft: dict[str, Any],
    live_plan: dict[str, Any] | None,
) -> dict[str, Any]:
    """Compare a draft's recorded plan identity with the live plan.

    Returns a structured verdict; the caller must surface CONFLICT/UNKNOWN to
    the user and must NOT auto-apply a draft in those states.
    """
    d_id = str(draft.get("plan_id") or "")
    d_hash = draft.get("plan_hash")
    d_rev = draft.get("plan_revision")
    if live_plan is None:
        return {
            "status": CONFLICT,
            "reason": "PLAN_MISSING",
            "message": "原正式方案已不存在，草稿不能恢复；请基于新方案重新打开实验室。",
        }
    l_id = str(live_plan.get("id") or live_plan.get("plan_id") or "")
    l_hash = live_plan.get("plan_hash")
    l_rev = live_plan.get("revision")
    if d_id and l_id and d_id != l_id:
        return {
            "status": CONFLICT, "reason": "PLAN_ID_MISMATCH",
            "message": "草稿对应的正式方案与当前方案不同，禁止恢复。",
        }
    # A draft with no recorded hash is legacy/unknown — never assume clean.
    if not d_hash or not l_hash:
        return {
            "status": UNKNOWN, "reason": "HASH_UNAVAILABLE",
            "message": "无法比对方案版本（缺少 Hash），草稿恢复需人工确认。",
        }
    if str(d_hash) != str(l_hash):
        return {
            "status": CONFLICT, "reason": "PLAN_HASH_CHANGED",
            "message": "正式方案已变更（Hash 不同），草稿与之冲突，不能覆盖。",
            "draft_hash": str(d_hash)[:12], "live_hash": str(l_hash)[:12],
        }
    if d_rev is not None and l_rev is not None and int(d_rev) != int(l_rev):
        return {
            "status": CONFLICT, "reason": "PLAN_REVISION_CHANGED",
            "message": "正式方案 revision 已变化，草稿与之冲突，不能覆盖。",
            "draft_revision": d_rev, "live_revision": l_rev,
        }
    return {"status": CLEAN, "reason": "MATCH", "message": "草稿与正式方案版本一致，可恢复。"}
