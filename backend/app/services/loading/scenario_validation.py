"""Independent DEMO2026001 / Demo rule validation for a generated plan.

The validator works from placements and the original CargoCase map, not from
the solver's optimistic flags.  It can reject or accept an old plan after a
customer-rule revision without changing any cargo data.
"""

from __future__ import annotations

from collections import defaultdict

CASE_PREFIXES = ("DLLS", "LS", "ZZ", "ZY", "XY", "JS")


def prefix(case_id: str | None) -> str:
    value = (case_id or "").upper()
    for item in CASE_PREFIXES:
        if value.startswith(item):
            return item
    return "OTHER"


def is_p_sales(remarks: str | None) -> bool:
    """The P marking, in any of its confirmed spellings.

    Delegates to ``customer_rules.is_p_sales`` so the validator and the rule
    engine cannot drift apart: before this, the validator only understood the
    literal ``P（双层）`` while the engine understood more, and a plan could be
    judged against a different definition of the same package.
    """
    from app.services.loading.customer_rules import is_p_sales as _shared

    return _shared(remarks)


def _stacks(plan: dict) -> dict[str, list[dict]]:
    groups: dict[str, list[dict]] = defaultdict(list)
    for placement in (plan.get("solve") or {}).get("placements") or []:
        groups[str(placement.get("stack_id") or placement.get("cargo_id"))].append(placement)
    for rows in groups.values():
        rows.sort(key=lambda r: int(r.get("tier") or 0))
    return groups


def _same_kind(kinds: list[str], kind: str) -> bool:
    return all(item == kind for item in kinds)


def validate_sample_scenario(plan: dict, packages: list[dict],
                              profile: dict) -> dict:
    by_id = {p["cargo_id"]: p for p in packages}
    defaults = profile.get("defaults") or {}
    matrix = defaults.get("stack_compatibility") or {}
    four_layer_height = float(defaults.get("dlls_ls_four_layer_height_mm", 500))
    placed_ids = [str(p.get("cargo_id")) for p in (plan.get("solve") or {}).get("placements") or []]
    errors: list[dict] = []
    warnings: list[dict] = []

    if len(set(placed_ids)) != len(placed_ids):
        errors.append({"code": "DUPLICATE_PLACEMENT", "message": "同一 CargoCase 被分配多次"})
    unknown = [cid for cid in placed_ids if cid not in by_id]
    if unknown:
        errors.append({"code": "UNKNOWN_CARGO_CASE", "message": "出现无来源 CargoCase",
                       "cases": unknown})

    stacks = _stacks(plan)
    zy_zz_pairs = 0
    p_sales_count = 0
    for stack_id, rows in stacks.items():
        cases = [by_id.get(str(r.get("cargo_id")), {}) for r in rows]
        kinds = [prefix(c.get("case_id")) for c in cases]
        heights = [float(c.get("height_mm") or 0) for c in cases]

        # ZY/ZZ: any ZY/ZZ combination is exactly two.  ZZ may additionally
        # mix with XY up to three layers.
        if "ZY" in kinds:
            if len(rows) != 2 or any(kind not in ("ZY", "ZZ") for kind in kinds):
                errors.append({
                    "code": "ZY_ZZ_MUST_BE_EXACT_TWO",
                    "message": f"{stack_id}: ZY 必须恰好双层，且只能由 ZY/ZZ 组成",
                    "stack_id": stack_id,
                    "cases": [c.get("case_id") for c in cases],
                    "kinds": kinds,
                })
            else:
                zy_zz_pairs += 1
        elif "ZZ" in kinds:
            if "XY" in kinds:
                if len(rows) > 3 or any(kind not in ("ZZ", "XY") for kind in kinds):
                    errors.append({
                        "code": "ZZ_XY_MAX_THREE",
                        "message": f"{stack_id}: ZZ+XY 混合最高三层",
                        "stack_id": stack_id,
                    })
            elif len(rows) == 1:
                # A single ZZ is allowed; the latest clarification only
                # restricts the ZY/ZZ *combinations* to two layers.
                pass
            elif len(rows) != 2 or any(kind not in ("ZZ", "ZY") for kind in kinds):
                errors.append({
                    "code": "ZZ_ONLY_DOUBLE",
                    "message": f"{stack_id}: ZZ+ZZ/ZY 必须恰好双层",
                    "stack_id": stack_id,
                })
            else:
                zy_zz_pairs += 1

        p_hit = any(is_p_sales(c.get("remarks")) for c in cases)
        if p_hit:
            p_sales_count += 1
            if len(rows) != 2:
                errors.append({
                    "code": "P_SALES_MUST_BE_EXACTLY_TWO",
                    "message": f"{stack_id}: P（双层）必须恰好两层",
                    "stack_id": stack_id,
                })

        # Compatibility: XY/DLLS/LS are same-category by default; ZY/ZZ mix.
        for idx, kind in enumerate(kinds):
            rule = matrix.get(kind) or {}
            allowed = rule.get("allowed_with")
            if allowed is not None and idx > 0:
                other = kinds[0]
                reverse = (matrix.get(other) or {}).get("allowed_with", [other])
                if other not in allowed or kind not in reverse:
                    errors.append({
                        "code": "INCOMPATIBLE_STACK",
                        "message": f"{stack_id}: {kind} 不能与 {other} 混合堆叠",
                        "stack_id": stack_id,
                        "cases": [c.get("case_id") for c in cases],
                    })
            max_layers = rule.get("max_layers")
            if max_layers is not None and len(rows) > int(max_layers):
                errors.append({
                    "code": "MAX_LAYERS_EXCEEDED",
                    "message": f"{stack_id}: {kind} 最多 {max_layers} 层",
                    "stack_id": stack_id,
                })

        # XY max 3; DLLS/LS may use 4 only when every case is 500 mm high.
        if "XY" in kinds and len(rows) > 3:
            errors.append({"code": "XY_MAX_THREE_LAYERS",
                           "message": f"{stack_id}: XY 最高三层", "stack_id": stack_id})
        if any(kind in ("DLLS", "LS") for kind in kinds):
            if len(rows) > 4:
                errors.append({"code": "FOUR_LAYER_FORBIDDEN",
                               "message": f"{stack_id}: 客户确认最多四层", "stack_id": stack_id})
            elif len(rows) == 4 and any(h > four_layer_height + 1e-6 for h in heights):
                errors.append({
                    "code": "FOUR_LAYER_HEIGHT_NOT_500",
                    "message": f"{stack_id}: DLLS/LS 仅单件高度 500 mm 时允许四层",
                    "stack_id": stack_id,
                })

        masses = [float(c.get("gross_weight_kg") or 0) for c in cases]
        if any(masses[i] + 1e-6 < masses[i + 1] for i in range(len(masses) - 1)):
            errors.append({"code": "WEIGHT_ORDER_VIOLATION",
                           "message": f"{stack_id}: 上层重量大于下层", "stack_id": stack_id})
        for idx, row in enumerate(rows):
            if idx > 0 and not row.get("support_below"):
                errors.append({"code": "UNSUPPORTED_TOP",
                               "message": f"{stack_id}: 第 {idx + 1} 层无完整支撑",
                               "stack_id": stack_id})
        total_height = sum(heights)
        if total_height > 2150 + 1e-6:
            errors.append({"code": "HEIGHT_LIMIT_EXCEEDED",
                           "message": f"{stack_id}: 总高 {total_height:.0f} mm > 2150 mm",
                           "stack_id": stack_id})
        elif total_height > 2100 + 1e-6:
            warnings.append({"code": "HEIGHT_PREFERRED_EXCEEDED",
                             "message": f"{stack_id}: 总高 {total_height:.0f} mm 在 2100–2150 边界",
                             "stack_id": stack_id})

    zy_count = sum(1 for p in packages if prefix(p.get("case_id")) == "ZY")
    zz_count = sum(1 for p in packages if prefix(p.get("case_id")) == "ZZ")
    validation = (plan.get("validation") or {}).get("status")
    status = "VALID" if not errors and not warnings else "CONDITIONAL" if not errors else "INVALID"
    return {
        "status": status,
        "errors": errors,
        "warnings": warnings,
        "zy_count": zy_count,
        "zz_count": zz_count,
        "zy_zz_pairs": zy_zz_pairs,
        "p_sales_stacks": p_sales_count,
        "stack_count": len(stacks),
        "three_layer_stacks": sum(1 for rows in stacks.values() if len(rows) == 3),
        "four_layer_stacks": sum(1 for rows in stacks.values() if len(rows) >= 4),
        "weight_basis_pending": True,
        "formal_ready": False,
        "solver_validation_status": validation,
    }
