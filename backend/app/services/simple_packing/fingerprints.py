"""V5.6 / A3 — independent, pure fingerprint & run-record helpers for formal 2D.

Extracted from the experimental ``hybrid/lns.py`` (``cargo_rows_fingerprint``,
``layout_fingerprint``) and ``hybrid/shared_validation.py``
(``constraints_fingerprint``) WITHOUT copying LNS / 3D Solver / Hybrid
dependencies.  Formal 2D can import this module safely.

Version / normalisation semantics
---------------------------------
``FINGERPRINT_VERSION = "v1"``: JSON with ``sort_keys=True``,
``ensure_ascii=False``, ``default=str``, UTF-8 SHA-256 truncated to 16 hex chars.
No numeric coercion is applied in v1 so historical V5.0 / V5.1.1 / V5.3
fingerprints remain bit-for-bit compatible (int 10 and float 10.0 are distinct;
callers must normalise at the boundary if they want equivalence).  Changing
the canonicalisation requires bumping ``FINGERPRINT_VERSION``.
"""
from __future__ import annotations

import hashlib
import json
from collections import Counter
from typing import Any

FINGERPRINT_VERSION = "v1"

CARGO_ROW_KEYS = (
    "cargo_id", "package_id", "source_line_id", "source_row",
    "length_mm", "width_mm", "height_mm", "gross_weight_kg",
    "planning_mass_kg", "gross_weight_basis", "declared_top_load_kg",
    "max_top_load_kg", "stackable", "fragile", "max_stack_layers",
    "can_rotate_90", "priority",
)


def _hash(data: Any) -> str:
    raw = json.dumps(data, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def cargo_rows_fingerprint(rows: list[dict[str, Any]]) -> str:
    """Identity + dimension + mass + top-load + stack evidence fingerprint."""
    return _hash([{k: r.get(k) for k in CARGO_ROW_KEYS} for r in rows])


def layout_fingerprint(layout: Any) -> str:
    """Fingerprint of a layout signature (list/tuple/dict) or CandidateSolution.

    Accepting any object exposing ``layout_signature()`` keeps compatibility
    with the experimental CandidateSolution while requiring no 3D import here.
    """
    sig = layout.layout_signature() if callable(getattr(layout, "layout_signature", None)) else layout
    return _hash(list(sig) if isinstance(sig, (list, tuple)) else sig)


def constraints_fingerprint(constraints: dict[str, Any]) -> str:
    """Canonical SHA-256 of the shared constraint dictionary."""
    return _hash(dict(constraints or {}))


def build_run_record(*, request_id: str | None, rows: list[dict[str, Any]],
                     constraints: dict[str, Any] | None = None,
                     rules_source: str = "CustomerRuleProfile",
                     rules_version: str | None = None,
                     algorithm_version: str, elapsed_s: float | None,
                     placed_count: int | None,
                     unplaced: list[dict[str, Any]] | None = None,
                     validator_status: str | None = None,
                     delivery_eligible: bool | None = None) -> dict[str, Any]:
    """Build a redacted, DB-free run record suitable for logs and API responses.

    Only fingerprints and aggregate counts are emitted: no cargo names,
    customer names, addresses, credentials or raw bill rows.
    """
    unplaced = unplaced or []
    # Single authority for A–I categories: unplaced_reasons.resolve_reason.
    from .unplaced_reasons import resolve_reason
    # ``status`` on the solve result is a structured validator dict; the run
    # record contract is a scalar label.  Normalise here so no outlet can try
    # to render an object as a React child.
    if isinstance(validator_status, dict):
        validator_status = str(validator_status.get("primary") or validator_status.get("code") or "未知")
    elif validator_status is not None:
        validator_status = str(validator_status)
    dist = dict(Counter(
        resolve_reason(
            code=u.get("code"), reason=u.get("reason"),
            **{k: v for k, v in u.items()
               if k.endswith("_blocked") or k in ("geometry_impossible", "data_incomplete")},
        )["category"]
        for u in unplaced
    ))
    return {
        "fingerprint_version": FINGERPRINT_VERSION,
        "request_id": request_id,
        "input_fingerprint": cargo_rows_fingerprint(rows),
        "constraints_fingerprint": constraints_fingerprint(constraints or {}),
        "rules_source": rules_source,
        "rules_version": rules_version,
        "algorithm_version": algorithm_version,
        "elapsed_s": elapsed_s,
        "placed_count": placed_count,
        "unplaced_count": len(unplaced),
        "unplaced_reason_distribution": dist,
        "validator_status": validator_status,
        "delivery_eligible": delivery_eligible,
        "is_authoritative_plan": False,
    }
