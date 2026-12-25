"""Thin, non-authoritative adapters around solve_full_load inputs/outputs.

The production solver ``solve_full_load(packages, *, ...) -> dict`` returns a
Shadow result and does NOT persist.  These views make that boundary explicit:

* :class:`PackingRequest` only shapes arguments; it never calls the solver.
* :class:`PackingCandidate` is ALWAYS ``candidate != authoritative plan``.  It
  cannot be mistaken for a V351 Plan snapshot.

Pure and deterministic; no I/O.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Mapping

from .canonical_json import sha256_canonical
from .cargo_ir import ConfirmedCargo

AUTHORITY_REFERENCE = "V351"


@dataclass(frozen=True)
class PackingRequest:
    """Argument view for ``solve_full_load``; mirrors its exact keyword names."""

    packages: tuple[dict[str, Any], ...] = ()
    profile_id: str = "generic"
    container_codes: tuple[str, ...] | None = None
    detected_company: str | None = None
    profile_confirmed: bool = False
    options: dict[str, Any] = field(default_factory=dict)
    db_profiles: tuple[dict[str, Any], ...] | None = None
    rows: tuple[dict[str, Any], ...] | None = None
    slots: tuple[dict[str, Any], ...] | None = None

    def request_hash(self) -> str:
        return sha256_canonical({
            "packages": self.packages,
            "profile_id": self.profile_id,
            "container_codes": self.container_codes,
            "detected_company": self.detected_company,
            "profile_confirmed": self.profile_confirmed,
            "options": self.options,
            "db_profiles": self.db_profiles,
            "rows": self.rows,
            "slots": self.slots,
        })

    def to_solver_kwargs(self) -> dict[str, Any]:
        """Return fresh keyword arguments accepted by ``solve_full_load``.

        Deep-copied so the solver cannot mutate this immutable request view.
        """
        kwargs: dict[str, Any] = {
            "packages": [deepcopy(dict(p)) for p in self.packages],
            "profile_id": self.profile_id,
            "container_codes": (
                list(self.container_codes) if self.container_codes is not None else None
            ),
            "detected_company": self.detected_company,
            "profile_confirmed": self.profile_confirmed,
            "options": deepcopy(self.options),
            "db_profiles": (
                [deepcopy(dict(p)) for p in self.db_profiles] if self.db_profiles is not None else None
            ),
            "rows": [deepcopy(dict(r)) for r in self.rows] if self.rows is not None else None,
            "slots": [deepcopy(dict(s)) for s in self.slots] if self.slots is not None else None,
        }
        return kwargs

    @classmethod
    def from_confirmed_cargo(
        cls,
        confirmed: ConfirmedCargo,
        *,
        profile_id: str = "generic",
        **kwargs: Any,
    ) -> "PackingRequest":
        """Build a request from gated cargo; gross/net semantics preserved as-is."""
        packages = tuple(pkg.to_legacy_dict() for pkg in confirmed.packages)
        allowed = {
            "container_codes", "detected_company", "profile_confirmed",
            "options", "db_profiles", "rows", "slots",
        }
        unknown = set(kwargs) - allowed
        if unknown:
            raise TypeError(f"unexpected request kwargs: {sorted(unknown)}")
        return cls(packages=packages, profile_id=profile_id, **kwargs)


@dataclass(frozen=True)
class PackingCandidate:
    """A Shadow candidate projection.  NEVER the authoritative plan.

    V351 remains the append-only Plan authority; this view carries no write
    capability and records that fact on every instance.
    """

    candidate_id: str
    raw_result: Mapping[str, Any] = MappingProxyType({})
    source_request_hash: str | None = None
    is_authoritative_plan: bool = False
    authority: str = AUTHORITY_REFERENCE

    def __post_init__(self) -> None:
        # Hard invariant: a candidate can never claim to be the authoritative plan.
        if self.is_authoritative_plan:
            raise ValueError("PackingCandidate cannot be authoritative; authority remains V351")

    @property
    def authority_reference(self) -> str:
        """Alias that names the authority explicitly on every candidate."""
        return self.authority

    def content_hash(self) -> str:
        """Deterministic hash of this candidate's projection."""
        return sha256_canonical({
            "candidate_id": self.candidate_id,
            "raw_result": self.raw_result,
            "source_request_hash": self.source_request_hash,
            "authority": self.authority,
        })

    def to_dict(self) -> dict[str, Any]:
        return deepcopy(dict(self.raw_result))

    @property
    def selected_shadow_candidate(self) -> Any:
        """Selected shadow item, if the solver produced one (still a candidate)."""
        shadow = self.raw_result.get("shadow") if isinstance(self.raw_result, Mapping) else None
        if isinstance(shadow, Mapping):
            return deepcopy(shadow.get("selected_shadow_candidate"))
        return None

    @classmethod
    def from_solver_result(
        cls,
        result: Mapping[str, Any],
        *,
        source_request_hash: str | None = None,
    ) -> "PackingCandidate":
        candidate_id = str(result.get("result_id", "UNKNOWN")) if isinstance(result, Mapping) else "UNKNOWN"
        return cls(
            candidate_id=candidate_id,
            raw_result=MappingProxyType(dict(result)),
            source_request_hash=source_request_hash,
            is_authoritative_plan=False,
            authority=AUTHORITY_REFERENCE,
        )
