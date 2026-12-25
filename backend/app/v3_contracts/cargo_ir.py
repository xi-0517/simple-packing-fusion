"""CargoImportIR and its confirmation gate.

CargoImportIR is the canonical import intermediate representation: an explicit,
provenance-carrying envelope around typed physical packages.  It never infers a
missing figure.  ``to_confirmed_cargo()`` is the single gate that decides whether
the import is complete enough to be treated as confirmed cargo; it REFUSES when
any package is missing a critical field (dims, gross, package_count,
weight_basis).

Pure and deterministic: the confirmation token is a content hash, not a clock.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

from .canonical_json import sha256_canonical
from .physical_package import PhysicalPackage

GATE_VERSION = "v3-stageC-gate-1"


class ConfirmationError(ValueError):
    """Raised when an import cannot be confirmed because critical fields are absent."""

    def __init__(self, import_id: str, problems: Mapping[str, tuple[str, ...]]):
        self.import_id = import_id
        self.problems = dict(problems)
        summary = "; ".join(
            f"{pkg}: {','.join(fields)}" for pkg, fields in sorted(self.problems.items())
        )
        super().__init__(f"confirmation refused for {import_id}: {summary}")


@dataclass(frozen=True)
class ConfirmedCargo:
    """Immutable, gated view of an import.  Does NOT create a Plan history."""

    confirmation_id: str
    source_import_hash: str
    gate_version: str
    packages: tuple[PhysicalPackage, ...]
    confirmed: bool = True

    @property
    def package_ids(self) -> tuple[str, ...]:
        return tuple(pkg.physical_package_id for pkg in self.packages)


@dataclass(frozen=True)
class CargoImportIR:
    """Canonical import IR with explicit provenance and UNKNOWN handling."""

    import_id: str
    packages: tuple[PhysicalPackage, ...] = ()
    source_file: str | None = None
    provenance: dict[str, Any] = field(default_factory=dict)
    #: Fields that were present but unverifiable, recorded rather than guessed.
    unknown_fields: tuple[str, ...] = ()

    def content_hash(self) -> str:
        return sha256_canonical({
            "import_id": self.import_id,
            "packages": self.packages,
            "source_file": self.source_file,
            "provenance": self.provenance,
            "unknown_fields": self.unknown_fields,
            "gate_version": GATE_VERSION,
        })

    def validation_problems(self) -> dict[str, tuple[str, ...]]:
        """Map each incomplete package id -> missing critical fields."""
        problems: dict[str, tuple[str, ...]] = {}
        for pkg in self.packages:
            missing = pkg.critical_fields_missing()
            if missing:
                problems[pkg.physical_package_id] = missing
        return problems

    def can_confirm(self) -> bool:
        return not self.validation_problems() and bool(self.packages)

    def to_confirmed_cargo(self) -> ConfirmedCargo:
        """Gate: refuse confirmation when any critical field is missing/UNKNOWN."""
        problems = self.validation_problems()
        if problems:
            raise ConfirmationError(self.import_id, problems)
        if not self.packages:
            raise ConfirmationError(self.import_id, {"<import>": ("packages",)})
        source_hash = self.content_hash()
        return ConfirmedCargo(
            confirmation_id=sha256_canonical({"source_import_hash": source_hash, "gate_version": GATE_VERSION}),
            source_import_hash=source_hash,
            gate_version=GATE_VERSION,
            packages=tuple(self.packages),
            confirmed=True,
        )
