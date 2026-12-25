"""Additive Stage D Rule Compiler.

Read-only with respect to production: this package imports the real Solver,
Validator and rule vocabulary but never modifies them.  It translates rule
declarations into the inputs those authorities can actually honour and labels
everything else honestly.
"""

from __future__ import annotations

from .adapter import ADAPTER_VERSION, solve_with_compiled_rules
from .capabilities import CAPABILITY_MATRIX, capability_of, matrix_snapshot
from .compiler import (
    COMPILER_VERSION,
    CONTRACT_MODE,
    CompiledRuleSet,
    ClassifiedRule,
    LocalCompiledRuleSet,
    canonical_hash,
    classify_rules,
    compile_ruleset,
    compiled_diagnostics,
    compiled_solver_options,
    compiled_validator_constraints,
    detect_conflicts,
    detect_scoped_conflicts,
    summary_of,
    validate_ruleset,
)
from .diagnostics import Diagnostic, sorted_diagnostics
from .review_gate import (
    BLOCKED_BY_REVIEW,
    CLEARED,
    CLEARED_WITH_DEVIATIONS,
    GATE_STATUSES,
    GATE_VERSION,
    NEEDS_HUMAN_REVIEW,
    UNSUPPORTED_HARD_RULE,
    GateDecision,
    Resolution,
    ReviewItem,
    evaluate_gate,
)
from .simulator import (
    SIMULATOR_VERSION,
    STATUS_PARTIAL,
    SimulationResult,
    compare_rulesets,
)

__all__ = [
    "ADAPTER_VERSION", "COMPILER_VERSION", "CONTRACT_MODE", "SIMULATOR_VERSION",
    "STATUS_PARTIAL", "CAPABILITY_MATRIX", "capability_of", "matrix_snapshot",
    "CompiledRuleSet", "LocalCompiledRuleSet", "ClassifiedRule", "Diagnostic",
    "canonical_hash", "sorted_diagnostics", "validate_ruleset", "detect_conflicts",
    "detect_scoped_conflicts", "classify_rules", "compile_ruleset", "summary_of",
    "compiled_solver_options", "compiled_validator_constraints",
    "compiled_diagnostics",
    "solve_with_compiled_rules", "compare_rulesets", "SimulationResult",
    "GATE_VERSION", "GATE_STATUSES", "NEEDS_HUMAN_REVIEW", "BLOCKED_BY_REVIEW",
    "UNSUPPORTED_HARD_RULE", "CLEARED_WITH_DEVIATIONS", "CLEARED",
    "GateDecision", "ReviewItem", "Resolution", "evaluate_gate",
]
