"""Additive V3 core-contract adapter layer.

Everything here is NEW and additive: no existing source file, database schema,
model, or production solver/validator is modified.  The layer provides typed,
immutable views and explicit provenance/UNKNOWN handling around existing
production contracts, plus deterministic canonical hashing.

Authority notes
---------------
* Production solver: ``services/simple_packing/full_load/engine.py::solve_full_load``
  (Shadow dict, does NOT persist).
* Production validator: ``services/loading/validator.py::validate``.
* Container sizes: ``services/loading/container_specs.py::_PROFILES`` (not redefined).
* Rule vocabulary: ``services/loading/customer_rules.py::CONSTRAINT_TYPES``.
* Append-only Plan authority: V351.  No view in this package writes a Plan.
"""

from .canonical_json import (
    canonical_json_bytes,
    canonical_json_str,
    sha256_canonical,
    to_canonical_obj,
)
from .enums import (
    CONSTRAINT_TYPES,
    KNOWN_ACTIONS,
    Confidence,
    OrientationPolicy,
    ReviewStatus,
    Severity,
    StackingPolicy,
    WeightBasis,
    severity_from,
    weight_basis_from_legacy,
)
from .physical_package import (
    DimensionsMM,
    PhysicalPackage,
    SourceEvidence,
    source_evidence_from_legacy,
    to_decimal_or_none,
)
from .cargo_ir import (
    GATE_VERSION,
    CargoImportIR,
    ConfirmationError,
    ConfirmedCargo,
)
from .rules import (
    COMPILER_VERSION,
    CompiledRuleSet,
    Rule,
    RuleSet,
    compile_ruleset,
)
from .packing import (
    AUTHORITY_REFERENCE,
    PackingCandidate,
    PackingRequest,
)
from .projections import (
    PackingPlanSnapshot,
    ValidationResultView,
)

__all__ = [
    "canonical_json_bytes", "canonical_json_str", "sha256_canonical", "to_canonical_obj",
    "CONSTRAINT_TYPES", "KNOWN_ACTIONS", "Confidence", "OrientationPolicy", "ReviewStatus",
    "Severity", "StackingPolicy", "WeightBasis", "severity_from", "weight_basis_from_legacy",
    "DimensionsMM", "PhysicalPackage", "SourceEvidence", "source_evidence_from_legacy",
    "to_decimal_or_none",
    "GATE_VERSION", "CargoImportIR", "ConfirmationError", "ConfirmedCargo",
    "COMPILER_VERSION", "CompiledRuleSet", "Rule", "RuleSet", "compile_ruleset",
    "AUTHORITY_REFERENCE", "PackingCandidate", "PackingRequest",
    "PackingPlanSnapshot", "ValidationResultView",
]
