"""V3.0 P2: stable content hash for a canonical loading plan.

The hash is a fingerprint of the VERIFIED final plan content -- the same data
that drives diagrams and every export.  It is deliberately computed from a
canonical subset of stable fields only:

* NO record id / UUID, name, revision, created_at / updated_at;
* NO export-time timestamps (``generated_at``) or file paths;
* YES container geometry, final placements, unplaced, manifest, status,
  strategy / conditions, loading order, stack groups, summary, validation and
  quality verdicts, plus the additive P1 candidate selection.

Two plans built from the same inputs and rules produce the SAME hash; reloading
a saved plan and re-hashing its plan_json reproduces the stored hash (proving
no coordinate drift).  A saved plan whose plan_json is tampered with no longer
matches its stored hash.

Usage::

    digest = compute_plan_hash(plan)
    plan["plan_hash"] = digest
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

MODULE_VERSION = "P2.0"

# Stable, content-bearing fields.  ``None`` sentinel keys are skipped when
# absent so older plans still hash deterministically.
_HASH_FIELDS = (
    "plan_version", "algorithm_version", "status",
    "container", "strategy", "conditions", "same_size", "density",
    "solve", "summary", "quality", "validation",
    "constraint_validation_results", "cargo_coordinates", "cargo_rotations",
    "stacking_relationships", "loading_order", "stack_groups",
    "center_of_gravity", "weight_distribution", "incompleteness",
    "manifest", "candidate_selection",
)


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), default=str)


def compute_plan_hash(plan: dict[str, Any], context: dict[str, Any] | None = None) -> str:
    """Return a stable sha256 over the plan's verified final content.

    ``context`` is an optional, additive namespace for non-content identity such
    as ``plan_kind``.  When omitted, its payload is byte-for-byte identical to
    the P2.0 algorithm, so every historical hash stays MATCH.  A dual-plan
    result carries ``plan_kind``; that value is folded in automatically so two
    otherwise identical strict/evaluation plans cannot share a hash.
    """
    payload = {key: plan[key] for key in _HASH_FIELDS if key in plan}
    if context is None and plan.get("plan_kind"):
        context = {"plan_kind": plan["plan_kind"]}
    if context:
        payload["__context__"] = context
    # plan_hash itself is never an input (would make re-hashing non-idempotent).
    text = _canonical(payload)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def verify_plan_hash(plan: dict[str, Any], context: dict[str, Any] | None = None) -> dict[str, Any]:
    """Compare a plan's stored hash with a fresh computation.

    Returns a report; never mutates the plan.  ``status`` is one of
    MATCH / MISMATCH / MISSING, so a caller can decide how strict to be
    (old plans without a hash are MISSING, not a failure).
    """
    stored = plan.get("plan_hash")
    if not stored:
        return {"status": "MISSING", "module_version": MODULE_VERSION}
    actual = compute_plan_hash(plan, context)
    return {
        "status": "MATCH" if stored == actual else "MISMATCH",
        "module_version": MODULE_VERSION,
        "stored": stored,
        "actual": actual,
    }
