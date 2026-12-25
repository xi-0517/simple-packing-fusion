"""Read-only projections of validation results and plan snapshots.

These are projection views ONLY.  They do NOT create, mutate, or append to any
Plan history.  The authoritative append-only Plan remains V351; these classes
explicitly record ``authority='V351'`` and ``is_authoritative=False``.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Mapping

from .canonical_json import sha256_canonical
from .packing import AUTHORITY_REFERENCE


@dataclass(frozen=True)
class ValidationResultView:
    """Immutable projection of ``validator.ValidationResult`` (duck-typed)."""

    status: str
    findings: tuple[Mapping[str, Any], ...]
    balance: Mapping[str, Any] | None
    source_hash: str | None = None
    authority: str = AUTHORITY_REFERENCE
    is_authoritative: bool = False

    @property
    def authority_reference(self) -> str:
        return self.authority

    @classmethod
    def from_validation_result(cls, result: Any) -> "ValidationResultView":
        """Project a production result exposing ``to_dict()`` or its attributes."""
        if hasattr(result, "to_dict"):
            data = result.to_dict()
        elif isinstance(result, Mapping):
            data = dict(result)
        else:
            data = {
                "status": getattr(result, "status", "NOT_ENOUGH_DATA"),
                "findings": [
                    f.to_dict() if hasattr(f, "to_dict") else dict(f)
                    for f in (getattr(result, "findings", None) or [])
                ],
                "balance": getattr(result, "balance", None),
            }
        def _as_dict(item: Any) -> dict[str, Any]:
            if hasattr(item, "to_dict"):
                return dict(item.to_dict())
            if isinstance(item, Mapping):
                return dict(item)
            return {"value": item}

        findings_list = [_as_dict(f) for f in (data.get("findings") or [])]
        balance = data.get("balance")
        return cls(
            status=str(data.get("status", "NOT_ENOUGH_DATA")),
            findings=tuple(MappingProxyType(f) for f in findings_list),
            balance=MappingProxyType(dict(balance)) if isinstance(balance, Mapping) else None,
            source_hash=sha256_canonical({
                "status": data.get("status"),
                "findings": findings_list,
                "balance": balance,
            }),
        )


@dataclass(frozen=True)
class PackingPlanSnapshot:
    """Read-only snapshot projection.  Never persisted; never a Plan history entry."""

    snapshot_id: str
    payload: Mapping[str, Any]
    source_hash: str | None = None
    authority: str = AUTHORITY_REFERENCE
    is_authoritative: bool = False

    def to_dict(self) -> dict[str, Any]:
        """Return a mutable copy; projection itself stays read-only."""
        return {**dict(self.payload)}

    @classmethod
    def from_shadow_result(cls, result: Mapping[str, Any]) -> "PackingPlanSnapshot":
        """Project a ``solve_full_load`` Shadow dict without creating a Plan."""
        payload = dict(result)
        return cls(
            snapshot_id=str(payload.get("result_id", "SHADOW-SNAPSHOT")),
            payload=MappingProxyType(payload),
            source_hash=sha256_canonical(payload),
            authority=AUTHORITY_REFERENCE,
            is_authoritative=False,
        )
