"""Customer packing constraints: the one place where stacking policy lives.

Design rules (V2.1 Gate 1):

* No customer name, CASE prefix, layer count or height limit is hardcoded in a
  solver.  Everything is read from the customer profile's ``stack_compatibility``
  block and from the constraints the rule engine already resolved per package.
* A group that the profile does not describe is *not* silently given another
  customer's policy.  It becomes an isolated group (only stacks with itself),
  and the package-level stackability flags stay authoritative.
* The 2150 mm style hard height cap is a first-class constraint.  Both the
  solver (to avoid emitting an illegal stack) and the validator (to reject one
  independently) consume the same number from the same profile.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

_EPS = 1e-6


# ------------------------------------------------------------------ grouping
def group_prefixes(profile: dict | None) -> list[str]:
    """Return known CASE prefixes, longest first so ``DLLS`` beats ``D``.

    The list comes from the profile (explicit ``group_prefixes``) or, failing
    that, from the keys of ``stack_compatibility``.  Nothing is invented.
    """
    defaults = (profile or {}).get("defaults") or {}
    explicit = defaults.get("group_prefixes") or []
    if explicit:
        return sorted({str(x).upper() for x in explicit}, key=lambda s: (-len(s), s))
    keys = (defaults.get("stack_compatibility") or {}).keys()
    return sorted({str(x).upper() for x in keys}, key=lambda s: (-len(s), s))


def group_of(case_id: Any, prefixes: list[str]) -> str:
    value = str(case_id or "").strip().upper()
    for prefix in prefixes:
        if value.startswith(prefix):
            return prefix
    return ""


# ------------------------------------------------------------------ policies
@dataclass(frozen=True)
class GroupPolicy:
    """Stacking policy of one cargo group, exactly as the customer stated it."""

    group: str
    allowed_with: tuple[str, ...] = ()
    min_layers: int = 1
    max_layers: int = 1
    exact_layers: int | None = None
    four_layer_only_height_mm: float | None = None
    #: True when the profile actually described this group.  An inferred
    #: isolated policy keeps ``declared=False`` so the UI can say so.
    declared: bool = True

    def max_layers_for_height(self, package_height_mm: float | None) -> int:
        """Layer cap, applying the "4th layer only when short" rule.

        A group that allows four layers only for pieces at or below
        ``four_layer_only_height_mm`` cannot use four layers for taller pieces;
        it keeps the three-layer cap instead of silently allowing four.
        """
        cap = int(self.max_layers)
        limit = self.four_layer_only_height_mm
        if limit is not None and cap >= 4:
            height = float(package_height_mm or 0.0)
            if height <= 0 or height > float(limit) + _EPS:
                cap = min(cap, 3)
        return max(cap, 1)


def policies_from_profile(profile: dict | None) -> dict[str, GroupPolicy]:
    defaults = (profile or {}).get("defaults") or {}
    raw = defaults.get("stack_compatibility") or {}
    out: dict[str, GroupPolicy] = {}
    for group, spec in raw.items():
        spec = spec or {}
        minimum = spec.get("min_layers")
        maximum = spec.get("max_layers")
        exact = spec.get("exact_layers")
        if exact is None and minimum is not None and maximum is not None and int(minimum) == int(maximum):
            exact = int(minimum)
        # An "exactly N layers" policy also caps at N and floors at N; declaring
        # only exact_layers must not leave max_layers at the 1-layer default.
        if exact is not None:
            minimum = int(exact) if minimum is None else int(minimum)
            maximum = int(exact) if maximum is None else int(maximum)
        out[str(group).upper()] = GroupPolicy(
            group=str(group).upper(),
            allowed_with=tuple(str(x).upper() for x in (spec.get("allowed_with") or [])),
            min_layers=int(minimum) if minimum is not None else 1,
            max_layers=int(maximum) if maximum is not None else 1,
            exact_layers=int(exact) if exact is not None else None,
            four_layer_only_height_mm=(
                float(spec["four_layer_only_height_mm"])
                if spec.get("four_layer_only_height_mm") is not None else None
            ),
        )
    return out


def policy_for(group: str, policies: dict[str, GroupPolicy]) -> GroupPolicy:
    if group in policies:
        return policies[group]
    # Undeclared group: isolated.  It never borrows another customer's matrix.
    return GroupPolicy(group=group, allowed_with=(group,) if group else (),
                       min_layers=1, max_layers=1, declared=False)


def compatible(bottom_group: str, top_group: str,
               policies: dict[str, GroupPolicy]) -> tuple[bool, str]:
    """Mutual compatibility, both directions must be declared.

    Returns ``(allowed, reason)``.  The reason is a stable machine code so the
    UI and the tests can assert on it instead of parsing prose.
    """
    if not policies:
        return True, "NO_CUSTOMER_MATRIX"
    if not bottom_group or not top_group:
        return (bottom_group == top_group), (
            "SAME_UNKNOWN_GROUP" if bottom_group == top_group else "UNKNOWN_GROUP_ISOLATED")
    bottom = policy_for(bottom_group, policies)
    top = policy_for(top_group, policies)
    if not bottom.declared and not top.declared:
        if bottom_group == top_group:
            return True, "SAME_UNKNOWN_GROUP"
        return False, "UNKNOWN_GROUP_ISOLATED"
    if bottom_group not in top.allowed_with:
        return False, "TOP_POLICY_REJECTS_BOTTOM"
    if top_group not in bottom.allowed_with:
        return False, "BOTTOM_POLICY_REJECTS_TOP"
    return True, "ALLOWED"


# ------------------------------------------------------------------ per-package
@dataclass
class PackingConstraints:
    """Resolved constraints for one physical package."""

    cargo_id: str = ""
    group: str = ""
    allow_stack: bool = False
    prohibit_stack: bool = False
    min_layers: int | None = None
    max_layers: int | None = None
    exact_layers: int | None = None
    hard_height_limit_mm: float | None = None
    preferred_height_mm: float | None = None
    source: str = "package"

    def to_dict(self) -> dict:
        return {
            "cargo_id": self.cargo_id, "group": self.group,
            "allow_stack": self.allow_stack, "prohibit_stack": self.prohibit_stack,
            "min_layers": self.min_layers, "max_layers": self.max_layers,
            "exact_layers": self.exact_layers,
            "hard_height_limit_mm": self.hard_height_limit_mm,
            "preferred_height_mm": self.preferred_height_mm,
            "source": self.source,
        }


def constraints_from_resolution(resolution: dict | None,
                                defaults: dict | None = None) -> PackingConstraints:
    """Build constraints from one rule-engine resolution + profile defaults."""
    constraints = dict((resolution or {}).get("constraints") or {})
    defaults = defaults or {}
    minimum = constraints.get("min_layers")
    maximum = constraints.get("max_layers")
    exact = constraints.get("exact_layers")
    if exact is None and minimum is not None and maximum is not None and int(minimum) == int(maximum):
        exact = int(minimum)
    hard = constraints.get("hard_height_limit_mm")
    if hard is None:
        hard = defaults.get("hard_height_limit_mm")
    preferred = constraints.get("preferred_height_mm")
    if preferred is None:
        preferred = defaults.get("preferred_height_mm")
    return PackingConstraints(
        cargo_id=str((resolution or {}).get("entity_id") or constraints.get("cargo_id") or ""),
        group="",
        allow_stack=bool(constraints.get("allow_stack") or constraints.get("forced_stack")),
        prohibit_stack=bool(constraints.get("prohibit_stack")),
        min_layers=int(minimum) if minimum is not None else None,
        max_layers=int(maximum) if maximum is not None else None,
        exact_layers=int(exact) if exact is not None else None,
        hard_height_limit_mm=float(hard) if hard is not None else None,
        preferred_height_mm=float(preferred) if preferred is not None else None,
        source="rule" if constraints else "defaults",
    )


# ------------------------------------------------------------------ height
def effective_height_limit_mm(container_internal_height_mm: float | None,
                              hard_limit_mm: float | None,
                              preferred_height_mm: float | None = None) -> float | None:
    """The cap a stack must respect: the tighter of box ceiling and customer cap.

    ``preferred_height_mm`` is a soft target and is deliberately *not* a cap;
    callers that want to optimise towards it read it separately.
    """
    caps = [float(x) for x in (container_internal_height_mm, hard_limit_mm) if x is not None]
    return min(caps) if caps else None


def stack_height_ok(z_mm: float, height_mm: float, limit_mm: float | None) -> bool:
    if limit_mm is None:
        return True
    return (float(z_mm) + float(height_mm)) <= float(limit_mm) + _EPS


def placement_field(placement: Any, name: str, default: Any = None) -> Any:
    """Read a placement field whether it is a dataclass or an exported dict.

    The solver hands out ``Placement`` objects; the plan JSON (and therefore the
    scoring report) carries the same records as plain dicts.  Reading both here
    keeps the support-chain logic single-sourced instead of duplicated in the
    scorer.
    """
    if isinstance(placement, dict):
        return placement.get(name, default)
    return getattr(placement, name, default)


def stack_groups_from_placements(placements: list) -> list[dict]:
    """Group placements into vertical stacks by support chain, independently.

    Used by the validator so stack height and layer counts are recomputed from
    coordinates instead of trusting the solver's bookkeeping.
    """
    by_id = {placement_field(pl, "cargo_id"): pl for pl in placements}
    children: dict[str, list[str]] = {cargo_id: [] for cargo_id in by_id}
    parents: dict[str, list[str]] = {cargo_id: [] for cargo_id in by_id}
    for pl in placements:
        cargo_id = placement_field(pl, "cargo_id")
        for support in (placement_field(pl, "support_below") or []):
            if support in children:
                children[support].append(cargo_id)
                parents[cargo_id].append(support)
    seen: set[str] = set()
    groups: list[dict] = []
    for pl in placements:
        cargo_id = placement_field(pl, "cargo_id")
        if cargo_id in seen:
            continue
        if parents.get(cargo_id):
            continue  # not a base
        stack: list[str] = []
        queue = [cargo_id]
        while queue:
            current = queue.pop(0)
            if current in seen:
                continue
            seen.add(current)
            stack.append(current)
            queue.extend(children.get(current, []))
        members = [by_id[c] for c in stack if c in by_id]
        groups.append({
            "base": cargo_id,
            "members": [placement_field(m, "cargo_id") for m in members],
            "layers": len({placement_field(m, "tier", 0) for m in members}) if members else 1,
            "tops": members,
            "top_height_mm": max(
                (placement_field(m, "z", 0.0) + placement_field(m, "height_mm", 0.0)
                 for m in members), default=0.0),
            "mass_kg": sum(placement_mass(m) for m in members),
        })
    # Any member left without a base (support cycle) is validated as its own group.
    for pl in placements:
        cargo_id = placement_field(pl, "cargo_id")
        if cargo_id not in seen:
            groups.append({
                "base": cargo_id, "members": [cargo_id], "layers": 1, "tops": [pl],
                "top_height_mm": (placement_field(pl, "z", 0.0)
                                  + placement_field(pl, "height_mm", 0.0)),
                "mass_kg": placement_mass(pl)})
    return groups


def placement_mass(placement: Any) -> float:
    """The mass a placement was planned with, for dicts and dataclasses alike.

    ``gross_weight_kg`` is only populated when the source declared a gross
    weight, so reading it alone would report 0 kg for a net-only shipment and
    make every stack-weight check meaningless.
    """
    for name in ("planning_mass_kg", "gross_weight_kg", "net_weight_kg"):
        value = placement_field(placement, name, None)
        if value is not None:
            return float(value)
    return 0.0


def normalise_case_key(value: Any) -> str:
    return re.sub(r"\s+", "", str(value or "")).upper()
