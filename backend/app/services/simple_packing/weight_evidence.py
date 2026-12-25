"""Gate V4.1-E — G.W. / N.W. traceability + top-load evidence history.

Read-only, pure functions.  This module NEVER promotes a weight class and NEVER
unblocks a plan: it only assembles an honest, report-ready picture of what the
source actually declared and what evidence is still missing.

Design rules (Gate V4.1-E §10):
  * G.W. source is traceable (weight_source / gross_weight_basis / weight_note);
  * N.W. is kept independently — it is never presented as a verified G.W.;
  * unknown-source weight stays UNKNOWN (classify() decides, we do not guess);
  * top-load evidence is linked to the packages it covers;
  * state changes are append-only history (never overwrite);
  * missing evidence => CONDITIONAL / BLOCKED with an explicit reason.
"""
from __future__ import annotations

from typing import Any

from ..loading import weight_semantics as wsem
from .top_load_evidence import (
    BLOCKED, PENDING, VERIFIED, status_of, verified_flag, describe as describe_evidence,
)

STATE_VERSION = "V4.1-E1"


def weight_trace(package: Any) -> dict[str, Any]:
    """One package's weight facts, with N.W. kept separate from G.W."""
    basis = wsem.classify(package)
    verified_gross = wsem.is_verified_gross(basis)
    gross = getattr(package, "gross_weight_kg", None)
    net = getattr(package, "net_weight_kg", None)
    return {
        "package_id": str(getattr(package, "package_id", None)
                          or getattr(package, "cargo_id", "") or ""),
        "weight_class": basis,
        "weight_label": wsem.label(basis, short=True),
        "verified_gross": verified_gross,
        # G.W. only when the source actually declared one; otherwise None even
        # if a number happens to sit in the gross field (net-only case).
        "gross_weight_kg": float(gross) if (verified_gross and gross is not None) else None,
        # N.W. independent — always its own field, never merged into G.W.
        # Some source rows put a net figure in the gross column while declaring
        # a net basis; classify() already knows it is NET, so read the real net
        # magnitude from that column rather than dropping it.
        "net_weight_kg": (
            float(net) if net is not None
            else (float(gross) if (gross is not None and basis in wsem.NET_LIKE) else None)
        ),
        "planning_mass_kg": wsem.planning_mass(package),
        "weight_source": getattr(package, "weight_source", None),
        "gross_weight_basis": getattr(package, "gross_weight_basis", None),
        "weight_note": getattr(package, "weight_note", None),
    }


def summarise_weights(packages: list[Any]) -> dict[str, Any]:
    """Count verified / net-only / unknown weights with source traceability."""
    traces = [weight_trace(p) for p in packages]
    verified = [t for t in traces if t["verified_gross"]]
    net_only = [t for t in traces if not t["verified_gross"]
                and t["net_weight_kg"] is not None]
    unknown = [t for t in traces if not t["verified_gross"]
               and t["net_weight_kg"] is None]
    sourced = [t for t in verified if t["weight_source"]]
    return {
        "version": STATE_VERSION,
        "total": len(traces),
        "verified_gross_count": len(verified),
        "net_only_count": len(net_only),
        "unknown_count": len(unknown),
        "verified_gross_with_source_count": len(sourced),
        "delivery_mass_gate_open": bool(len(verified) == len(traces) > 0),
        "trace": traces,
    }


def append_state_change(history: list[dict[str, Any]] | None, *, from_state: str,
                        to_state: str, by: str, at: str,
                        reason: str = "") -> list[dict[str, Any]]:
    """Append-only evidence state transition.  Returns a NEW list; never mutates."""
    out = [dict(h) for h in (history or [])]
    out.append({
        "seq": len(out) + 1,
        "from_state": from_state,
        "to_state": to_state,
        "by": by,
        "at": at,
        "reason": reason,
    })
    return out


def blockers(packages: list[Any], evidence: dict[str, Any] | None,
             *, related_package_ids: list[str] | None = None) -> dict[str, Any]:
    """Report-ready blocker summary: weight + top-load evidence, no forgery."""
    ws = summarise_weights(packages)
    ev = describe_evidence(evidence)
    covered = related_package_ids or [t["package_id"] for t in ws["trace"]]
    ev_verified = verified_flag(evidence, package_ids=covered)
    reasons: list[str] = []
    if ws["unknown_count"]:
        reasons.append(f"{ws['unknown_count']} 件重量来源未知（UNKNOWN），不得推断为 G.W.")
    if ws["net_only_count"]:
        reasons.append(f"{ws['net_only_count']} 件仅有 N.W.，独立保留但不得冒充已确认 G.W.")
    if not ws["delivery_mass_gate_open"]:
        reasons.append("未取得全部已确认 G.W.，承重结论只能 CONDITIONAL / BLOCKED")
    if not ev_verified:
        reasons.append(
            f"顶载证据状态 {ev.get('state', BLOCKED)}，未核验或审批/范围不完整，"
            "不得认定承压合格"
        )
    return {
        "version": STATE_VERSION,
        "weight": {k: v for k, v in ws.items() if k != "trace"},
        "top_load_evidence": ev,
        "top_load_verified": ev_verified,
        "evidence_state": status_of(evidence),
        "blocked": bool(reasons),
        "blocking_reasons": reasons,
        "conclusion": (
            "BLOCKED/CONDITIONAL：缺 G.W. 或顶载证据，禁止生成完整承重通过结论；"
            "几何试排与 Shadow 研究不受影响。"
            if reasons else "质量与顶载证据齐备（仍需生产 Validator 最终裁决）。"
        ),
    }
