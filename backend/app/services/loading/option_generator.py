"""Several plans for one manifest, each one proven to carry all of it.

The failure this module exists to end: an allocator decides how to split the
cargo, the spatial solver then cannot fit what it was handed, and the operator
is shown a plan with a "5 件未装载" badge.  Re-running with a different split
sometimes works, but nobody knows which one, so "装不下" gets reported when the
truth is "这个分法装不下".

So the order is reversed here.  The solver is the oracle: it is handed the whole
remaining manifest for one container and asked what it can take; what it places
is what is genuinely on the floor, and the rest goes to the next container.  A
candidate is only offered when every package has a home -- not when the volumes
add up.

Volume and payload are still checked first, because a composition that cannot
hold the cubic metres is arithmetically impossible and burning 20 s of solver
time to discover that is not diligence.  Those refusals are reported with their
numbers, so "这个柜型装不下" is a claim with a reason attached.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from itertools import combinations_with_replacement

from . import condition_library
from .container_specs import ContainerProfile, get_profile
from .manifest import CargoPackage
from .plan_service import build_plan
from . import weight_semantics as wsem

#: Container types the option set may draw from, cheapest-ish first.  Ordering
#: matters only as a tiebreak; every combination is evaluated on its numbers.
CONTAINER_TYPES = ("20GP", "40GP", "40HC")

#: A container solved as "not the last one" legitimately leaves cargo behind:
#: it is full and the remainder is handed on.  Those statuses therefore say
#: nothing about whether the shipment fits, and must not be counted as failures.
HANDOFF_STATUSES = {"PARTIAL", "INFEASIBLE"}


def _volume(p: CargoPackage) -> float:
    return ((p.length_mm or 0) * (p.width_mm or 0) * (p.height_mm or 0)) / 1e9


def _floor(p: CargoPackage) -> float:
    """Footprint in square metres.  Rotation never changes the area."""
    return ((p.length_mm or 0) * (p.width_mm or 0)) / 1e6


def _mass(p: CargoPackage) -> float:
    return wsem.mass_of(p) or 0.0


def _capacity(profile: ContainerProfile) -> float:
    return ((profile.internal_length_mm or 0) * (profile.internal_width_mm or 0)
            * (profile.internal_height_mm or 0)) / 1e9


def _floor_capacity(profile: ContainerProfile) -> float:
    return ((profile.internal_length_mm or 0) * (profile.internal_width_mm or 0)) / 1e6


@dataclass
class Requirements:
    """What the manifest needs, in the three currencies a container trades in."""

    package_count: int
    volume_m3: float
    floor_m2: float
    mass_kg: float
    max_height_mm: float
    #: True when at least one package may legally sit on another.  If nothing
    #: can stack, floor area becomes a hard bound rather than a hint.
    stackable: bool

    def to_dict(self) -> dict:
        return {
            "package_count": self.package_count,
            "volume_m3": round(self.volume_m3, 3),
            "floor_area_m2": round(self.floor_m2, 2),
            "mass_kg": round(self.mass_kg, 1),
            "max_height_mm": self.max_height_mm,
            "stackable": self.stackable,
        }


def measure(packages: list[CargoPackage]) -> Requirements:
    return Requirements(
        package_count=len(packages),
        volume_m3=sum(_volume(p) for p in packages),
        floor_m2=sum(_floor(p) for p in packages),
        mass_kg=sum(_mass(p) for p in packages),
        max_height_mm=max((p.height_mm or 0) for p in packages) if packages else 0.0,
        stackable=any(bool(p.stackable) for p in packages),
    )


def candidate_compositions(need: Requirements, max_containers: int = 4,
                           limit: int = 4,
                           types: tuple[str, ...] | None = None) -> tuple[list[list[str]], list[dict]]:
    """Container combinations that are not arithmetically impossible.

    Refusals carry the number that refused them.  A composition is kept only
    when it *could* hold the cargo; whether it does is the solver's answer, not
    this function's.
    """
    accepted: list[tuple[tuple, list[str], dict]] = []
    refused: list[dict] = []
    pool = tuple(types or CONTAINER_TYPES)
    for count in range(1, max_containers + 1):
        for combo in combinations_with_replacement(pool, count):
            codes = list(combo)
            profiles = [get_profile(code) for code in codes]
            capacity = sum(_capacity(p) for p in profiles)
            floor = sum(_floor_capacity(p) for p in profiles)
            payload = sum(float(p.max_payload_kg or 0) for p in profiles)
            reason = None
            if capacity and need.volume_m3 > capacity + 1e-9:
                reason = ("VOLUME_EXCEEDS_CAPACITY",
                          f"货物体积 {need.volume_m3:.2f} m³ 超过 "
                          f"{'+'.join(codes)} 的内容积 {capacity:.2f} m³")
            elif payload and need.mass_kg > payload + 1e-6:
                reason = ("PAYLOAD_EXCEEDS",
                          f"货物重量 {need.mass_kg:.0f} kg 超过 "
                          f"{'+'.join(codes)} 的载重合计 {payload:.0f} kg")
            elif not need.stackable and floor and need.floor_m2 > floor + 1e-6:
                # Nothing may be stacked, so every package needs floor.  This is
                # a real bound here, not an approximation: with no stackable
                # package the floor area of the cargo is the floor area it needs.
                reason = ("FLOOR_EXCEEDS_WHEN_NOT_STACKABLE",
                          f"货物底面合计 {need.floor_m2:.2f} m² 超过 "
                          f"{'+'.join(codes)} 的箱底 {floor:.2f} m²，"
                          "且本票货物没有允许堆码的件，无法通过叠放腾出底面")
            if reason:
                refused.append({
                    "container_codes": codes,
                    "reason_code": reason[0],
                    "reason": reason[1],
                    "capacity_m3": round(capacity, 2),
                    "floor_area_m2": round(floor, 2),
                })
                continue
            accepted.append(((count, capacity), codes, {
                "capacity_m3": round(capacity, 2),
                "floor_area_m2": round(floor, 2),
                "payload_kg": round(payload, 0),
            }))
    # Fewer containers first, then the tightest fit -- the smallest box that can
    # still hold the cargo is the one that costs least to ship.
    accepted.sort(key=lambda item: item[0])
    picked: list[list[str]] = []
    meta: list[dict] = []
    for _key, codes, numbers in accepted:
        if len(picked) >= limit:
            break
        if codes in picked:
            continue
        picked.append(codes)
        meta.append({"container_codes": codes, **numbers})
    return picked, refused


# ---------------------------------------------------------------- partitions
def _footprint_classes(packages: list[CargoPackage]) -> list[list[CargoPackage]]:
    """Group by footprint, rotation-insensitive.

    Same-size columns is not a preference here, it is how a container actually
    fills: identical footprints tile the width without leftover slivers, which
    is why the hand-made 2x40GP split in this project's history worked and the
    volume-greedy one did not.
    """
    grouped: dict[tuple[float, float], list[CargoPackage]] = {}
    for package in packages:
        length = float(package.length_mm or 0)
        width = float(package.width_mm or 0)
        key = (round(min(length, width), 1), round(max(length, width), 1))
        grouped.setdefault(key, []).append(package)
    return sorted(grouped.values(), key=lambda group: -sum(_floor(p) for p in group))


def partition_footprint(packages: list[CargoPackage], codes: list[str],
                        fill_target: float = 0.97) -> list[list[str]]:
    """Assign whole footprint classes, balancing floor area across the slots."""
    profiles = [get_profile(code) for code in codes]
    floor_cap = [_floor_capacity(p) * fill_target for p in profiles]
    cap = [_capacity(p) for p in profiles]
    payload = [float(p.max_payload_kg or 0) for p in profiles]
    used_floor = [0.0] * len(codes)
    used_volume = [0.0] * len(codes)
    used_mass = [0.0] * len(codes)
    assignment: list[list[str]] = [[] for _ in codes]
    for group in _footprint_classes(packages):
        group_floor = sum(_floor(p) for p in group)
        group_volume = sum(_volume(p) for p in group)
        group_mass = sum(_mass(p) for p in group)
        best = None
        for index in range(len(codes)):
            if used_floor[index] + group_floor > floor_cap[index] + 1e-9:
                continue
            if cap[index] and used_volume[index] + group_volume > cap[index]:
                continue
            if payload[index] and used_mass[index] + group_mass > payload[index]:
                continue
            # Least-filled slot that still takes the whole class.
            key = (used_floor[index] / floor_cap[index] if floor_cap[index] else 0.0,
                   index)
            if best is None or key < best:
                best = key
        if best is None:
            # No slot takes it whole; give it to the emptiest one and let the
            # solver keep what fits and hand the rest on.
            index = min(range(len(codes)),
                        key=lambda i: (used_floor[i] / floor_cap[i] if floor_cap[i] else 0.0, i))
        else:
            index = best[1]
        assignment[index].extend(p.cargo_id for p in group)
        used_floor[index] += group_floor
        used_volume[index] += group_volume
        used_mass[index] += group_mass
    return assignment


def partition_sequential(packages: list[CargoPackage], codes: list[str]) -> list[list[str]]:
    """Hand everything to the first slot; the solver fills it and passes the rest.

    This partition deliberately assigns nothing itself.  The split is decided by
    what the solver can actually place, which is the only statement about the
    first container that does not need a second opinion.
    """
    assignment: list[list[str]] = [[] for _ in codes]
    if assignment:
        assignment[0] = [p.cargo_id for p in packages]
    return assignment


PARTITIONS = {
    "FOOTPRINT_GROUP": partition_footprint,
    "SEQUENTIAL": partition_sequential,
}

#: Run the balanced split first.  It is the one that produces a real choice
#: between containers; the greedy "fill one, pass the rest" split is kept as a
#: second opinion for a composition that already works, and is skipped for one
#: that did not, because a worse split of a composition that cannot hold the
#: cargo cannot hold it either.
PARTITION_ORDER = ("FOOTPRINT_GROUP", "SEQUENTIAL")


# ---------------------------------------------------------------- solving
def _solve_assignment(packages: list[CargoPackage], codes: list[str],
                      assignment: list[list[str]], strategy: dict | None,
                      allow_stacking: bool, deadline: float,
                      rows: list | None = None,
                      condition_set=None) -> dict:
    """Solve each slot in order, handing leftovers to the next one.

    ``left`` after the final slot is the honest answer for this candidate: those
    packages have no home in this composition.
    """
    by_id = {p.cargo_id: p for p in packages}
    pending: list[str] = []
    pending_reasons: dict[str, str] = {}
    containers: list[dict] = []
    for index, code in enumerate(codes):
        subset_ids = list(dict.fromkeys(list(assignment[index]) + pending))
        if not subset_ids:
            containers.append({"code": code, "label": f"C{index + 1}", "plan": None,
                               "assigned": [], "left": [], "handed_in": sorted(pending)})
            pending = []
            pending_reasons = {}
            continue
        if time.time() > deadline:
            raise TimeoutError("OPTION_SEARCH_TIMEOUT")
        subset = [by_id[cid] for cid in subset_ids if cid in by_id]
        base_strategy = dict(strategy or {})
        label = f"C{index + 1}"
        if condition_set is not None:
            base_strategy, echo = condition_library.compile_for_slot(
                base_strategy, condition_set, label)
        else:
            echo = list(base_strategy.get("conditions") or [])
        plan = build_plan(rows or [], subset, get_profile(code),
                          allow_stacking=allow_stacking,
                          strategy_options=base_strategy,
                          packages_are_subset=True)
        plan["conditions_scope"] = {
            "label": label,
            "applied": [item["condition_id"] for item in echo],
        }
        placed = {str(pl["cargo_id"]) for pl in (plan["solve"].get("placements") or [])}
        leftovers = [u for u in (plan["solve"].get("unplaced") or [])]
        left_ids = [str(u.get("cargo_id")) for u in leftovers]
        pending_reasons = {str(u.get("cargo_id")): u.get("reason") or "" for u in leftovers}
        containers.append({
            "code": code,
            "label": f"C{index + 1}",
            "plan": plan,
            "assigned": subset_ids,
            "placed": sorted(placed),
            "left": left_ids,
            "handed_in": sorted(set(pending) & set(subset_ids)),
            "left_reasons": pending_reasons,
        })
        pending = left_ids
    return {"containers": containers, "left": pending, "left_reasons": pending_reasons}


#: Findings that describe the handoff rather than a defect.  A container that is
#: not the last one is *expected* to leave cargo behind -- that is the mechanism
#: by which the next container gets its manifest, and the validator, seeing one
#: container's solve in isolation, correctly reports the leftovers it was given.
#: Counting them as errors would mark every sequential plan invalid.
HANDOFF_CODES = {"UNPLACED", "MISSING_PLACEMENT"}


def _container_summary(entry: dict, final: bool) -> dict:
    plan = entry.get("plan") or {}
    summary = plan.get("summary") or {}
    placements = plan.get("solve", {}).get("placements") or []
    floor_used = sum((pl.get("length_mm") or 0) * (pl.get("width_mm") or 0) / 1e6
                     for pl in placements if float(pl.get("z") or 0) <= 0.001)
    profile_floor = _floor_capacity(get_profile(entry["code"]))
    capacity = _capacity(get_profile(entry["code"]))
    used_volume = summary.get("used_volume_m3")
    findings = (plan.get("validation") or {}).get("findings") or []
    errors = {f.get("code") for f in findings if f.get("severity") == "error"}
    handed_off = set() if final else errors & HANDOFF_CODES
    return {
        "label": entry["label"],
        "container_code": entry["code"],
        "status": plan.get("status"),
        "placed_count": int(summary.get("placed_count") or 0),
        "assigned_count": len(entry["assigned"]),
        "handed_in_count": len(entry.get("handed_in") or []),
        "left_count": len(entry.get("left") or []),
        "occupied_length_mm": summary.get("occupied_length_mm"),
        "remaining_length_mm": summary.get("remaining_length_mm"),
        "max_loaded_height_mm": summary.get("max_loaded_height_mm"),
        "total_mass_kg": summary.get("total_mass_kg"),
        "floor_used_m2": round(floor_used, 2),
        "floor_capacity_m2": round(profile_floor, 2),
        "floor_utilisation": round(floor_used / profile_floor, 4) if profile_floor else None,
        "volume_utilization": (round(float(used_volume) / capacity, 4)
                               if capacity and used_volume is not None else None),
        "stacked_count": int(summary.get("stacked_count") or 0),
        "error_codes": sorted(errors - handed_off),
        "handoff_findings": sorted(handed_off),
        "warning_codes": sorted({f.get("code") for f in findings
                                 if f.get("severity") == "warning"}),
        "conditions_applied": [
            item["condition_id"] for item in (plan.get("conditions") or [])
        ],
    }


def _option_status(containers: list[dict], all_placed: bool) -> str:
    if not all_placed:
        return "INFEASIBLE"
    if any(c["error_codes"] for c in containers):
        return "INVALID"
    # Every container that is not the last one may legitimately be PARTIAL
    # because it handed cargo on; only the last one has to end clean.
    last = containers[-1] if containers else None
    if last and last.get("status") in ("INFEASIBLE", "NOT_ENOUGH_DATA"):
        return "INVALID"
    if any(c.get("status") == "CONDITIONAL" for c in containers):
        return "CONDITIONAL"
    return "FEASIBLE"


def _signature(codes: list[str], assignment_groups: list[list[str]]) -> tuple:
    return (tuple(codes),
            tuple(tuple(sorted(group)) for group in assignment_groups))


def _effective_strategy(strategy: dict | None, allow_stacking: bool) -> dict:
    """The strategy the search will actually run.

    The N-layer solver stacks whatever the stacking rules allow; it does not read
    ``allow_stacking``.  Honouring the flag therefore means pinning it to one
    layer, not passing a parameter that is ignored -- otherwise the page could
    say 不允许堆码 and still receive stacked plans.
    """
    effective = dict(strategy or {})
    effective.setdefault("strategy_code", "N_LAYER_CONSTRAINT_AWARE")
    if not allow_stacking:
        effective["target_layers"] = 1
    return effective


def generate_options(packages: list[CargoPackage],
                     strategy: dict | None = None,
                     allow_stacking: bool = True,
                     max_containers: int = 4,
                     max_options: int = 4,
                     composition_limit: int = 6,
                     time_budget_s: float = 60.0,
                     container_types: list[str] | None = None,
                     rows: list | None = None) -> dict:
    """Enumerate compositions and splits, keep only plans where everything fits.

    Deterministic: no sampling, no random restarts.  Two runs on the same
    manifest and the same settings must produce the same options, otherwise a
    "为什么上次能装下" question has no answer.
    """
    started = time.time()
    deadline = started + max(1.0, time_budget_s)
    need = measure(packages)
    effective_strategy = _effective_strategy(strategy, allow_stacking)
    # A search tries compositions with different box counts.  Validating scopes
    # against the *maximum* requested positions keeps "C3" meaningful for a
    # 2-box candidate (where it simply applies to nothing) instead of raising
    # on the first short composition.  The option's per-container echo reports
    # where each condition actually ran.
    raw_conditions = effective_strategy.get("conditions")
    search_condition_set = None
    if raw_conditions:
        search_labels = [f"C{i + 1}" for i in range(max_containers)]
        search_condition_set = condition_library.normalise(
            raw_conditions, slot_labels=search_labels)
    compositions, refused = candidate_compositions(
        need, max_containers=max_containers, limit=composition_limit,
        types=tuple(container_types) if container_types else None)

    if not compositions:
        return {
            "ok": False,
            "requirements": need.to_dict(),
            "options": [],
            "rejected": [],
            "compositions_refused": refused,
            "note": ("在允许的柜数内，没有任何柜型组合在算术上能容纳本票货物；"
                     "需要增加柜数或拆分票货。"),
            "elapsed_s": round(time.time() - started, 1),
            "settings": {"allow_stacking": allow_stacking,
                         "max_containers": max_containers,
                         "stacking": "NONE" if not allow_stacking else "TRIAL_OR_VERIFIED",
                         "effective_strategy": effective_strategy,
                         "strategy": strategy or {}},
        }

    options: list[dict] = []
    rejected: list[dict] = []
    seen: set[tuple] = set()
    timed_out = False

    for codes in compositions:
        if len(options) >= max_options and len({tuple(o["container_codes"]) for o in options}) >= 3:
            break
        composition_succeeded = False
        for partition_name in PARTITION_ORDER:
            if partition_name == "SEQUENTIAL" and not composition_succeeded:
                # A worse split of a composition the solver already could not
                # fill is not going to fit the cargo either; spending 10 s to
                # confirm that is 10 s not spent on a composition that might.
                continue
            partition = PARTITIONS[partition_name]
            if time.time() > deadline:
                timed_out = True
                break
            assignment = partition(packages, codes)
            signature = _signature(codes, assignment)
            if signature in seen:
                continue
            seen.add(signature)
            try:
                solved = _solve_assignment(packages, codes, assignment, effective_strategy,
                                           allow_stacking, deadline, rows=rows,
                                           condition_set=search_condition_set)
            except TimeoutError:
                timed_out = True
                break
            last_index = len(solved["containers"]) - 1
            containers = [_container_summary(entry, final=(index == last_index))
                          for index, entry in enumerate(solved["containers"])]
            placed_count = sum(c["placed_count"] for c in containers)
            all_placed = not solved["left"] and placed_count == need.package_count
            status = _option_status(containers, all_placed)
            if all_placed and any(c["placed_count"] == 0 for c in containers):
                # Everything fits, but not in the containers being quoted: an
                # empty slot means the plan is really "1 × 20GP" wearing a
                # two-container price tag.  Offering it invites a booking error,
                # and the smaller composition is already in the list.
                empty = [c["label"] for c in containers if c["placed_count"] == 0]
                rejected.append({
                    "container_codes": codes,
                    "partition": partition_name,
                    "reason_code": "EMPTY_CONTAINER",
                    "reason": (f"该分法把全部货物放进 {len(codes) - len(empty)} 个柜，"
                               f"{'、'.join(empty)} 空置；这不是 {len(codes)} 柜方案"),
                    "placed_count": placed_count,
                    "package_count": need.package_count,
                    "unplaced": [],
                    "containers": containers,
                })
                continue
            if all_placed and status == "INVALID":
                # Every package has a home, but the validator still raised an
                # error that the handoff does not explain (overlap, support,
                # payload).  A plan that only fits on paper is the one thing this
                # generator must never present as an option.
                rejected.append({
                    "container_codes": codes,
                    "partition": partition_name,
                    "reason_code": "VALIDATION_ERROR",
                    "reason": ("求解器摆完了全部货物，但独立校验报了错误："
                               + "、".join(sorted({code for c in containers
                                                   for code in c["error_codes"]}))),
                    "placed_count": placed_count,
                    "package_count": need.package_count,
                    "unplaced": [],
                    "containers": containers,
                })
                continue
            if not all_placed:
                rejected.append({
                    "container_codes": codes,
                    "partition": partition_name,
                    "reason_code": "CARGO_LEFT_UNPLACED",
                    "reason": (f"该分法下仍有 {len(solved['left'])} 件无法装入任何一柜："
                               + "、".join(solved["left"][:6])
                               + ("…" if len(solved["left"]) > 6 else "")),
                    "placed_count": placed_count,
                    "package_count": need.package_count,
                    "unplaced": solved["left"],
                    "containers": containers,
                })
                continue
            capacity = sum(_capacity(get_profile(code)) for code in codes)
            used = sum(float((e["plan"] or {}).get("summary", {}).get("used_volume_m3") or 0)
                       for e in solved["containers"] if e["plan"])
            utilisations = [c["volume_utilization"] for c in containers
                            if c["volume_utilization"] is not None]
            options.append({
                "option_id": f"OPT-{len(options) + 1}",
                "label": f"{len(codes)} × {'+'.join(codes)} · {_partition_label(partition_name)}",
                "container_codes": codes,
                "partition": partition_name,
                "status": status,
                "all_placed": True,
                "summary": {
                    "container_count": len(codes),
                    "package_count": need.package_count,
                    "placed_count": placed_count,
                    "volume_utilization": round(used / capacity, 4) if capacity else None,
                    "min_container_utilization": round(min(utilisations), 4) if utilisations else None,
                    "max_container_utilization": round(max(utilisations), 4) if utilisations else None,
                    "capacity_m3": round(capacity, 2),
                    "used_volume_m3": round(used, 2),
                    "total_mass_kg": round(sum(float(c["total_mass_kg"] or 0) for c in containers), 1),
                },
                "containers": containers,
                "assignment": [[*group] for group in assignment],
                "caveats": sorted({code for c in containers for code in c["warning_codes"]}),
                "blocking": sorted({code for c in containers for code in c["error_codes"]}),
            })
            composition_succeeded = True

    # Fewer containers, then the plan whose emptiest container is fullest -- a
    # split of 20/6 is legal but puts a half-empty box on the water.
    options.sort(key=lambda o: (
        0 if o["status"] == "FEASIBLE" else 1,
        o["summary"]["container_count"],
        -(o["summary"]["min_container_utilization"] or 0),
        -(o["summary"]["volume_utilization"] or 0),
    ))
    # One option per distinct container composition first, so the operator is
    # choosing between box plans and not between two layouts of one plan.
    picked: list[dict] = []
    seen_codes: set[tuple] = set()
    for option in options:
        key = tuple(option["container_codes"])
        if key in seen_codes:
            continue
        seen_codes.add(key)
        picked.append(option)
    # Then fill the remaining room with the second-best split of a composition
    # already shown -- two splits of the same boxes are a real choice when one
    # loads them tighter.
    for option in options:
        if len(picked) >= max_options:
            break
        if option not in picked:
            picked.append(option)
    picked = picked[:max_options]
    for index, option in enumerate(picked, start=1):
        option["option_id"] = f"OPT-{index}"
        option["recommended"] = index == 1

    return {
        "ok": bool(picked),
        "requirements": need.to_dict(),
        "options": picked,
        "rejected": rejected,
        "compositions_refused": refused,
        "note": _note(bool(picked), timed_out, allow_stacking),
        "elapsed_s": round(time.time() - started, 1),
        "settings": {
            "allow_stacking": allow_stacking,
            "max_containers": max_containers,
            "max_options": max_options,
            "stacking": "NONE" if not allow_stacking else "TRIAL_OR_VERIFIED",
            "strategy": strategy or {},
            "effective_strategy": effective_strategy,
        },
    }


def _partition_label(name: str) -> str:
    return {"SEQUENTIAL": "装满即转下一柜", "FOOTPRINT_GROUP": "同底面集中"}.get(name, name)


def _note(found: bool, timed_out: bool, allow_stacking: bool) -> str:
    if found:
        text = "以下方案均已由求解器逐柜摆完，且每一件货物都有归属；状态为条件性的，表示缺少承压/顶载资料，不代表装不下。"
        if timed_out:
            text += " 本次搜索达到时间上限，可能还有未尝试的柜型组合，可放宽时限重试。"
        return text
    if timed_out:
        return "搜索在时间上限内没有找到能装下全部货物的方案，这不等于装不下；请放宽时限或允许堆码后重试。"
    text = "在允许的柜数内没有找到能装下全部货物的方案。"
    if not allow_stacking:
        text += " 本次未允许堆码，若货物可以叠放，请勾选后重试。"
    return text
