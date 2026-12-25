"""Preference-aware loading stage (Phase D).

``loading_preferences.py`` can describe an operator preference and detect
conflicts, but until this module existed the preference never reached a solver:
the plan came out identical whether the rules were on or off.  This stage closes
that gap **without becoming a second packing engine**:

* it turns the matched packages into a *bias* the existing N-layer solver
  already knows how to consume (which stacks to place first / last, and how to
  rank two candidate floor layouts that both fit);
* it then re-measures the finished placements and reports, per package, whether
  the preference was actually met, by how many millimetres, and what blocked it.

Three things it deliberately does **not** do:

1. It never accepts a layout that places fewer packages.  The preference term is
   inserted *after* the package count in the layout ranking, so a prettier
   arrangement can never outrank one that fits one more carton.
2. It never relaxes a hard rule.  Every candidate it ranks has already passed
   the same geometry, support, stacking, payload and validator checks as before;
   a preference is a tiebreak between legal layouts, never a licence.
3. It never claims a dynamic loading simulation.  The recommended sequence is
   derived from ``plan["loading_order"]`` with the preference batches marked; a
   real on-site loading order is not simulated here and is reported as such.

Coordinate direction comes from :mod:`coordinates` (x = 0 at the front, doors at
``internal_length_mm``), never from a literal.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from . import coordinates
from . import loading_preferences as lprefs
from .manifest import expand_packages

#: Why a preference could not be met.  Reported instead of a silent miss.
UNSATISFIED_NOT_AT_DOOR = "PREFERENCE_NOT_MET_DOOR_SIDE"
UNSATISFIED_NOT_INSIDE = "PREFERENCE_NOT_MET_INNER_SIDE"
UNSATISFIED_NOT_PLACED = "PREFERENCE_PACKAGE_UNPLACED"
UNSATISFIED_CONFLICT = "PREFERENCE_CONFLICT_REQUIRES_MANUAL"
UNSATISFIED_OBSTRUCTED = "INSPECTION_ACCESS_PREFERENCE_UNSATISFIED"
UNSATISFIED_TOP_LOAD = "INSPECTION_TOP_LOAD_PREFERENCE_UNSATISFIED"
NOT_EXECUTED_BY_STRATEGY = "PREFERENCE_NOT_EXECUTED_BY_STRATEGY"
NO_SOLVER_BIAS = "PREFERENCE_NO_MATCHED_PACKAGE"


@dataclass
class PreferenceBias:
    """What the solver is asked to prefer, and why."""

    enabled: bool
    config: dict
    result: lprefs.PreferenceResult
    door_ids: list[str] = field(default_factory=list)
    inner_ids: list[str] = field(default_factory=list)
    inspection_ids: list[str] = field(default_factory=list)
    oversized_ids: list[str] = field(default_factory=list)
    bulky_ids: list[str] = field(default_factory=list)
    conflicted_ids: list[str] = field(default_factory=list)
    #: Exact identity -> solver cargo id, so a report line and a placement line
    #: are talking about the same object.
    cargo_index: dict[str, str] = field(default_factory=dict)
    #: The inverse, for reporting the source identity back to the operator.
    physical_by_cargo: dict[str, str] = field(default_factory=dict)
    findings: list[dict] = field(default_factory=list)

    def solver_bias(self) -> dict | None:
        """The plain, JSON-safe dict ``n_layer`` consumes; ``None`` if idle."""
        if not self.enabled:
            return None
        door = sorted({*self.door_ids, *self.inspection_ids})
        if not door and not self.inner_ids:
            return None
        return {"door_ids": door, "inner_ids": sorted(set(self.inner_ids))}

    def active(self) -> bool:
        return self.solver_bias() is not None


def _cargo_index(expanded: list[Any]) -> dict[str, str]:
    index: dict[str, str] = {}
    for package in expanded:
        for key in (getattr(package, "physical_package_id", None),
                    getattr(package, "cargo_id", None)):
            if key:
                index.setdefault(str(key), str(package.cargo_id))
    return index


def prepare(config: dict | None, packages: list[Any],
            container: Any | None = None,
            *, already_expanded: bool = False) -> PreferenceBias:
    """Resolve matches once and freeze them into a solver bias.

    ``packages`` may be line records or already-expanded physical packages;
    ``already_expanded`` says which, so the identity mapping is built against
    the same objects the solver will place.
    """
    expanded = list(packages) if already_expanded else expand_packages(packages)
    cfg = config or lprefs.default_config()
    result = lprefs.evaluate_packages(cfg, expanded, container=container)
    index = _cargo_index(expanded)
    reverse: dict[str, str] = {}
    for package in expanded:
        cargo_id = str(getattr(package, "cargo_id", "") or "")
        physical = getattr(package, "physical_package_id", None)
        if cargo_id and physical:
            reverse.setdefault(cargo_id, str(physical))
    bias = PreferenceBias(enabled=bool(result.enabled), config=cfg, result=result,
                          cargo_index=index, physical_by_cargo=reverse)
    if not result.enabled:
        return bias

    # A package that two rules want in opposite places is *not* silently given
    # to one of them: it is removed from the bias entirely and stays put, which
    # is what "FLAG_AND_REQUIRE_MANUAL" means in practice.  Identity is
    # normalised to the solver's cargo id here so a physical-package label and a
    # placement can never be compared as if they were the same key.
    for finding in result.findings:
        if finding.code == "PREFERENCE_CONFLICT":
            for package_id in finding.package_ids:
                cargo_id = index.get(str(package_id), str(package_id))
                if cargo_id not in bias.conflicted_ids:
                    bias.conflicted_ids.append(cargo_id)

    def _collect(rule: str) -> list[str]:
        ids: list[str] = []
        for match in result.matches:
            if match.rule != rule:
                continue
            cargo_id = index.get(str(match.package_id))
            if not cargo_id or cargo_id in bias.conflicted_ids:
                continue
            if cargo_id not in ids:
                ids.append(cargo_id)
        return ids

    bias.oversized_ids = _collect(lprefs.RULE_OVERSIZED)
    bias.bulky_ids = _collect(lprefs.RULE_BULKY)
    bias.inspection_ids = _collect(lprefs.RULE_INSPECTION)
    bias.door_ids = sorted({*bias.oversized_ids, *bias.inspection_ids})
    bias.inner_ids = list(bias.bulky_ids)

    if bias.conflicted_ids:
        bias.findings.append({
            "code": UNSATISFIED_CONFLICT,
            "package_ids": list(bias.conflicted_ids),
            "reason": "同一货物同时命中相反的位置偏好，本轮不代为选择方向，位置保持求解器原结果。",
            "resolution": "请在单票配置中停用其中一条规则，或人工指定取舍后再重算。",
        })
    if not bias.active():
        bias.findings.append({
            "code": NO_SOLVER_BIAS,
            "package_ids": [],
            "reason": "规则已启用但没有任何可匹配的具体货物，本次未向求解器下发偏好。",
            "resolution": "请显式指定 CargoPackage ID、可靠标签，或提供尺寸/体积阈值。",
        })
    return bias


# --------------------------------------------------------------------- measuring
def _placement_index(plan: dict) -> dict[str, dict]:
    return {str(item["cargo_id"]): item
            for item in (plan.get("cargo_coordinates") or [])}


def _door_side(piece: dict, length_mm: float) -> float | None:
    return coordinates.door_distance_mm(length_mm, piece.get("x"),
                                        piece.get("length_mm"))


def _overlap(a0: float, a1: float, b0: float, b1: float) -> bool:
    return a0 < b1 - 1e-6 and a1 > b0 + 1e-6


def _obstructed_by(piece: dict, others: list[dict]) -> list[str]:
    """Which pieces stand between ``piece`` and the doors.

    A blocker must be closer to the door along x *and* share the piece's lateral
    and vertical extent -- cargo alongside it does not block access, and neither
    does cargo in a different layer.
    """
    px0, px1 = piece["x"], piece["x"] + piece["length_mm"]
    py0, py1 = piece["y"], piece["y"] + piece["width_mm"]
    pz0, pz1 = piece["z"], piece["z"] + piece["height_mm"]
    out: list[str] = []
    for other in others:
        if other["cargo_id"] == piece["cargo_id"]:
            continue
        ox0, ox1 = other["x"], other["x"] + other["length_mm"]
        oy0, oy1 = other["y"], other["y"] + other["width_mm"]
        oz0, oz1 = other["z"], other["z"] + other["height_mm"]
        # Strictly more door-ward: the far face is beyond this piece's far face.
        if ox1 <= px1 + 1e-6 and ox0 <= px0 + 1e-6:
            continue
        if _overlap(py0, py1, oy0, oy1) and _overlap(pz0, pz1, oz0, oz1):
            out.append(str(other["cargo_id"]))
    return sorted(out)


def _loaded_on_top(piece: dict, supported: dict[str, list[str]]) -> list[str]:
    return sorted(cid for cid, below in supported.items()
                  if piece["cargo_id"] in below)


def evaluate_plan(plan: dict, bias: PreferenceBias,
                  container: Any | None = None,
                  band_mm: float = coordinates.DEFAULT_ZONE_BAND_MM) -> dict:
    """Measure the finished plan against the preference, package by package."""
    container_dict = plan.get("container") or {}
    length_mm = float(
        getattr(container, "internal_length_mm", None)
        or container_dict.get("internal_length_mm") or 0.0)
    placements = _placement_index(plan)
    others = list(placements.values())
    supported: dict[str, list[str]] = {}
    for rel in (plan.get("stacking_relationships") or []):
        supported[str(rel.get("cargo_id"))] = [str(s) for s in (rel.get("supported_by") or [])]

    def _entry(rule: str, cargo_id: str, *, zone: str, order: str | None,
               extra: dict | None = None) -> dict:
        piece = placements.get(cargo_id)
        record = {
            "rule": rule,
            "cargo_id": cargo_id,
            "physical_package_id": bias.physical_by_cargo.get(cargo_id),
            "preferred_zone": zone,
            "loading_order": order,
            "placed": piece is not None,
            "x_mm": piece.get("x") if piece else None,
            "length_mm": piece.get("length_mm") if piece else None,
            "door_distance_mm": _door_side(piece, length_mm) if piece else None,
            "inner_distance_mm": coordinates.inner_distance_mm(piece.get("x")) if piece else None,
            "progress_to_door": coordinates.normalised_progress(
                internal_length_mm=length_mm, x=piece.get("x"),
                length_mm=piece.get("length_mm")) if piece else None,
            "actual_zone": coordinates.zone_of(
                internal_length_mm=length_mm, x=piece.get("x"),
                length_mm=piece.get("length_mm"), band_mm=band_mm) if piece else
                coordinates.UNKNOWN_ZONE,
            "zone_band_mm": band_mm,
            "satisfied": False,
            "reason": None,
        }
        if extra:
            record.update(extra)
        return record

    rules: dict[str, list[dict]] = {
        lprefs.RULE_OVERSIZED: [], lprefs.RULE_BULKY: [], lprefs.RULE_INSPECTION: []}

    for cargo_id in bias.oversized_ids:
        record = _entry(lprefs.RULE_OVERSIZED, cargo_id,
                        zone=lprefs.DOOR_ZONE, order=None)
        if not record["placed"]:
            record["reason"] = UNSATISFIED_NOT_PLACED
        elif record["actual_zone"] == coordinates.DOOR_ZONE:
            record["satisfied"] = True
        else:
            record["reason"] = UNSATISFIED_NOT_AT_DOOR
        rules[lprefs.RULE_OVERSIZED].append(record)

    for cargo_id in bias.bulky_ids:
        record = _entry(lprefs.RULE_BULKY, cargo_id,
                        zone=lprefs.INNER_ZONE, order=lprefs.LOAD_FIRST)
        if not record["placed"]:
            record["reason"] = UNSATISFIED_NOT_PLACED
        elif record["actual_zone"] == coordinates.INNER_ZONE:
            record["satisfied"] = True
        else:
            record["reason"] = UNSATISFIED_NOT_INSIDE
        rules[lprefs.RULE_BULKY].append(record)

    for cargo_id in bias.inspection_ids:
        piece = placements.get(cargo_id)
        blockers = _obstructed_by(piece, others) if piece else []
        on_top = _loaded_on_top(piece, supported) if piece else []
        record = _entry(
            lprefs.RULE_INSPECTION, cargo_id, zone=lprefs.DOOR_ZONE,
            order=lprefs.LOAD_LAST,
            extra={
                "blocked_by_cargo_ids": blockers,
                "topped_by_cargo_ids": on_top,
                "accessible": False,
                "avoid_obstruction_met": False,
                "avoid_top_load_met": False,
            })
        if not record["placed"]:
            record["reason"] = UNSATISFIED_NOT_PLACED
        else:
            at_door = record["actual_zone"] == coordinates.DOOR_ZONE
            record["avoid_obstruction_met"] = not blockers
            # "Nothing stacked on it" is measured, not assumed.  A soft
            # preference cannot forbid a legal stack, so when one exists it is
            # reported rather than quietly satisfied.
            record["avoid_top_load_met"] = not on_top
            record["accessible"] = bool(at_door and not blockers)
            # The position itself is the objective the solver works on; the
            # access conditions are measured separately because a soft rule may
            # not override a legal stacking decision.  Both are stated, so a
            # reader can see "at the door but under another carton" instead of a
            # single misleading bool.
            record["satisfied"] = bool(at_door)
            record["preference_fully_met"] = bool(
                at_door and not blockers and not on_top)
            if not at_door:
                record["reason"] = UNSATISFIED_NOT_AT_DOOR
            elif blockers:
                record["reason"] = UNSATISFIED_OBSTRUCTED
            elif on_top:
                record["reason"] = UNSATISFIED_TOP_LOAD
        rules[lprefs.RULE_INSPECTION].append(record)

    return {
        "band_mm": band_mm,
        "container_internal_length_mm": length_mm or None,
        "rules": rules,
    }


def recommended_sequence(plan: dict, bias: PreferenceBias) -> dict:
    """A *recommendation*, derived from the existing loading order.

    The plan's own sequence is kept as the base (front to door, every support
    before the piece on it).  The preferences then tag which pieces an operator
    would ideally load first (bulky, going deep) and last (inspection goods left
    at the door).  This is not a dynamic loading simulation and says so.
    """
    base = list(plan.get("loading_order") or [])
    first = set(bias.bulky_ids)
    last = set(bias.inspection_ids)
    rows = []
    for item in base:
        cargo_id = str(item.get("cargo_id"))
        tag = None
        if cargo_id in last:
            tag = lprefs.LOAD_LAST
        elif cargo_id in first:
            tag = lprefs.LOAD_FIRST
        rows.append({**item, "preference_order": tag})
    # Stable partition: within each batch the solved front-to-door order stands,
    # because moving a support after the piece it carries is not an option.
    ordered = ([r for r in rows if r["preference_order"] == lprefs.LOAD_FIRST]
               + [r for r in rows if r["preference_order"] is None]
               + [r for r in rows if r["preference_order"] == lprefs.LOAD_LAST])
    return {
        "basis": ("在 plan.loading_order（箱头→箱门、支撑件先于被支撑件）之上，"
                  "按偏好把大体积货前移、验货货后置；同一批内保持原顺序。"),
        "dynamic_loading_simulation_executed": False,
        "solver_position_preference_executed": True,
        "sequence": [{**row, "sequence": index + 1}
                     for index, row in enumerate(ordered)],
    }


# --------------------------------------------------------------------- report
def report(bias: PreferenceBias, plan: dict, container: Any | None = None,
           *, strategy_code: str | None = None,
           executed: bool = True) -> dict:
    """Full, auditable statement of what ran and what came of it."""
    measured = evaluate_plan(plan, bias, container)
    # The data layer's own findings (an unresolved ID, a required selection, an
    # unsupported version) belong in this report too: a caller that only reads
    # ``loading_preferences`` must not have to know a second code path exists.
    findings = [finding.to_dict() for finding in bias.result.findings]
    findings.extend(bias.findings)
    if not executed and bias.enabled:
        findings.append({
            "code": NOT_EXECUTED_BY_STRATEGY,
            "package_ids": [],
            "reason": (f"当前策略 {strategy_code or '默认'} 没有可安全复用的候选布局机制，"
                       "本轮未向该策略下发偏好；摆放结果与未启用偏好时一致。"),
            "resolution": "改用 N_LAYER_CONSTRAINT_AWARE 策略，或等待该策略的偏好接入。",
        })

    rule_summary: dict[str, dict] = {}
    for name, entries in measured["rules"].items():
        rule_summary[name] = {
            "enabled": bool((bias.config.get(name) or {}).get("enabled")),
            "matched_package_count": len(entries),
            "satisfied_count": sum(1 for e in entries if e["satisfied"]),
            # For the inspection rule the position and the access conditions are
            # separate promises; the second number says how many met both.
            "fully_satisfied_count": sum(
                1 for e in entries if e.get("preference_fully_met", e["satisfied"])),
            "preferences": entries,
        }

    for name, entries in measured["rules"].items():
        for entry in entries:
            if entry["reason"] and entry["reason"] != UNSATISFIED_NOT_PLACED:
                findings.append({
                    "code": entry["reason"],
                    "package_ids": [entry["cargo_id"]],
                    "rules": [name],
                    "reason": _reason_text(entry),
                    "resolution": _resolution_text(entry),
                })

    # Door-side contention is a real resource conflict between inspection goods
    # and oversized cargo; it is reported, never resolved by the optimizer.
    door_users = {**{cid: lprefs.RULE_OVERSIZED for cid in bias.oversized_ids},
                  **{cid: lprefs.RULE_INSPECTION for cid in bias.inspection_ids}}
    if len(door_users) > 1 and bias.oversized_ids and bias.inspection_ids:
        findings.append({
            "code": "DOOR_ZONE_CONTENTION_REVIEW_REQUIRED",
            "package_ids": sorted(door_users),
            "rules": sorted(set(door_users.values())),
            "reason": "大件/超长货与验货预留货同时要求门口区域，存在门口资源竞争。",
            "resolution": "人工复核门口可用长度与可接近性，必要时指定取舍；本轮未改动摆放。",
        })

    sequence = recommended_sequence(plan, bias) if executed else None
    return {
        "enabled": bias.enabled,
        "solver_executed": executed,
        "strategy_code": strategy_code,
        "config": bias.config,
        "axis": coordinates.describe_axis(),
        "zone_band_mm": measured["band_mm"],
        "container_internal_length_mm": measured["container_internal_length_mm"],
        "rules": rule_summary,
        "conflicted_package_ids": list(bias.conflicted_ids),
        "findings": findings,
        "validation_issues": list(bias.result.validation_issues),
        "recommended_loading_sequence": sequence,
        "execution_scope": {
            "solver_position_preference_executed": bool(executed and bias.active()),
            "recommended_loading_sequence_generated": sequence is not None,
            "dynamic_loading_simulation_executed": False,
            "hard_safety_rules_unchanged": True,
        },
    }


def _reason_text(entry: dict) -> str:
    rule = entry["rule"]
    if rule == lprefs.RULE_OVERSIZED:
        return (f"{entry['cargo_id']} 距箱门 {entry['door_distance_mm']} mm，"
                f"未落入门口带 {entry['zone_band_mm']} mm 内。")
    if rule == lprefs.RULE_BULKY:
        return (f"{entry['cargo_id']} 距箱头 {entry['inner_distance_mm']} mm，"
                f"未落入柜内深处带 {entry['zone_band_mm']} mm 内。")
    detail = []
    if entry.get("blocked_by_cargo_ids"):
        detail.append("门口方向被 " + "、".join(entry["blocked_by_cargo_ids"]) + " 遮挡")
    if entry.get("topped_by_cargo_ids"):
        detail.append("上方另有 " + "、".join(entry["topped_by_cargo_ids"]))
    if entry["actual_zone"] != coordinates.DOOR_ZONE:
        detail.append(f"距箱门 {entry['door_distance_mm']} mm")
    return "；".join(detail) or "未满足门口预留。"


def _resolution_text(entry: dict) -> str:
    if entry["reason"] == UNSATISFIED_NOT_PLACED:
        return "该件未被装入本柜；请拆票、换柜型或人工确认。"
    if entry["rule"] == lprefs.RULE_INSPECTION:
        return ("门口空间或叠放关系不允许，属软偏好未满足；不得为此违反尺寸、承压或重量规则。"
                "可考虑减少验货预留件数或指定其它货物。")
    return ("软偏好未满足，几何/安全约束优先；可调整其它规则或人工复核后另行安排。")
