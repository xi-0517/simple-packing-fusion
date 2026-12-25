"""Read-only old-vs-new RuleSet simulator (PARTIAL by design).

It compiles both rule-sets and drives each through the *same* production
adapter on a frozen input.  It does not invent a semantic equivalence proof:
without a golden baseline and a formal rule-diff engine the honest status is
PARTIAL, with only hashes, option diffs and the real validator statuses
reported.  Inputs are deep-copied and checked by hash before/after.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any, Callable

from .adapter import solve_with_compiled_rules
from .compiler import (
    _json_safe,
    canonical_hash,
    compile_ruleset,
    compiled_solver_options,
    compiled_validator_constraints,
    normalize_ruleset,
)

SIMULATOR_VERSION = "v3-stageD-simulator-1"
STATUS_PARTIAL = "PARTIAL"


@dataclass(frozen=True)
class SimulationResult:
    status: str
    simulator_version: str
    frozen_input_hash: str
    old_output_hash: str
    new_output_hash: str
    old_snapshot: dict[str, Any]
    new_snapshot: dict[str, Any]
    adapter_results: dict[str, dict[str, Any]]
    notes: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "simulator_version": self.simulator_version,
            "frozen_input_hash": self.frozen_input_hash,
            "old_output_hash": self.old_output_hash,
            "new_output_hash": self.new_output_hash,
            "old_snapshot": copy.deepcopy(self.old_snapshot),
            "new_snapshot": copy.deepcopy(self.new_snapshot),
            "adapter_results": copy.deepcopy(self.adapter_results),
            "notes": list(self.notes),
        }


def _snapshot(compiled: Any) -> dict[str, Any]:
    return {
        "input_hash": getattr(compiled, "input_hash", ""),
        "output_hash": getattr(compiled, "output_hash", ""),
        "solver_options": compiled_solver_options(compiled),
        "validator_constraints": compiled_validator_constraints(compiled),
        "supported": list(getattr(compiled, "supported", ())),
        "unsupported": list(getattr(compiled, "unsupported", ())),
        "diagnostics": list(getattr(compiled, "diagnostics", ())),
    }


def compare_rulesets(
    old_ruleset: Any,
    new_ruleset: Any,
    *,
    packages: list[Any],
    adapter: Callable[..., dict] | None = None,
    solve_fn: Callable[..., dict] | None = None,
    validator_fn: Callable[..., Any] | None = None,
    solve_kwargs: dict[str, Any] | None = None,
    validate_result: bool = True,
) -> SimulationResult:
    """Compare two RuleSets on one frozen input via the same adapter.

    Raises ``RuntimeError`` if either input changed during the run, so the
    "read-only" label is checked, not merely asserted in prose.
    """
    before_rules = (canonical_hash(normalize_ruleset(old_ruleset)),
                    canonical_hash(normalize_ruleset(new_ruleset)))
    before_packages = canonical_hash(_json_safe(packages))
    frozen_input_hash = canonical_hash({
        "old": before_rules[0], "new": before_rules[1], "packages": before_packages,
        "solve_kwargs": _json_safe(solve_kwargs or {}),
    })
    driver = adapter or solve_with_compiled_rules
    compiled_old = compile_ruleset(copy.deepcopy(old_ruleset))
    compiled_new = compile_ruleset(copy.deepcopy(new_ruleset))
    results: dict[str, dict[str, Any]] = {}
    for label, compiled in (("old", compiled_old), ("new", compiled_new)):
        results[label] = driver(
            copy.deepcopy(packages), compiled,
            solve_fn=solve_fn, validator_fn=validator_fn,
            solve_kwargs=copy.deepcopy(solve_kwargs),
            validate_result=validate_result)
    after_rules = (canonical_hash(normalize_ruleset(old_ruleset)),
                   canonical_hash(normalize_ruleset(new_ruleset)))
    after_packages = canonical_hash(_json_safe(packages))
    if (before_rules, before_packages) != (after_rules, after_packages):
        raise RuntimeError("SIMULATION_INPUT_MUTATED")
    notes = (
        "PARTIAL: no golden baseline and no formal rule-semantics diff; "
        "only compile hashes, authority inputs and real validator statuses are compared.",
        "Both sides use the same adapter and the same frozen package input.",
        "A differing validator status is evidence of a difference, not proof of causation.",
    )
    return SimulationResult(
        status=STATUS_PARTIAL,
        simulator_version=SIMULATOR_VERSION,
        frozen_input_hash=frozen_input_hash,
        old_output_hash=str(compiled_old.output_hash),
        new_output_hash=str(compiled_new.output_hash),
        old_snapshot=_snapshot(compiled_old),
        new_snapshot=_snapshot(compiled_new),
        adapter_results=results,
        notes=notes,
    )
