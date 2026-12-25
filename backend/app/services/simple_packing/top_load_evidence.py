"""V4 Phase A1 — top-load evidence model (safe by default).

Why this module exists
----------------------
The plan lifecycle reads ``top_load_evidence_verified`` as the gate that turns
a geometrically-feasible, physically-safe layout into a *delivery-eligible*
plan.  Before V4 the flag was either hard-coded ``False`` (report path) or taken
verbatim from the caller (validate path) — the latter is a forgery channel: any
client could POST ``{"top_load_evidence_verified": true}`` and mint a plan that
claims its stacking loads were proven safe.

This module gives the flag an honest data model without inventing a credential
the system cannot actually verify:

* Evidence is a *record*: source object (which cargo/which stack), recorded by
  whom, when, approval state, and the scope it covers.
* State is a small machine: ``BLOCKED`` -> ``PENDING`` -> ``VERIFIED``.  Only a
  record that is both ``VERIFIED`` and carries an approver may be promoted.
* ``verified_flag(...)`` is the ONLY function allowed to produce the boolean
  the lifecycle consumes.  With no evidence, or unapproved evidence, it returns
  ``False`` — the conservative, honest answer.

There is deliberately **no** "one click to confirm" API here.  Approving a
top-load claim is a business/engineering decision that needs a real approver
identity and a real evidence artifact; until the host system supplies both, the
state stays BLOCKED and the plan stays CONDITIONAL.  That is not a defect to be
patched with a default True — it is the correct answer to "do we have proof?".
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

#: No evidence artifact at all.  The default for every plan created today.
BLOCKED = "BLOCKED"
#: Evidence artifact captured but not yet approved by a responsible person.
PENDING = "PENDING"
#: A real approver signed off a real artifact within its declared scope.
VERIFIED = "VERIFIED"

_ALL_STATES = frozenset({BLOCKED, PENDING, VERIFIED})


@dataclass
class TopLoadEvidence:
    """One verifiable claim that a stack may carry the load placed on it."""

    #: What proves it: e.g. "product spec sheet p.3", "manufacturer max_stack_load=600kg".
    source_object: str
    #: Who recorded the evidence (operator identity, not a free-text guess).
    recorded_by: str
    recorded_at: str
    #: The authoritative approver identity.  Empty means nobody approved it.
    approved_by: str = ""
    approved_at: str = ""
    state: str = BLOCKED
    #: Which cargos / rule ids this evidence covers; empty = no coverage claimed.
    scope_package_ids: list[str] = field(default_factory=list)
    scope_rule_ids: list[str] = field(default_factory=list)
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_object": self.source_object,
            "recorded_by": self.recorded_by,
            "recorded_at": self.recorded_at,
            "approved_by": self.approved_by,
            "approved_at": self.approved_at,
            "state": self.state,
            "scope_package_ids": list(self.scope_package_ids),
            "scope_rule_ids": list(self.scope_rule_ids),
            "note": self.note,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> TopLoadEvidence | None:
        if not isinstance(data, dict) or not data:
            return None
        state = str(data.get("state") or BLOCKED)
        if state not in _ALL_STATES:
            state = BLOCKED
        return cls(
            source_object=str(data.get("source_object") or ""),
            recorded_by=str(data.get("recorded_by") or ""),
            recorded_at=str(data.get("recorded_at") or ""),
            approved_by=str(data.get("approved_by") or ""),
            approved_at=str(data.get("approved_at") or ""),
            state=state,
            scope_package_ids=[str(x) for x in (data.get("scope_package_ids") or [])],
            scope_rule_ids=[str(x) for x in (data.get("scope_rule_ids") or [])],
            note=str(data.get("note") or ""),
        )

    def is_approvable(self) -> bool:
        """Whether this record could ever be promoted (structural check only).

        A real promotion still requires the host system to supply a verified
        approver identity; this method never fabricates one.
        """
        return bool(self.source_object.strip() and self.recorded_by.strip())


def verified_flag(evidence: dict[str, Any] | TopLoadEvidence | None,
                  *, package_ids: list[str] | None = None) -> bool:
    """The only sanctioned producer of ``top_load_evidence_verified``.

    Returns True only when every condition holds:
      * an evidence record exists, is structurally approvable;
      * its state is VERIFIED;
      * it carries a real approver identity and approval timestamp;
      * if ``package_ids`` is given, the evidence scope covers all of them.

    Anything less — including a caller-supplied
    ``{"top_load_evidence_verified": true}`` with no evidence record — returns
    False.  Absence of proof is not proof of safety.
    """
    rec = evidence if isinstance(evidence, TopLoadEvidence) else TopLoadEvidence.from_dict(evidence)
    if rec is None or not rec.is_approvable():
        return False
    if rec.state != VERIFIED:
        return False
    if not rec.approved_by.strip() or not rec.approved_at.strip():
        return False
    if package_ids:
        covered = set(rec.scope_package_ids)
        if any(str(p) not in covered for p in package_ids):
            return False
    return True


def status_of(evidence: dict[str, Any] | TopLoadEvidence | None) -> str:
    """Human-readable evidence status, default BLOCKED."""
    rec = evidence if isinstance(evidence, TopLoadEvidence) else TopLoadEvidence.from_dict(evidence)
    return rec.state if rec else BLOCKED


def describe(evidence: dict[str, Any] | TopLoadEvidence | None) -> dict[str, Any]:
    """A report/UI-safe description that never overstates the verdict."""
    rec = evidence if isinstance(evidence, TopLoadEvidence) else TopLoadEvidence.from_dict(evidence)
    if rec is None:
        return {
            "state": BLOCKED,
            "verified": False,
            "message": "无顶载证据：不得认定承压合格，方案保持 CONDITIONAL。",
        }
    return {
        "state": rec.state,
        "verified": verified_flag(rec),
        "source_object": rec.source_object,
        "recorded_by": rec.recorded_by,
        "approved_by": rec.approved_by or None,
        "scope_package_ids": list(rec.scope_package_ids),
        "message": (
            "顶载证据已核验。" if verified_flag(rec)
            else "顶载证据未核验或审批不完整：不得认定承压合格。"
        ),
    }
