"""Explicit, code-derived rule capability matrix (Stage D).

Every verdict here was derived by reading the *actual* production modules, not
from a feature list:

* solver: ``simple_packing/full_load/engine.py::solve_full_load`` and the
  helpers it calls (``rules.py``, ``combos.py``, ``v32/core.py``).
* validator: ``loading/validator.py::validate`` -- the only final authority.
* rule vocabulary: ``loading/customer_rules.py``.
* data shapes: ``loading/manifest.py::CargoPackage`` and
  ``loading/solver.py::Placement``.

Important distinctions the matrix preserves:

``supported``
    The effect can actually be expressed through the production solver's
    ``options`` dict / profile inputs or re-derived by the real validator.
``partial``
    A related knob exists, but it is a search preference or lives in a profile
    field the compiler is not allowed to mutate.  Never a compliance claim.
``validator_only``
    The validator enforces it independently; there is nothing honest for the
    compiler to pass to the solver.
``unsupported``
    Not represented in either authority.  A declared HARD rule of this kind is
    classified REVIEW, not silently satisfied.
``unknown``
    Effect type absent from the closed matrix.  Fail closed.
"""

from __future__ import annotations

from typing import Any

SUPPORTED = "supported"
PARTIAL = "partial"
VALIDATOR_ONLY = "validator_only"
UNSUPPORTED = "unsupported"
UNKNOWN = "unknown"
VERDICTS = (SUPPORTED, PARTIAL, VALIDATOR_ONLY, UNSUPPORTED, UNKNOWN)

#: effect type -> explicit capability verdict.
#: Keys are the compiler's own effect vocabulary; ACTION_EFFECT maps production
#: ``customer_rules`` actions onto them.
CAPABILITY_MATRIX: dict[str, dict[str, str]] = {
    "container_bounds": {
        "solver_support": SUPPORTED,
        "validator_support": SUPPORTED,
        "notes": (
            "engine.solve_full_load uses container_specs profiles; validate() "
            "re-derives LENGTH/WIDTH/HEIGHT_OVERFLOW from final coordinates."
        ),
    },
    "no_overlap": {
        "solver_support": SUPPORTED,
        "validator_support": SUPPORTED,
        "notes": (
            "Solver candidate verification rejects interpenetration; validator "
            "recomputes pairwise 3D AABB overlap (OVERLAP) from placements."
        ),
    },
    "no_upside_down": {
        "solver_support": UNSUPPORTED,
        "validator_support": UNSUPPORTED,
        "notes": (
            "CargoPackage has only can_rotate_90 (horizontal yaw) and Placement "
            "has only rotated; no vertical-inversion field exists in either "
            "authority. Declare REVIEW; do not claim the rule is honoured."
        ),
    },
    "heavy_at_bottom": {
        "solver_support": PARTIAL,
        "validator_support": UNSUPPORTED,
        "notes": (
            "Solver combos.py reads profile defaults.mass_inversion_tolerance_pct; "
            "the compiler cannot change a profile. validate() emits no "
            "MASS_INVERSION finding (scoring.py reports heavy_bottom separately "
            "and is not the final authority). REVIEW when declared HARD."
        ),
    },
    "max_stack_layers": {
        "solver_support": PARTIAL,
        "validator_support": PARTIAL,
        "notes": (
            "full_load/rules.py merges set_max_layers into profile layer caps and "
            "engine options.odd_group_mode is only a search preference; there is "
            "no options['max_stack_layers']. Validator reads group caps from "
            "stack_compatibility / per-package max_stack_layers, which the "
            "compiler cannot inject into validate()'s constraints dict."
        ),
    },
    "min_stack_layers": {
        "solver_support": PARTIAL,
        "validator_support": PARTIAL,
        "notes": (
            "Same path as max_stack_layers via rules.py; validator checks "
            "CUSTOMER_MIN_LAYERS_VIOLATED from package fields, not from the "
            "constraints dict alone."
        ),
    },
    "exact_stack_layers": {
        "solver_support": PARTIAL,
        "validator_support": PARTIAL,
        "notes": (
            "rules.py emits EXACT_LAYERS_CONFLICT on disagreement; validator "
            "honours enforce_exact_layers plus policy/package exact counts. "
            "Group-scoped expression only; per-package fields are out of reach."
        ),
    },
    "customer_specific_rules": {
        "solver_support": PARTIAL,
        "validator_support": PARTIAL,
        "notes": (
            "P（双层）exact-two is recognised by full_load/rules.py and can be "
            "disabled only through the P_LAYER exception whitelist (preview, "
            "never compliance). Validator reads p_sales_exact_two_layers from "
            "CargoPackage; constraints dict cannot carry that flag."
        ),
    },
    "unknown_attribute_constraints": {
        "solver_support": UNSUPPORTED,
        "validator_support": UNSUPPORTED,
        "notes": (
            "A condition on a field absent from customer_rules._leaf_match or "
            "full_load/rules._rule_matches cannot be evaluated. Classify REVIEW; "
            "withhold the effect; never treat as satisfied."
        ),
    },
    "hard_height_limit_mm": {
        "solver_support": PARTIAL,
        "validator_support": SUPPORTED,
        "notes": (
            "Solver consumes this from profile defaults (combos.py). Validator "
            "consumes constraints['hard_height_limit_mm'] via "
            "effective_height_limit_mm and STACK_HEIGHT_LIMIT_EXCEEDED."
        ),
    },
    "preferred_height_mm": {
        "solver_support": PARTIAL,
        "validator_support": SUPPORTED,
        "notes": (
            "Solver reads profile defaults; validator reads the same-named "
            "constraints key. A preference is not a hard cap."
        ),
    },
    "allow_rotation": {
        "solver_support": PARTIAL,
        "validator_support": SUPPORTED,
        "notes": (
            "Actual orientation authority is package.can_rotate_90, not an "
            "options key. Validator emits ROTATION_NOT_ALLOWED and "
            "ORIENTATION_MISMATCH from the final placement."
        ),
    },
    "stack_compatibility": {
        "solver_support": PARTIAL,
        "validator_support": SUPPORTED,
        "notes": (
            "Profile defaults.stack_compatibility drives build_groups and group "
            "policies. Validator reads constraints['stack_compatibility'] and "
            "re-derives STACK_INCOMPATIBLE. Compiler does not mutate profiles."
        ),
    },
    "group_prefixes": {
        "solver_support": PARTIAL,
        "validator_support": SUPPORTED,
        "notes": (
            "Derived from profile defaults; validator accepts "
            "constraints['group_prefixes'] for group_of()."
        ),
    },
    "same_size": {
        "solver_support": PARTIAL,
        "validator_support": SUPPORTED,
        "notes": (
            "Validator reads constraints['same_size'] and re-judges SAME_SIZE_"
            "ONLY_VIOLATED from placed dimensions, not solver stack lists."
        ),
    },
    "door_clearance": {
        "solver_support": SUPPORTED,
        "validator_support": SUPPORTED,
        "notes": "container_specs door dimensions; validator DOOR_* findings.",
    },
    "top_load": {
        "solver_support": PARTIAL,
        "validator_support": SUPPORTED,
        "notes": (
            "Validator emits TOP_LOAD_EXCEEDED / TOP_LOAD_UNVERIFIED from the "
            "placement tree; solver relies on package top-load declarations."
        ),
    },
    "payload_limit": {
        "solver_support": SUPPORTED,
        "validator_support": SUPPORTED,
        "notes": "Container profile max_payload_kg; validator PAYLOAD_EXCEEDED.",
    },
    "prohibit_cross_container_split": {
        "solver_support": PARTIAL,
        "validator_support": UNSUPPORTED,
        "notes": (
            "Only the shadow portfolio reports group_integrity.split_groups; "
            "validate() is called per container and cannot judge a split."
        ),
    },
    "pair_with": {
        "solver_support": PARTIAL,
        "validator_support": UNSUPPORTED,
        "notes": "build_groups pairs by name/category; validator has no pair rule.",
    },
    "color_group": {
        "solver_support": PARTIAL,
        "validator_support": UNSUPPORTED,
        "notes": (
            "options.prefer_same_container_same_name and profile objectives are "
            "preferences only; validator has no colour check."
        ),
    },
    "container_preference": {
        "solver_support": PARTIAL,
        "validator_support": UNSUPPORTED,
        "notes": "A placement objective; not a legal constraint.",
    },
    "priority": {
        "solver_support": PARTIAL,
        "validator_support": UNSUPPORTED,
        "notes": (
            "customer_rules sorts rules by priority and merges fields; validator "
            "does not read rule priority."
        ),
    },
    "set_warning": {
        "solver_support": UNSUPPORTED,
        "validator_support": UNSUPPORTED,
        "notes": "Advisory text only; carry as diagnostic, never as a constraint.",
    },
    "require_manual_confirmation": {
        "solver_support": UNSUPPORTED,
        "validator_support": UNSUPPORTED,
        "notes": "Must remain an explicit REVIEW item, never auto-satisfied.",
    },
    "min_support_ratio": {
        "solver_support": PARTIAL,
        "validator_support": UNSUPPORTED,
        "notes": (
            "Solver profile carries min_support_ratio; validator re-derives "
            "support geometry with its own criteria and has no such input key."
        ),
    },
    "max_stack_height_mm": {
        "solver_support": PARTIAL,
        "validator_support": PARTIAL,
        "notes": (
            "Not a validator input key; only mappable to hard_height_limit_mm, "
            "which is a stronger claim than the original field. REVIEW unless "
            "the caller explicitly authorises that mapping."
        ),
    },
    "odd_group_mode": {
        "solver_support": SUPPORTED,
        "validator_support": UNSUPPORTED,
        "notes": (
            "engine options key (pair_only|triple_first). Search control, not a "
            "customer rule; it never changes the strict rule snapshot."
        ),
    },
    "exception_mode": {
        "solver_support": SUPPORTED,
        "validator_support": UNSUPPORTED,
        "notes": (
            "Preview-only whitelist in engine.EXCEPTION_WHITELIST. The compiler "
            "never emits it for compliance; doing so would relax customer rules."
        ),
    },
    "unknown_action": {
        "solver_support": UNSUPPORTED,
        "validator_support": UNSUPPORTED,
        "notes": "Action outside customer_rules.ACTIONS; fail closed.",
    },
    # V5.2: PREFERENCE-only Hybrid candidate scoring effects.  Solver support is
    # PARTIAL at the closed 2D-vocabulary level (formal 2D solve_full_load does
    # not consume preference_rules) and UNSUPPORTED by validate(); the Hybrid
    # 3D candidate ranker is the actual executor.  Never a HARD legality claim.
    "pref_dense_packing": {
        "solver_support": PARTIAL,
        "validator_support": UNSUPPORTED,
        "notes": (
            "Hybrid 3D candidate scoring preference: favours higher floor/volume "
            "utilization among P0/P1-equal candidates. Formal 2D solver and "
            "validate() do not consume it; never a HARD constraint."
        ),
    },
    "pref_heavy_at_bottom": {
        "solver_support": PARTIAL,
        "validator_support": UNSUPPORTED,
        "notes": (
            "Hybrid 3D candidate scoring preference: favours lower mass-weighted "
            "centre of gravity. Distinct from HARD heavy_at_bottom (REVIEW); "
            "scores neutral when no mass evidence exists."
        ),
    },
    "pref_fragile_on_top": {
        "solver_support": PARTIAL,
        "validator_support": UNSUPPORTED,
        "notes": (
            "Hybrid 3D candidate scoring preference: favours higher mean z of "
            "fragile-marked cargo. Neutral when no fragile evidence exists."
        ),
    },
    "pref_group_together": {
        "solver_support": PARTIAL,
        "validator_support": UNSUPPORTED,
        "notes": (
            "Hybrid 3D candidate scoring preference: favours tighter XY spread "
            "within color_group/category groups; never overrides stack bans."
        ),
    },
    "pref_wall_hugging": {
        "solver_support": PARTIAL,
        "validator_support": UNSUPPORTED,
        "notes": "Hybrid 3D candidate scoring preference: favours wall/edge-adjacent placements.",
    },
    "pref_weight_balance": {
        "solver_support": PARTIAL,
        "validator_support": UNSUPPORTED,
        "notes": (
            "Hybrid 3D candidate scoring preference: favours mass-weighted XY "
            "centre near container centre; never replaces PAYLOAD_EXCEEDED."
        ),
    },
    "pref_low_handling": {
        "solver_support": PARTIAL,
        "validator_support": UNSUPPORTED,
        "notes": "Hybrid 3D candidate scoring preference: favours fewer tiers and lower max height.",
    },
    "pref_one_side": {
        "solver_support": PARTIAL,
        "validator_support": UNSUPPORTED,
        "notes": "V6 generic rule tag preference: Hybrid 3D candidate scoring (P2.5) only; never a HARD legality claim.",
    },
    "pref_center_channel": {
        "solver_support": PARTIAL,
        "validator_support": UNSUPPORTED,
        "notes": "V6 generic rule tag preference: Hybrid 3D candidate scoring (P2.5) only; never a HARD legality claim.",
    },
    "pref_corner_first": {
        "solver_support": PARTIAL,
        "validator_support": UNSUPPORTED,
        "notes": "V6 generic rule tag preference: Hybrid 3D candidate scoring (P2.5) only; never a HARD legality claim.",
    },
    "pref_door_clear": {
        "solver_support": PARTIAL,
        "validator_support": UNSUPPORTED,
        "notes": "V6 generic rule tag preference: Hybrid 3D candidate scoring (P2.5) only; never a HARD legality claim.",
    },
    "pref_front_clear": {
        "solver_support": PARTIAL,
        "validator_support": UNSUPPORTED,
        "notes": "V6 generic rule tag preference: Hybrid 3D candidate scoring (P2.5) only; never a HARD legality claim.",
    },
    "pref_floor_first": {
        "solver_support": PARTIAL,
        "validator_support": UNSUPPORTED,
        "notes": "V6 generic rule tag preference: Hybrid 3D candidate scoring (P2.5) only; never a HARD legality claim.",
    },
    "pref_compact_footprint": {
        "solver_support": PARTIAL,
        "validator_support": UNSUPPORTED,
        "notes": "V6 generic rule tag preference: Hybrid 3D candidate scoring (P2.5) only; never a HARD legality claim.",
    },
    "pref_aligned_rows": {
        "solver_support": PARTIAL,
        "validator_support": UNSUPPORTED,
        "notes": "V6 generic rule tag preference: Hybrid 3D candidate scoring (P2.5) only; never a HARD legality claim.",
    },
    "pref_low_door_side_height": {
        "solver_support": PARTIAL,
        "validator_support": UNSUPPORTED,
        "notes": "V6 generic rule tag preference: Hybrid 3D candidate scoring (P2.5) only; never a HARD legality claim.",
    },
    "pref_big_heavy_low": {
        "solver_support": PARTIAL,
        "validator_support": UNSUPPORTED,
        "notes": "V6 generic rule tag preference: Hybrid 3D candidate scoring (P2.5) only; never a HARD legality claim.",
    },
    "pref_big_inside_small_door": {
        "solver_support": PARTIAL,
        "validator_support": UNSUPPORTED,
        "notes": "V6 generic rule tag preference: Hybrid 3D candidate scoring (P2.5) only; never a HARD legality claim.",
    },
    "pref_heavy_front": {
        "solver_support": PARTIAL,
        "validator_support": UNSUPPORTED,
        "notes": "V6 generic rule tag preference: Hybrid 3D candidate scoring (P2.5) only; never a HARD legality claim.",
    },
    "pref_heavy_door": {
        "solver_support": PARTIAL,
        "validator_support": UNSUPPORTED,
        "notes": "V6 generic rule tag preference: Hybrid 3D candidate scoring (P2.5) only; never a HARD legality claim.",
    },
    "pref_lateral_balance": {
        "solver_support": PARTIAL,
        "validator_support": UNSUPPORTED,
        "notes": "V6 generic rule tag preference: Hybrid 3D candidate scoring (P2.5) only; never a HARD legality claim.",
    },
    "pref_longitudinal_balance": {
        "solver_support": PARTIAL,
        "validator_support": UNSUPPORTED,
        "notes": "V6 generic rule tag preference: Hybrid 3D candidate scoring (P2.5) only; never a HARD legality claim.",
    },
    "pref_dense_bottom": {
        "solver_support": PARTIAL,
        "validator_support": UNSUPPORTED,
        "notes": "V6 generic rule tag preference: Hybrid 3D candidate scoring (P2.5) only; never a HARD legality claim.",
    },
    "pref_light_on_top": {
        "solver_support": PARTIAL,
        "validator_support": UNSUPPORTED,
        "notes": "V6 generic rule tag preference: Hybrid 3D candidate scoring (P2.5) only; never a HARD legality claim.",
    },
    "pref_no_press_fragile": {
        "solver_support": PARTIAL,
        "validator_support": UNSUPPORTED,
        "notes": "V6 generic rule tag preference: Hybrid 3D candidate scoring (P2.5) only; never a HARD legality claim.",
    },
    "pref_same_size_tower": {
        "solver_support": PARTIAL,
        "validator_support": UNSUPPORTED,
        "notes": "V6 generic rule tag preference: Hybrid 3D candidate scoring (P2.5) only; never a HARD legality claim.",
    },
    "pref_large_on_floor": {
        "solver_support": PARTIAL,
        "validator_support": UNSUPPORTED,
        "notes": "V6 generic rule tag preference: Hybrid 3D candidate scoring (P2.5) only; never a HARD legality claim.",
    },
    "pref_equal_layers": {
        "solver_support": PARTIAL,
        "validator_support": UNSUPPORTED,
        "notes": "V6 generic rule tag preference: Hybrid 3D candidate scoring (P2.5) only; never a HARD legality claim.",
    },
    "pref_category_cluster": {
        "solver_support": PARTIAL,
        "validator_support": UNSUPPORTED,
        "notes": "V6 generic rule tag preference: Hybrid 3D candidate scoring (P2.5) only; never a HARD legality claim.",
    },
    "pref_priority_door": {
        "solver_support": PARTIAL,
        "validator_support": UNSUPPORTED,
        "notes": "V6 generic rule tag preference: Hybrid 3D candidate scoring (P2.5) only; never a HARD legality claim.",
    },
    "pref_tall_wall": {
        "solver_support": PARTIAL,
        "validator_support": UNSUPPORTED,
        "notes": "V6 generic rule tag preference: Hybrid 3D candidate scoring (P2.5) only; never a HARD legality claim.",
    },
    "pref_supported_full": {
        "solver_support": PARTIAL,
        "validator_support": UNSUPPORTED,
        "notes": "V6 generic rule tag preference: Hybrid 3D candidate scoring (P2.5) only; never a HARD legality claim.",
    },
    "pref_heavy_bottom_half": {
        "solver_support": PARTIAL,
        "validator_support": UNSUPPORTED,
        "notes": "V6 generic rule tag preference: Hybrid 3D candidate scoring (P2.5) only; never a HARD legality claim.",
    },
    "pref_uniform_tier_height": {
        "solver_support": PARTIAL,
        "validator_support": UNSUPPORTED,
        "notes": "V6 generic rule tag preference: Hybrid 3D candidate scoring (P2.5) only; never a HARD legality claim.",
    },
    "pref_big_to_wall": {
        "solver_support": PARTIAL,
        "validator_support": UNSUPPORTED,
        "notes": "V6 generic rule tag preference: Hybrid 3D candidate scoring (P2.5) only; never a HARD legality claim.",
    },
    "pref_stack_same_group": {
        "solver_support": PARTIAL,
        "validator_support": UNSUPPORTED,
        "notes": "V6 generic rule tag preference: Hybrid 3D candidate scoring (P2.5) only; never a HARD legality claim.",
    },
    "pref_avoid_tall_front": {
        "solver_support": PARTIAL,
        "validator_support": UNSUPPORTED,
        "notes": "V6 generic rule tag preference: Hybrid 3D candidate scoring (P2.5) only; never a HARD legality claim.",
    },
    "pref_quadrant_balance": {
        "solver_support": PARTIAL,
        "validator_support": UNSUPPORTED,
        "notes": "V6 generic rule tag preference: Hybrid 3D candidate scoring (P2.5) only; never a HARD legality claim.",
    },
    "pref_heavy_not_top": {
        "solver_support": PARTIAL,
        "validator_support": UNSUPPORTED,
        "notes": "V6 generic rule tag preference: Hybrid 3D candidate scoring (P2.5) only; never a HARD legality claim.",
    },
}

#: customer_rules action -> compiler effect type.
ACTION_EFFECT: dict[str, str] = {
    "force_stack": "min_stack_layers",
    "allow_stack": "max_stack_layers",
    "prohibit_stack": "max_stack_layers",
    "set_max_layers": "max_stack_layers",
    "set_min_layers": "min_stack_layers",
    "set_exact_layers": "exact_stack_layers",
    "set_preferred_layers": "max_stack_layers",
    "set_preferred_height_mm": "preferred_height_mm",
    "set_hard_height_limit_mm": "hard_height_limit_mm",
    "set_allow_rotation": "allow_rotation",
    "set_color_group": "color_group",
    "set_preferred_container_group": "container_preference",
    "set_container_preference": "container_preference",
    "set_priority": "priority",
    "require_manual_confirmation": "require_manual_confirmation",
    "set_warning": "set_warning",
    "prohibit_cross_container_split": "prohibit_cross_container_split",
    "set_pair_with": "pair_with",
    "set_allowed_with": "stack_compatibility",
    "set_prohibited_with": "stack_compatibility",
    "set_max_stack_height_mm": "max_stack_height_mm",
    "set_min_support_ratio": "min_support_ratio",
    "prefer_dense_packing": "pref_dense_packing",
    "prefer_heavy_at_bottom": "pref_heavy_at_bottom",
    "prefer_fragile_on_top": "pref_fragile_on_top",
    "prefer_group_together": "pref_group_together",
    "prefer_wall_hugging": "pref_wall_hugging",
    "prefer_weight_balance": "pref_weight_balance",
    "prefer_low_handling": "pref_low_handling",
    "prefer_one_side": "pref_one_side",
    "prefer_center_channel": "pref_center_channel",
    "prefer_corner_first": "pref_corner_first",
    "prefer_door_clear": "pref_door_clear",
    "prefer_front_clear": "pref_front_clear",
    "prefer_floor_first": "pref_floor_first",
    "prefer_compact_footprint": "pref_compact_footprint",
    "prefer_aligned_rows": "pref_aligned_rows",
    "prefer_low_door_side_height": "pref_low_door_side_height",
    "prefer_big_heavy_low": "pref_big_heavy_low",
    "prefer_big_inside_small_door": "pref_big_inside_small_door",
    "prefer_heavy_front": "pref_heavy_front",
    "prefer_heavy_door": "pref_heavy_door",
    "prefer_lateral_balance": "pref_lateral_balance",
    "prefer_longitudinal_balance": "pref_longitudinal_balance",
    "prefer_dense_bottom": "pref_dense_bottom",
    "prefer_light_on_top": "pref_light_on_top",
    "prefer_no_press_fragile": "pref_no_press_fragile",
    "prefer_same_size_tower": "pref_same_size_tower",
    "prefer_large_on_floor": "pref_large_on_floor",
    "prefer_equal_layers": "pref_equal_layers",
    "prefer_category_cluster": "pref_category_cluster",
    "prefer_priority_door": "pref_priority_door",
    "prefer_tall_wall": "pref_tall_wall",
    "prefer_supported_full": "pref_supported_full",
    "prefer_heavy_bottom_half": "pref_heavy_bottom_half",
    "prefer_uniform_tier_height": "pref_uniform_tier_height",
    "prefer_big_to_wall": "pref_big_to_wall",
    "prefer_stack_same_group": "pref_stack_same_group",
    "prefer_avoid_tall_front": "pref_avoid_tall_front",
    "prefer_quadrant_balance": "pref_quadrant_balance",
    "prefer_heavy_not_top": "pref_heavy_not_top",
}

#: Condition fields with a known data source in manifest.CargoPackage,
#: full_load/rules.ParsedCargo or customer_rules' own conventions.  Anything
#: outside this set is an unknown attribute: REVIEW, never silent success.
KNOWN_CONDITION_FIELDS = frozenset({
    "case_id", "cargo_id", "physical_package_id", "description", "cargo_name",
    "name", "remarks", "packing_note", "color_group", "source_color_group",
    "fill_color", "color", "category", "p_sales_exact_two_layers",
    "package_type", "supplier", "fragile", "stackable", "stackable_known",
    "max_stack_layers", "min_stack_layers", "exact_stack_layers",
    "gross_weight_kg", "net_weight_kg", "length_mm", "width_mm", "height_mm",
    "package_quantity", "package_count", "package_count_basis", "declared_top_load_kg",
    "source_file", "source_sheet", "source_row", "confidence",
})

#: Closed set of keys validate() actually reads from its ``constraints`` dict.
VALIDATOR_CONSTRAINT_KEYS = (
    "hard_height_limit_mm",
    "preferred_height_mm",
    "group_prefixes",
    "stack_compatibility",
    "enforce_exact_layers",
    "same_size",
)


def effect_for_action(action_name: Any) -> str:
    return ACTION_EFFECT.get(str(action_name or ""), "unknown_action")


def capability_of(effect: Any) -> dict[str, str]:
    """Never guess: an effect absent from the matrix is explicitly UNKNOWN."""
    entry = CAPABILITY_MATRIX.get(str(effect)) or {
        "solver_support": UNKNOWN,
        "validator_support": UNKNOWN,
        "notes": "Effect type not present in the closed Stage D capability matrix.",
    }
    return {
        "solver_support": entry["solver_support"],
        "validator_support": entry["validator_support"],
        "notes": entry["notes"],
    }


def matrix_snapshot() -> dict[str, dict[str, str]]:
    """Defensive copy for reports/tests; the module matrix stays immutable by convention."""
    return {key: dict(value) for key, value in CAPABILITY_MATRIX.items()}
