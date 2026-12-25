"""V4 Phase C — wrap a ShadowResult into a Candidate and run PRODUCTION Validator.

This is the mandatory safety gate: a Shadow candidate is NEVER reported as a
verified improvement unless ``cand.verify()`` (→ loading.validator.validate)
returns zero hard errors.  The placer's own legality claims are irrelevant.
"""
from __future__ import annotations

from typing import Any

from app.services.loading.container_specs import ContainerProfile
from app.services.loading.v32.adapter import constraints_from_profile
from app.services.loading.v32.core import Candidate
from .placer import ShadowResult


def shadow_candidate(
    result: ShadowResult,
    packages: list[Any],
    profile: ContainerProfile,
    *,
    rule_profile: dict[str, Any] | None = None,
    name: str = "shadow",
    elapsed_seconds: float = 0.0,
) -> Candidate:
    """Build a Candidate whose placements come from the shadow placer.

    packages are the original CargoPackage objects (keyed by cargo_id) so the
    Validator re-derives dimensions/orientation/mass independently.
    """
    by_id = {str(getattr(p, "cargo_id", "")): p for p in packages}
    required = [by_id[spec.package_id] for spec in result.placements
                if spec.package_id in by_id]
    # Include every input package so coverage checks (MISSING_PLACEMENT) work.
    seen: set[str] = set()
    full_packages: list[Any] = []
    for p in packages:
        full_packages.append(p)
        seen.add(str(getattr(p, "cargo_id", "")))
    return Candidate(
        name=name,
        method=result.strategy,
        config={
            "shadow": True, "seed": result.seed, "n_blocks": result.n_blocks,
            "corner_candidates_total": result.corner_candidates_total,
            "validation": "production Validator via Candidate.verify",
        },
        containers=[{
            "label": profile.code,
            "profile": profile,
            "packages": full_packages,
            "placements": result.placements_as_objects(),
            "unplaced": result.unplaced,
            "validation": {},
            "strategy_bounds": None,
            "entry": None,
        }],
        elapsed_seconds=round(elapsed_seconds, 4),
        search_trace=result.trace[:50],
    )


def verify_shadow(
    result: ShadowResult,
    packages: list[Any],
    profile: ContainerProfile,
    *,
    rule_profile: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run production Validator on a shadow result; return a comparable report."""
    cand = shadow_candidate(result, packages, profile, rule_profile=rule_profile,
                            name=f"shadow-{result.strategy}")
    ver = cand.verify(constraints_from_profile(rule_profile), stack_trial=False)
    hard = sorted(ver.hard_error_codes)
    customer = sorted(ver.customer_error_codes)
    evidence = sorted(ver.evidence_codes or [])
    # Delivery eligibility comes from the production verdict, not the placer.
    accepted = (len(hard) == 0)
    return {
        "strategy": result.strategy,
        "seed": result.seed,
        "shadow_summary": result.summary(),
        "placed_count": result.placed_count,
        "placed_ids": [spec.package_id for spec in result.placements],
        "unplaced": result.unplaced,
        "validator": {
            "hard_error_codes": hard,
            "customer_error_codes": customer,
            "evidence_codes": evidence,
            "delivery_eligible": bool(ver.delivery_eligible),
            "geometry_valid": bool(ver.geometry_valid),
            "physical_safety_ok": bool(ver.physical_safety_ok),
            "customer_rules_ok": bool(ver.customer_rules_ok),
            "evidence_sufficient": bool(ver.evidence_sufficient),
            "fill_complete": bool(ver.fill_complete),
        },
        "accepted": accepted,
        # Package-id integrity: no loss, no duplicate, no foreign id.
        "package_integrity": _integrity(result, packages),
    }


def _integrity(result: ShadowResult, packages: list[Any]) -> dict[str, Any]:
    input_ids = [str(getattr(p, "cargo_id", "")) for p in packages]
    placed_ids = [s.package_id for s in result.placements]
    unplaced_ids = [str(u.get("cargo_id", "")) for u in result.unplaced]
    accounted = placed_ids + unplaced_ids
    return {
        "input_count": len(input_ids),
        "placed_count": len(placed_ids),
        "unplaced_count": len(unplaced_ids),
        "duplicates": sorted({i for i in placed_ids if placed_ids.count(i) > 1}),
        "missing": sorted(set(input_ids) - set(accounted)),
        "foreign": sorted(set(accounted) - set(input_ids)),
        "conserved": (len(placed_ids) + len(unplaced_ids) == len(input_ids)
                      and not [i for i in placed_ids if placed_ids.count(i) > 1]
                      and not (set(accounted) - set(input_ids))),
    }
