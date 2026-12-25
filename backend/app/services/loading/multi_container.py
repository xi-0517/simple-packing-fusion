"""Customer-adaptive multi-container deterministic allocation.

This layer never knows a customer name.  It receives a profile's resolved
constraints/objectives and the same CargoPackage objects used by the existing
solver.  The actual spatial solve remains ``build_plan``/``solve_two_layer``.
"""

from __future__ import annotations

from dataclasses import replace

from . import condition_library
from .container_specs import ContainerProfile, get_profile
from .container_slots import (SOURCE_PRESET, SlotSpec, resolve_slots,
                              slot_summary)
from .customer_rules import apply_rules_to_packages, is_p_sales
from .manifest import CargoPackage, CargoRow, CellValue, expand_packages
from .plan_service import build_plan
from . import weight_semantics as wsem
from .scoring import bin_rank, score_multi_container


def coerce_rows(rows) -> list[CargoRow]:
    """Accept the JSON row scan as well as in-process ``CargoRow`` objects.

    The three callers of ``plan_multi_container`` sit in different API modules;
    giving each of them its own deserialiser is how the same field quietly gets
    read differently in each path.  One conversion here keeps the geometry, the
    footer scan and the report fed by the same objects.
    """
    out: list[CargoRow] = []
    for item in rows or []:
        if isinstance(item, CargoRow):
            out.append(item)
            continue
        if not isinstance(item, dict):
            continue
        cells = {
            key: CellValue(
                raw=value.get("raw"),
                column_letter=value.get("column_letter"),
                header=value.get("header"),
                formula=value.get("formula"),
                cached_missing=bool(value.get("cached_missing")),
            )
            for key, value in (item.get("cells") or {}).items()
            if isinstance(value, dict)
        }
        try:
            row_index = int(item.get("row_index", 0) or 0)
        except (TypeError, ValueError):
            row_index = 0
        out.append(CargoRow(sheet=item.get("sheet", ""), row_index=row_index,
                            cells=cells, is_summary=bool(item.get("is_summary"))))
    return out


def _slot_strategy(strategy: dict, condition_set, label: str) -> tuple[dict, list]:
    """Per-container compile, delegating the rules to the condition library."""
    if condition_set is None:
        return dict(strategy), list(strategy.get("conditions") or [])
    return condition_library.compile_for_slot(strategy, condition_set, label)


def _quality_scope_note(is_subset: bool, rows: list[CargoRow]) -> dict:
    """Say plainly which quality checks ran for this plan.

    An empty reconciliation section used to be indistinguishable from "the
    totals were checked and agreed".  This block is the difference between a
    check that was not applicable, one that was skipped for lack of data, and
    one that actually ran.
    """
    has_rows = bool(rows)
    if is_subset:
        note = ("源表合计为整票口径，未与各单柜装载比对；逐件尺寸/重量/朝向核对已在每柜执行。"
                + ("公式缓存缺失等文件级检查依据传入的行扫描执行。"
                   if has_rows else "未提供行扫描，文件级检查（公式缓存）未执行。"))
    else:
        note = ("单柜方案：源表合计与本次装载同口径，已参与核对。" if has_rows else
                "单柜方案但未提供行扫描：仅执行逐件核对，表尾合计与公式缓存检查未执行。")
    return {
        "rows_checked": len(rows),
        "scope": "PER_CONTAINER_SUBSET" if is_subset else "SINGLE_CONTAINER",
        "source_totals_compared": (not is_subset) and has_rows,
        "row_level_checks_run": has_rows,
        "note": note,
    }


def _capacity_of(profile: ContainerProfile) -> float:
    """Geometric cubic capacity of one slot, read from its own profile.

    Volume is only a pre-filter for the allocator — the spatial solve decides
    what actually fits — but it must come from the slot, not from a code: two
    slots can share a code and differ in length, and reading the preset would
    then give both of them the same capacity.
    """
    dims = (profile.internal_length_mm, profile.internal_width_mm,
            profile.internal_height_mm)
    if not dims or not all(dims):
        return 0.0
    return (float(dims[0]) * float(dims[1]) * float(dims[2])) / 1e9


def _capacity_m3(code: str) -> float:
    """Capacity of a container type, for callers that only have a code."""
    try:
        return _capacity_of(get_profile(code))
    except KeyError:
        return 0.0


def _volume(p: CargoPackage) -> float:
    return ((p.length_mm or 0) * (p.width_mm or 0) * (p.height_mm or 0)) / 1e9


def _mass(p: CargoPackage) -> float:
    # The mass the package is planned with; a net-only package still weighs
    # something, so allocation must not fall back to zero.
    return wsem.mass_of(p) or 0.0


def _payload_of(profile: ContainerProfile) -> float:
    return float(profile.max_payload_kg or 0.0)


def _payload_kg(code: str) -> float:
    """Payload of a container type, for callers that only have a code."""
    try:
        return _payload_of(get_profile(code))
    except KeyError:
        return 0.0


def _clone_slot(specs: list[SlotSpec], profiles: list[ContainerProfile]) -> tuple[SlotSpec, ContainerProfile]:
    """Repeat the last slot, so an auto-added container keeps its dimensions.

    A fourth box added on the fly is "another one of what we already had"; giving
    it the global preset instead would silently change size mid-plan.
    """
    if specs and profiles:
        last = specs[-1]
        return (SlotSpec(slot_index=len(specs), code=last.code,
                         overrides=dict(last.overrides), source=last.source,
                         template_id=last.template_id,
                         template_name=last.template_name),
                profiles[-1])
    base = get_profile("40GP")
    return SlotSpec(slot_index=0, code=base.code, source=SOURCE_PRESET), base


def _customer_constraint_options(defaults: dict) -> dict:
    """Customer constraints every container solve must respect.

    The height cap and the stacking matrix travel with the solve instead of
    being re-declared per container, so a container can never be solved against
    a different rule set than its siblings.
    """
    out = {
        "hard_height_limit_mm": defaults.get("hard_height_limit_mm"),
        "preferred_height_mm": defaults.get("preferred_height_mm"),
        "stack_compatibility": defaults.get("stack_compatibility") or {},
        "group_prefixes": defaults.get("group_prefixes") or [],
        "enforce_exact_layers": defaults.get("enforce_exact_layers", True),
        "same_size_stacking": defaults.get("same_size_stacking"),
        # Physical relaxations stated by the customer file.  They travel with the
        # solve like the height cap does, so a slot can never be solved more
        # permissively than the profile says.  The stacking policy block is the
        # only source; nothing is defaulted here.
        **_stacking_policy_options(defaults),
    }
    return {k: v for k, v in out.items() if v is not None}


STACKING_POLICY_KEYS = (
    "mass_inversion_tolerance_pct",
    "enforce_volume_monotonic",
    "oversize_base_area_ratio",
    "stack_fill_strategy",
    # Allow a profile to declare the pairing rule once it is confirmed to apply
    # to every order.  Nothing is declared today: historical sample runs pass
    # ``pairing_mode`` as a per-shipment strategy option instead.
    "pairing_mode",
    "pairing_footprint_ratio",
)


def _stacking_policy_options(defaults: dict) -> dict:
    """Copy the customer's stacking policy keys, and only those keys.

    Accepting both the nested ``stacking_policy`` block and flat defaults keeps
    older profiles working while giving new ones one place to declare how
    strictly weight inversion and volume monotonicity are read.
    """
    policy = dict(defaults.get("stacking_policy") or {})
    for key in STACKING_POLICY_KEYS:
        if key in defaults and key not in policy:
            policy[key] = defaults[key]
    return {key: policy[key] for key in STACKING_POLICY_KEYS if key in policy}


def _apply_constraints(packages: list[CargoPackage], profile: dict) -> tuple[list[CargoPackage], list[dict], list[dict]]:
    rules = profile.get("rules") or []
    defaults = profile.get("defaults") or {}
    applied = apply_rules_to_packages(packages, rules, defaults)
    out: list[CargoPackage] = []
    explanations = applied["results"]
    by_id = {item["entity_id"]: item for item in explanations}
    for package in packages:
        resolution = by_id.get(package.physical_package_id or package.cargo_id)
        if not resolution:
            out.append(package)
            continue
        constraints = resolution.get("constraints") or {}
        stackable = package.stackable
        known = package.stackable_known
        if constraints.get("prohibit_stack") is True:
            stackable, known = False, True
        elif constraints.get("allow_stack") is True or constraints.get("forced_stack") is True:
            stackable, known = True, True
        max_layers = constraints.get("max_layers")
        if max_layers is not None:
            max_layers = int(max_layers)
        min_layers = constraints.get("min_layers")
        exact_layers = constraints.get("exact_layers")
        out.append(replace(
            package,
            stackable=stackable,
            stackable_known=known,
            # The rule engine reads REMARKS itself, so a package built outside
            # the importer would otherwise carry the constraint but not the flag
            # the validator looks for.  Keep them in step here.
            p_sales_exact_two_layers=bool(package.p_sales_exact_two_layers)
            or is_p_sales(package.remarks),
            max_stack_layers=max_layers if max_layers is not None else package.max_stack_layers,
            # The floor and the exact count travel on the package too; a solver
            # that only reads ``max_stack_layers`` would keep treating "exactly
            # two" as "at most two".
            min_stack_layers=(int(min_layers) if min_layers is not None else package.min_stack_layers),
            exact_stack_layers=(int(exact_layers) if exact_layers is not None else package.exact_stack_layers),
            can_rotate_90=(constraints.get("allow_rotation")
                           if constraints.get("allow_rotation") is not None else package.can_rotate_90),
            color_group=constraints.get("color_group") or package.color_group,
            rule_constraints=constraints,
        ))
    return out, explanations, applied["conflicts"]


#: Worst-last: a shipment is no better than its weakest container.  PARTIAL,
#: SEARCH_INCOMPLETE and NOT_ENOUGH_DATA all mean "there is no result here",
#: which is why they sit below CONDITIONAL instead of beside it.
_STATUS_SEVERITY = ["FEASIBLE", "CONDITIONAL", "PARTIAL", "SEARCH_INCOMPLETE",
                    "INFEASIBLE", "NOT_ENOUGH_DATA"]


def _overall_status(containers: list[dict]) -> str:
    """The weakest status any container reported, for the shipment as a whole.

    A container whose status cannot be read is not evidence of success: an
    unknown badge is reported as "not enough data", because the one thing this
    number must never do is make a shipment look better than its parts.
    """
    if not containers:
        return "NOT_ENOUGH_DATA"
    worst = 0
    for container in containers:
        status = str(container.get("status") or "").upper()
        if status not in _STATUS_SEVERITY:
            return "NOT_ENOUGH_DATA"
        worst = max(worst, _STATUS_SEVERITY.index(status))
    return _STATUS_SEVERITY[worst]


def _weight_evidence(audit: dict | None) -> dict:
    """Compact, page-ready summary of what the weight figures rest on."""
    if not audit:
        return {}
    declared = audit.get("declared") or {}
    detail = audit.get("detail") or {}
    return {
        "status": audit.get("status"),
        "payload_basis": audit.get("payload_basis"),
        "formal_payload_allowed": audit.get("formal_payload_allowed"),
        "container_attribution": audit.get("container_attribution"),
        "detail_line_total_kg": detail.get("line_total_kg"),
        "detail_net_kg": detail.get("net_kg"),
        "detail_net_source": detail.get("net_source"),
        "declared_net_kg": declared.get("net_kg"),
        "declared_gross_kg": declared.get("gross_kg"),
        "container_net_total_kg": declared.get("container_net_total_kg"),
        "container_gross_total_kg": declared.get("container_gross_total_kg"),
        "differences": audit.get("differences") or {},
        "warnings": audit.get("warnings") or [],
    }


def plan_multi_container(packages: list[CargoPackage], container_codes: list[str] | None = None,
                         strategy_options: dict | None = None, profile: dict | None = None,
                         weight_audit: dict | None = None,
                         slots: list | None = None,
                         assignment: list[list[str]] | None = None,
                         rows: list[CargoRow] | list[dict] | None = None,
                         *,
                         search_seeds: list[int] | None = None,
                         search_restarts: int | None = None) -> dict:
    """Plan a shipment across container slots.

    ``search_seeds`` / ``search_restarts`` are additive SEARCH CONTROLS for the
    V3.1 Multi-Start evaluation only.  One seed per slot; ``None`` keeps the
    historical production behaviour byte-for-byte.

    ``slots`` is the per-slot form: each entry may carry its own dimensions, and
    the allocator, the capacity pre-filter, the payload limit and the spatial
    solve then all read that slot's profile rather than the global preset its
    code points at.  ``container_codes`` remains the shorthand for "these boxes,
    each with its preset dimensions", so older callers are unaffected.

    ``rows`` is the parsed workbook row scan.  Passing it through restores the
    file-level checks (a formula cell with no cached value, for instance) that
    were silently lost when the multi-container path called ``build_plan([])``.
    Each container receives the whole row scan but is told it holds only a
    subset, so the workbook's shipment-wide footer is never compared with one
    container's own total.
    """
    profile = profile or {}
    defaults = profile.get("defaults") or {}
    objectives = profile.get("objectives") or []
    rules = profile.get("rules") or []
    materialized = expand_packages(packages)
    constrained, explanations, conflicts = _apply_constraints(materialized, profile)
    if conflicts:
        return {"ok": False, "conflicts": conflicts, "explanations": explanations,
                "containers": [], "unplaced": [p.to_dict() for p in constrained],
                "profile_snapshot": profile}
    requested_codes = list(container_codes or defaults.get("container_types") or ["40GP"])
    allow_auto_add = bool(defaults.get("allow_container_auto_add", False))
    max_count = int(defaults.get("container_count", len(requested_codes)) or len(requested_codes))
    if container_codes or slots:
        # An explicit selection is a user-chosen scenario, including a deliberate
        # fourth-container fallback; do not truncate it to the profile default.
        max_count = max(max_count, len(requested_codes) if not slots else len(slots))
    if len(requested_codes) > max_count and not allow_auto_add:
        requested_codes = requested_codes[:max_count]

    # Resolve every slot before allocating: a slot's own dimensions decide both
    # the capacity filter and the payload ceiling, so resolving late would let
    # the allocator rank containers by a box that is not the one being loaded.
    missing = []
    for code in requested_codes:
        try:
            get_profile(code)
        except KeyError:
            missing.append(code)
    if slots:
        for item in slots:
            code = (item.get("code") or item.get("container_code")) if isinstance(item, dict) else item
            if code and not isinstance(code, str):
                code = str(code)
            if not code:
                continue
            try:
                get_profile(str(code))
            except KeyError:
                if str(code) not in missing:
                    missing.append(str(code))
    if missing:
        return {
            "ok": False, "containers": [], "container_count": 0,
            "requested_container_count": max_count,
            "placed_count": 0, "package_count": len(constrained),
            "unplaced": [p.to_dict() for p in constrained],
            "conflicts": [{
                "code": "MISSING_CONTAINER_PROFILE",
                "message": f"Container Profile Library 缺少箱型规格：{', '.join(sorted(set(missing)))}",
                "containers": sorted(set(missing)),
            }],
            "explanations": explanations, "profile_snapshot": profile,
            "objectives": objectives, "rules_count": len(rules),
        }
    specs, slot_profiles = resolve_slots(slots, requested_codes)
    if len(specs) > max_count and not allow_auto_add:
        specs, slot_profiles = specs[:max_count], slot_profiles[:max_count]
    codes = [slot.code for slot in specs]
    if search_seeds is not None and len(search_seeds) != len(codes):
        return {
            "ok": False, "containers": [], "container_slots": [],
            "conflicts": [{
                "code": "SEARCH_SEEDS_SLOT_MISMATCH",
                "message": f"每个柜位需要一个搜索种子：{len(search_seeds)} seeds / {len(codes)} slots",
                "containers": codes,
            }],
            "explanations": explanations, "profile_snapshot": profile,
            "objectives": objectives, "rules_count": len(rules),
            "placed_count": 0, "package_count": len(constrained),
            "unplaced": [p.to_dict() for p in constrained],
        }

    color_hard = bool(defaults.get("enable_color_grouping")) and any(
        str(o).lower() in ("same_color_same_container", "same_color_hard")
        for o in objectives
    )

    # Colour-hard groups are allocated as indivisible buckets; other packages
    # are sorted large-first.  This is a deterministic global pre-allocation,
    # then every container is solved by the existing spatial engine.
    buckets: list[list[CargoPackage]] = []
    if assignment is None:
        if color_hard:
            grouped: dict[str, list[CargoPackage]] = {}
            for package in constrained:
                grouped.setdefault(package.color_group or "__none__", []).append(package)
            buckets = list(grouped.values())
        else:
            buckets = [[p] for p in constrained]
    buckets.sort(key=lambda group: -sum(_volume(p) for p in group))

    bins: list[list[CargoPackage]] = [[] for _ in codes]
    bin_colors: list[str | None] = [None for _ in codes]
    bin_colour_set: list[set[str]] = [set() for _ in codes]
    if assignment is not None:
        # The caller already decided the split -- it came from a plan the option
        # generator proved by solving.  Re-running the allocator here would
        # replace that split with a different one and the adopted plan would not
        # be the plan that was offered.
        if len(assignment) != len(codes):
            return {
                "ok": False, "containers": [], "container_slots": [],
                "placed_count": 0, "package_count": len(constrained),
                "unplaced": [p.to_dict() for p in constrained],
                "conflicts": [{
                    "code": "ASSIGNMENT_SLOT_MISMATCH",
                    "message": (f"分柜清单有 {len(assignment)} 组，"
                                f"但只解析出 {len(codes)} 个柜位"),
                    "containers": [],
                }],
                "explanations": explanations, "profile_snapshot": profile,
            }
        by_id = {p.cargo_id: p for p in constrained}
        for index, group in enumerate(assignment):
            for cargo_id in group:
                package = by_id.get(str(cargo_id))
                if package is None:
                    continue
                bins[index].append(package)
        for index, group in enumerate(bins):
            if group:
                bin_colors[index] = next((p.color_group for p in group if p.color_group), None)
                bin_colour_set[index] = {p.color_group for p in group if p.color_group}
    initial_map = defaults.get("color_initial_containers") or {}
    label_to_index = {f"C{i + 1}": i for i in range(len(codes))}
    # Prefer the customer's initial colour -> container mapping.  A group may
    # still fall back to another bin when the preferred one cannot hold it.
    buckets.sort(key=lambda group: (
        0 if initial_map.get(str(group[0].color_group or "")) else 1,
        -sum(_volume(p) for p in group),
    ))
    allocation_trace: list[dict] = []
    for bucket in buckets:
        color = str(bucket[0].color_group or "")
        preferred = label_to_index.get(str(initial_map.get(color) or ""))
        # Every feasible container is scored with the customer's own objectives
        # instead of taking the first one that fits.  Feasibility stays hard:
        # capacity and payload are never traded away, only the choice between
        # containers that are already legal.
        candidates = []
        for index in range(len(bins)):
            trial = bins[index] + bucket
            volume = sum(_volume(p) for p in trial)
            mass = sum(_mass(p) for p in trial)
            capacity = _capacity_of(slot_profiles[index])
            payload = _payload_of(slot_profiles[index])
            if payload > 0 and mass > payload + 1e-6:
                continue
            if capacity > 0 and volume > capacity:
                continue
            if color_hard and bins[index] and bin_colors[index] not in (None, color):
                # A colour the customer declared indivisible never shares a box.
                continue
            candidates.append((bin_rank(
                objectives,
                preferred=index == preferred,
                empty=not bins[index],
                holds_colour=bool(color) and color in bin_colour_set[index],
                fill_after=(volume / capacity) if capacity else 0.0,
                mass_after=mass,
                index=index,
            ), index))
        if candidates:
            _, chosen = min(candidates)
            bins[chosen].extend(bucket)
            bin_colors[chosen] = bin_colors[chosen] or color or None
            if color:
                bin_colour_set[chosen].add(color)
            if len(candidates) > 1:
                allocation_trace.append({
                    "color_group": color or None,
                    "package_count": len(bucket),
                    "chosen": f"C{chosen + 1}",
                    "candidates": [f"C{i + 1}" for _, i in sorted(candidates)],
                })
        elif allow_auto_add and len(bins) < max_count:
            bins.append(list(bucket)); bin_colors.append(color)
            bin_colour_set.append({color} if color else set())
            extra_spec, extra_profile = _clone_slot(specs, slot_profiles)
            specs.append(extra_spec)
            slot_profiles.append(extra_profile)
            codes.append(extra_profile.code)
            allocation_trace.append({
                "color_group": color or None, "package_count": len(bucket),
                "chosen": f"C{len(bins)}", "candidates": [], "reason": "AUTO_ADD",
            })
        else:
            # No container can take the bucket as a whole.  Overflow goes to the
            # container with the most residual volume so the least cargo is
            # pushed into an already-full box; the spatial solve then decides
            # what really fits and hands the rest on.
            residual = [(_capacity_of(slot_profiles[i]) - sum(_volume(p) for p in bins[i]), i)
                        for i in range(len(bins))]
            _, chosen = max(residual) if any(r[0] > 0 for r in residual) else (0, len(bins) - 1)
            bins[chosen].extend(bucket)
            bin_colors[chosen] = bin_colors[chosen] or color or None
            if color:
                bin_colour_set[chosen].add(color)
            allocation_trace.append({
                "color_group": color or None, "package_count": len(bucket),
                "chosen": f"C{chosen + 1}", "candidates": [],
                "reason": "OVERFLOW_TO_MOST_RESIDUAL",
            })

    customer_constraints = _customer_constraint_options(defaults)
    containers = []
    unplaced = []
    parsed_rows = coerce_rows(rows)
    is_subset = len(codes) > 1
    # Rebuild the condition set from the compiled echo.  The same echo is what
    # every entry point produces, so no caller has to remember a second field.
    # Validating ``applies_to`` against the real slot labels here turns a typo
    # like ["C9"] into a refusal instead of a condition that quietly applies
    # nowhere.
    while len(bins) > len(slot_profiles):
        extra_spec, extra_profile = _clone_slot(specs, slot_profiles)
        specs.append(extra_spec)
        slot_profiles.append(extra_profile)
        codes.append(extra_profile.code)
    # Slot labels are final only after the auto-add loop has grown ``codes``.
    raw_conditions = (strategy_options or {}).get("conditions")
    condition_set = None
    condition_scope: list[dict] = []
    if raw_conditions:
        slot_labels = [f"C{i + 1}" for i in range(len(codes))]
        condition_set = condition_library.normalise(raw_conditions,
                                                    slot_labels=slot_labels)
    for index, (code, assigned) in enumerate(zip(codes, bins)):
        if not assigned:
            continue
        container = slot_profiles[index]
        strategy = dict(strategy_options or defaults.get("strategy") or {
            "strategy_code": defaults.get("default_strategy", "TWO_LAYER_WEIGHT_AWARE")
        })
        strategy.setdefault(
            "strategy_code", defaults.get("default_strategy", "TWO_LAYER_WEIGHT_AWARE"))
        strategy.setdefault("backtrack_nodes", 50_000)
        for key, value in customer_constraints.items():
            strategy.setdefault(key, value)
        label = f"C{index + 1}"
        solved_strategy, echo = _slot_strategy(strategy, condition_set, label)
        plan = build_plan(parsed_rows, assigned, container,
                          strategy_options=solved_strategy,
                          weight_audit=weight_audit,
                          packages_are_subset=is_subset,
                          search_seed=(search_seeds[index]
                                       if search_seeds is not None else None),
                          search_restarts=search_restarts)
        plan["container_code"] = code
        plan["container_label"] = label
        plan["primary_color"] = bin_colors[index] if index < len(bin_colors) else None
        plan["assigned_case_count"] = len(assigned)
        plan["conditions_scope"] = {
            "label": label,
            "applied": [item["condition_id"] for item in echo],
            "run_total": len(condition_set.applied) if condition_set else len(echo),
        }
        containers.append(plan)
        unplaced.extend(plan.get("solve", {}).get("unplaced") or [])

    # If a container's spatial solve leaves packages behind and the customer
    # allowed another container, spill only those exact packages to the unused
    # container and solve again.  This never invents a container beyond the
    # configured list and never silently drops an unplaced case.
    used_labels = {c.get("container_label") for c in containers}
    for index, code in enumerate(codes):
        if not unplaced or f"C{index + 1}" in used_labels:
            continue
        unplaced_ids = {u.get("cargo_id") for u in unplaced if isinstance(u, dict)}
        spill = [p for p in constrained if p.cargo_id in unplaced_ids]
        if not spill:
            break
        container = slot_profiles[index]
        strategy = dict(strategy_options or defaults.get("strategy") or {
            "strategy_code": defaults.get("default_strategy", "TWO_LAYER_WEIGHT_AWARE")
        })
        strategy.setdefault(
            "strategy_code", defaults.get("default_strategy", "TWO_LAYER_WEIGHT_AWARE"))
        strategy.setdefault("backtrack_nodes", 50_000)
        for key, value in customer_constraints.items():
            strategy.setdefault(key, value)
        label = f"C{index + 1}"
        solved_strategy, echo = _slot_strategy(strategy, condition_set, label)
        plan = build_plan(parsed_rows, spill, container,
                          strategy_options=solved_strategy,
                          weight_audit=weight_audit,
                          packages_are_subset=True,
                          search_seed=(search_seeds[index]
                                       if search_seeds is not None else None),
                          search_restarts=search_restarts)
        plan["container_code"] = code
        plan["container_label"] = label
        plan["primary_color"] = bin_colors[index] if index < len(bin_colors) else None
        plan["assigned_case_count"] = len(spill)
        plan["spill_from"] = "unplaced"
        plan["conditions_scope"] = {
            "label": label,
            "applied": [item["condition_id"] for item in echo],
            "run_total": len(condition_set.applied) if condition_set else len(echo),
        }
        plan["primary_color"] = next((p.color_group for p in spill if p.color_group), None)
        containers.append(plan)
        placed_ids = {x.get("cargo_id") for x in (plan.get("solve", {}).get("placements") or [])}
        handed = [u for u in unplaced if u.get("cargo_id") in placed_ids]
        for source in containers[:-1]:
            source_ids = {u.get("cargo_id") for u in (source.get("solve", {}).get("unplaced") or [])}
            moved = [u for u in handed if u.get("cargo_id") in source_ids]
            if moved:
                source["handoff_to"] = f"C{index + 1}"
                source["handed_off_cases"] = [u.get("cargo_id") for u in moved]
                source["local_status"] = source.get("status")
                source["status"] = "CONDITIONAL"
                source.setdefault("summary", {})["handed_off_count"] = len(moved)
                source.setdefault("summary", {})["local_unplaced_count"] = len(moved)
                source["summary"]["unplaced_count"] = 0
        unplaced = [u for u in unplaced if u.get("cargo_id") not in placed_ids]
        used_labels.add(f"C{index + 1}")
    total_packages = len(constrained)
    loaded = sum(c.get("summary", {}).get("placed_count", 0) for c in containers)
    # One receipt row per container the caller asked for.  A container the
    # allocator never filled has no plan, but it is still part of the requested
    # plan: reporting only the used containers would make "3 × 20GP" look like
    # "2 × 20GP" and hide the fact that a slot stayed empty.
    by_label = {c.get("container_label"): c for c in containers}
    slot_rows = []
    for index, code in enumerate(codes):
        label = f"C{index + 1}"
        plan = by_label.get(label)
        summary = (plan or {}).get("summary") or {}
        # The receipt row carries the slot's own geometry, so the page and the
        # exports never have to look the dimensions up again — and never get a
        # different answer than the one that was solved.
        row = slot_summary(specs[index], slot_profiles[index])
        # Utilisation is derived here from this slot's own capacity, so a box
        # that overrides its preset reports against the box it actually is.  A
        # null would make the receipt advertise a column it never fills.
        capacity = row.get("capacity_m3") or 0.0
        used_volume = summary.get("used_volume_m3")
        row.update({
            "used": plan is not None,
            "status": (plan or {}).get("status"),
            "placed_count": int(summary.get("placed_count") or 0),
            "volume_utilization": (
                round(float(used_volume) / capacity, 4)
                if capacity and used_volume is not None else None),
            "occupied_length_mm": summary.get("occupied_length_mm"),
            "remaining_length_mm": summary.get("remaining_length_mm"),
            "max_loaded_height_mm": summary.get("max_loaded_height_mm"),
            "total_mass_kg": summary.get("total_mass_kg"),
        })
        slot_rows.append(row)
    # One receipt row per slot, including empty ones: a condition scoped to a
    # slot that ended up empty is still a condition that never ran, and hiding
    # that position would make the scope look complete when it is not.
    if condition_set:
        condition_scope = [
            {
                "label": f"C{i + 1}",
                "applied": [c.condition_id
                            for c in condition_set.for_slot(f"C{i + 1}").applied],
                "run_total": len(condition_set.applied),
            }
            for i in range(len(codes))
        ]
    overall_status = _overall_status(containers)
    result = {
        "ok": loaded == total_packages and not unplaced,
        # One badge for the shipment.  Without it the saved plan carried no
        # status at all, so an export gate that reads the record's status had
        # nothing to read and let a plan with a PARTIAL container through.
        "status": overall_status,
        "containers": containers,
        "container_slots": slot_rows,
        "slot_specs": [spec.to_dict() for spec in specs],
        "container_count": len(containers),
        "requested_container_count": max_count,
        "placed_count": loaded,
        "package_count": total_packages,
        "unplaced": unplaced,
        "conflicts": conflicts,
        "explanations": explanations,
        "profile_snapshot": profile,
        "objectives": objectives,
        "rules_count": len(rules),
        "allocation_trace": allocation_trace,
        # Shipment-level weight evidence travels with the plan, so the page never
        # has to infer what a container's mass figure is based on.
        "weight_evidence": _weight_evidence(weight_audit),
        # A plan-level statement of what the quality check did and did not see.
        # Without it, a reader could take a per-container report's empty
        # reconciliation section as "the workbook totals were verified", when in
        # fact they live at shipment scope and are deliberately not compared with
        # one container.
        "quality_scope": _quality_scope_note(is_subset, parsed_rows),
        # Which condition ran in which box.  Without this, a plan-level "已启用
        # 2 项" reads as though every container used both, when a condition may
        # have been scoped to C2 alone.
        "condition_scope": condition_scope or None,
    }
    # The score is part of the answer, not a report bolted on afterwards: the
    # same objectives that ranked the containers are what the caller sees, so a
    # plan can be compared against another plan on the customer's own terms.
    scoring = score_multi_container(result, profile)
    result["scoring"] = scoring
    result["score"] = scoring["score"]
    result["score_parts"] = scoring["score_parts"]
    return result
