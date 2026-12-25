"""Optional, opt-in loading preferences -- the *data* layer.

These are *operator preferences*, not weight rules, not stacking safety rules
and not hard constraints.  Every rule is off by default.  This module can
validate a configuration, resolve explicit CargoPackage IDs, classify goods
from thresholds the caller actually supplied, and report conflicts; on its own
it never moves cargo and never changes a solver or validator result.

Execution lives in :mod:`preference_optimizer`, which turns the matches resolved
here into a bias the N-layer solver consumes and then measures the finished
placements.  Keeping the two apart is deliberate: the data layer can be used,
tested and audited without a solver, and the execution layer cannot invent a
match the data layer refused.

Coordinate convention (reused, not invented)::

    one_side.py / weight.py / analysis_diagrams.py / coordinates.py:
        x = 0 at the container front, +x toward the doors

``space_analysis.py`` used to carry an ``x < 900 == DOOR_SIDE`` heuristic with
the opposite direction; it now reads the same statement from
:mod:`coordinates`, which is the single place the direction is written down.
"""

from __future__ import annotations

import copy
from dataclasses import asdict, dataclass, field
from typing import Any, Iterable

from . import coordinates

DOOR_ZONE = "DOOR_ZONE"
INNER_ZONE = "INNER_ZONE"
LOAD_FIRST = "FIRST"
LOAD_LAST = "LAST"
#: Short aliases mirroring the configuration vocabulary.
FIRST = LOAD_FIRST
LAST = LOAD_LAST
PRIORITY_SOFT = "SOFT"
CONFLICT_POLICY = "FLAG_AND_REQUIRE_MANUAL"

RULE_OVERSIZED = "oversized_near_door"
RULE_BULKY = "bulky_first_inside"
RULE_INSPECTION = "inspection_reserved_near_door"
RULE_NAMES = (RULE_OVERSIZED, RULE_BULKY, RULE_INSPECTION)

ZONE_AXIS_SOURCE = (
    "backend/app/services/loading/coordinates.py 为唯一方向来源："
    "x 从箱头指向箱门；DOOR_ZONE 在 x+length 接近 internal_length_mm 一侧，"
    "INNER_ZONE 在 x 接近 0 一侧。"
    "space_analysis.py 已在 Phase D 改为读取同一约定（原 x<900 判定方向相反）。"
)

DEFAULT_CONFIG: dict[str, Any] = {
    "version": 1,
    "enabled": False,
    RULE_OVERSIZED: {
        "enabled": False,
        "package_ids": [],
        "tags": ["OVERSIZED", "OVERLENGTH"],
        "length_threshold_mm": None,
        "preferred_zone": DOOR_ZONE,
        "priority": PRIORITY_SOFT,
    },
    RULE_BULKY: {
        "enabled": False,
        "package_ids": [],
        "tags": ["BULKY"],
        "volume_threshold_m3": None,
        "loading_order": LOAD_FIRST,
        "preferred_zone": INNER_ZONE,
        "priority": PRIORITY_SOFT,
    },
    RULE_INSPECTION: {
        "enabled": False,
        "reserved_package_ids": [],
        "required_count": None,
        "loading_order": LOAD_LAST,
        "preferred_zone": DOOR_ZONE,
        "keep_accessible": True,
        "avoid_obstruction": True,
        "avoid_top_load": True,
        "priority": PRIORITY_SOFT,
    },
    "conflict_policy": CONFLICT_POLICY,
}


@dataclass
class PreferenceMatch:
    rule: str
    package_id: str
    physical_package_id: str | None
    preferred_zone: str | None
    loading_order: str | None
    priority: str
    basis: str
    evidence: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class PreferenceFinding:
    code: str
    package_ids: list[str] = field(default_factory=list)
    rules: list[str] = field(default_factory=list)
    reason: str = ""
    resolution: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class PreferenceResult:
    enabled: bool
    config: dict
    matches: list[PreferenceMatch] = field(default_factory=list)
    findings: list[PreferenceFinding] = field(default_factory=list)
    validation_issues: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "enabled": self.enabled,
            "config": copy.deepcopy(self.config),
            "matches": [m.to_dict() for m in self.matches],
            "findings": [f.to_dict() for f in self.findings],
            "validation_issues": [dict(i) for i in self.validation_issues],
            "solver_executed": False,
            "hard_safety_rules_unchanged": True,
        }


def default_config() -> dict:
    return copy.deepcopy(DEFAULT_CONFIG)


def _deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def resolve_preferences(customer_default: dict | None = None,
                        shipment_override: dict | None = None) -> dict:
    """Priority: explicit single-shipment config > customer default > system off."""
    config = default_config()
    if customer_default:
        config = _deep_merge(config, customer_default)
    if shipment_override:
        config = _deep_merge(config, shipment_override)
    if not config.get("enabled", False):
        # One master switch: an off top level can never leave a sub-rule live.
        for name in RULE_NAMES:
            rule = config.get(name)
            if isinstance(rule, dict):
                rule["enabled"] = False
    return config


def validate_preferences(config: dict | None) -> list[dict]:
    """Validate without inferring thresholds or package selections."""
    issues: list[dict] = []
    cfg = config or {}
    if cfg.get("version") != 1:
        issues.append({"code": "UNSUPPORTED_VERSION", "value": cfg.get("version")})
    if not isinstance(cfg.get("enabled", False), bool):
        issues.append({"code": "ENABLED_NOT_BOOLEAN"})
    for name in RULE_NAMES:
        rule = cfg.get(name)
        if not isinstance(rule, dict):
            issues.append({"code": "RULE_NOT_OBJECT", "rule": name})
            continue
        if not isinstance(rule.get("enabled", False), bool):
            issues.append({"code": "RULE_ENABLED_NOT_BOOLEAN", "rule": name})
        for key in ("package_ids", "reserved_package_ids", "tags"):
            if key in rule and not isinstance(rule[key], list):
                issues.append({"code": "ID_LIST_NOT_ARRAY", "rule": name, "field": key})
        zone = rule.get("preferred_zone")
        if zone is not None and zone not in (DOOR_ZONE, INNER_ZONE):
            issues.append({"code": "UNKNOWN_ZONE", "rule": name, "value": zone})
        if rule.get("priority", PRIORITY_SOFT) != PRIORITY_SOFT:
            issues.append({"code": "HARD_PRIORITY_NOT_ALLOWED", "rule": name,
                           "value": rule.get("priority")})
    oversized = cfg.get(RULE_OVERSIZED) or {}
    bulky = cfg.get(RULE_BULKY) or {}
    if oversized.get("length_threshold_mm") is not None:
        if not isinstance(oversized["length_threshold_mm"], (int, float)) \
                or oversized["length_threshold_mm"] <= 0:
            issues.append({"code": "INVALID_LENGTH_THRESHOLD"})
    if bulky.get("volume_threshold_m3") is not None:
        if not isinstance(bulky["volume_threshold_m3"], (int, float)) \
                or bulky["volume_threshold_m3"] <= 0:
            issues.append({"code": "INVALID_VOLUME_THRESHOLD"})
    inspection = cfg.get(RULE_INSPECTION) or {}
    if inspection.get("required_count") is not None:
        count = inspection["required_count"]
        if not isinstance(count, int) or isinstance(count, bool) or count < 1:
            issues.append({"code": "INVALID_REQUIRED_COUNT", "value": count})
    if cfg.get("conflict_policy") != CONFLICT_POLICY:
        issues.append({"code": "UNSUPPORTED_CONFLICT_POLICY",
                       "value": cfg.get("conflict_policy")})
    return issues


def _package_label(package: Any) -> str:
    return str(getattr(package, "physical_package_id", None)
               or getattr(package, "cargo_id", None)
               or getattr(package, "case_id", "") or "")


def _resolve_ids(ids: Iterable[Any], packages: list[Any]) -> tuple[list[Any], list[str]]:
    """Exact identity lookup only: no substring, no name or number guessing."""
    by_id: dict[str, Any] = {}
    for package in packages:
        for key in (getattr(package, "physical_package_id", None),
                    getattr(package, "cargo_id", None)):
            if key:
                by_id.setdefault(str(key), package)
    matched, unresolved = [], []
    for raw in ids or []:
        key = str(raw).strip()
        package = by_id.get(key)
        if package is None:
            unresolved.append(key)
        elif package not in matched:
            matched.append(package)
    return matched, unresolved


def _tags(package: Any) -> set[str]:
    tags = (getattr(package, "rule_constraints", None) or {}).get("tags")
    if tags is None:
        tags = getattr(package, "tags", None)
    if isinstance(tags, str):
        tags = [tags]
    return {str(t).strip().upper() for t in (tags or [])}


def _dimensions(package: Any) -> tuple[float, float, float] | None:
    dims = (getattr(package, "length_mm", None), getattr(package, "width_mm", None),
            getattr(package, "height_mm", None))
    if any(not isinstance(v, (int, float)) or v <= 0 for v in dims):
        return None
    return float(dims[0]), float(dims[1]), float(dims[2])


def evaluate_packages(config: dict | None, packages: list[Any], *,
                      container: Any | None = None) -> PreferenceResult:
    """Resolve matches/conflicts.  Never mutates a package or a plan."""
    cfg = config or default_config()
    issues = validate_preferences(cfg)
    enabled = bool(cfg.get("enabled", False)) and not any(
        i["code"] == "UNSUPPORTED_VERSION" for i in issues)
    result = PreferenceResult(enabled=enabled, config=copy.deepcopy(cfg),
                              validation_issues=issues)
    if not enabled:
        return result

    oversized = cfg.get(RULE_OVERSIZED) or {}
    bulky = cfg.get(RULE_BULKY) or {}
    inspection = cfg.get(RULE_INSPECTION) or {}

    if oversized.get("enabled"):
        explicit, unresolved = _resolve_ids(oversized.get("package_ids") or [], packages)
        for key in unresolved:
            result.findings.append(PreferenceFinding(
                "PREFERENCE_PACKAGE_ID_UNRESOLVED", [key], [RULE_OVERSIZED],
                "显式指定的 CargoPackage ID 未解析到实际包装。",
                "请人工确认 ID；不得按名称或序号猜测。"))
        configured_tags = {str(t).upper() for t in (oversized.get("tags") or [])}
        threshold = oversized.get("length_threshold_mm")
        for package in packages:
            basis, evidence = None, {}
            if package in explicit:
                basis, evidence = "explicit_package_id", {"requested_id": _package_label(package)}
            elif configured_tags & _tags(package):
                basis, evidence = "explicit_tag", {"tags": sorted(configured_tags & _tags(package))}
            elif isinstance(threshold, (int, float)):
                dims = _dimensions(package)
                if dims:
                    longest = max(dims)
                    if longest >= float(threshold):
                        basis = "configured_dimension_threshold"
                        evidence = {"max_dimension_mm": longest,
                                    "length_threshold_mm": threshold}
            if basis:
                result.matches.append(PreferenceMatch(
                    RULE_OVERSIZED, _package_label(package),
                    getattr(package, "physical_package_id", None),
                    oversized.get("preferred_zone", DOOR_ZONE), None,
                    PRIORITY_SOFT, basis, evidence))
        if threshold is None:
            result.findings.append(PreferenceFinding(
                "AUTO_SIZE_CLASSIFICATION_DISABLED", [], [RULE_OVERSIZED],
                "未配置 length_threshold_mm，不自动猜测大件/超长货。",
                "请指定尺寸阈值或显式 CargoPackage ID。"))

    if bulky.get("enabled"):
        explicit, unresolved = _resolve_ids(bulky.get("package_ids") or [], packages)
        for key in unresolved:
            result.findings.append(PreferenceFinding(
                "PREFERENCE_PACKAGE_ID_UNRESOLVED", [key], [RULE_BULKY],
                "显式指定的 CargoPackage ID 未解析到实际包装。",
                "请人工确认 ID；不得按名称或序号猜测。"))
        configured_tags = {str(t).upper() for t in (bulky.get("tags") or [])}
        threshold = bulky.get("volume_threshold_m3")
        for package in packages:
            basis, evidence = None, {}
            if package in explicit:
                basis, evidence = "explicit_package_id", {"requested_id": _package_label(package)}
            elif configured_tags & _tags(package):
                basis, evidence = "explicit_tag", {"tags": sorted(configured_tags & _tags(package))}
            elif isinstance(threshold, (int, float)):
                dims = _dimensions(package)
                if dims:
                    volume = dims[0] * dims[1] * dims[2] / 1e9
                    if volume >= float(threshold):
                        basis = "configured_volume_threshold"
                        evidence = {"volume_m3": round(volume, 6),
                                    "volume_threshold_m3": threshold}
            if basis:
                result.matches.append(PreferenceMatch(
                    RULE_BULKY, _package_label(package),
                    getattr(package, "physical_package_id", None),
                    bulky.get("preferred_zone", INNER_ZONE),
                    bulky.get("loading_order", LOAD_FIRST), PRIORITY_SOFT, basis, evidence))
        if threshold is None:
            result.findings.append(PreferenceFinding(
                "AUTO_VOLUME_CLASSIFICATION_DISABLED", [], [RULE_BULKY],
                "未配置 volume_threshold_m3，不自动猜测大体积货物。",
                "请指定体积阈值、可靠尺寸或显式 CargoPackage ID。"))

    if inspection.get("enabled"):
        reserved, unresolved = _resolve_ids(
            inspection.get("reserved_package_ids") or [], packages)
        for key in unresolved:
            result.findings.append(PreferenceFinding(
                "INSPECTION_PACKAGE_ID_UNRESOLVED", [key], [RULE_INSPECTION],
                "验货预留 ID 未解析到具体 CargoPackage。",
                "请人工选择实际包装；不得从清单中擅自挑货。"))
        required = inspection.get("required_count")
        if not reserved and required is not None:
            result.findings.append(PreferenceFinding(
                "INSPECTION_SELECTION_REQUIRED", [], [RULE_INSPECTION],
                "仅给出 required_count 而未指定具体货物，不能确定验货对象。",
                "请配置 reserved_package_ids；数量本身不构成选货依据。"))
        elif required is not None and len(reserved) < int(required):
            result.findings.append(PreferenceFinding(
                "INSPECTION_COUNT_NOT_SATISFIED",
                [_package_label(p) for p in reserved], [RULE_INSPECTION],
                f"已指定 {len(reserved)} 件，少于要求 {int(required)} 件。",
                "请补足具体 CargoPackage ID。"))
        for package in reserved:
            result.matches.append(PreferenceMatch(
                RULE_INSPECTION, _package_label(package),
                getattr(package, "physical_package_id", None),
                inspection.get("preferred_zone", DOOR_ZONE),
                inspection.get("loading_order", LOAD_LAST), PRIORITY_SOFT,
                "explicit_reservation", {
                    "keep_accessible": bool(inspection.get("keep_accessible", True)),
                    "avoid_obstruction": bool(inspection.get("avoid_obstruction", True)),
                    "avoid_top_load": bool(inspection.get("avoid_top_load", True)),
                }))

    by_package: dict[str, list[PreferenceMatch]] = {}
    for match in result.matches:
        by_package.setdefault(match.package_id, []).append(match)
    for package_id, matches in by_package.items():
        rules = {m.rule for m in matches}
        if {RULE_OVERSIZED, RULE_BULKY} <= rules:
            result.findings.append(PreferenceFinding(
                "PREFERENCE_CONFLICT", [package_id],
                [RULE_OVERSIZED, RULE_BULKY],
                "同一货物同时被要求靠门与放柜内深处，位置目标相反。",
                "按 FLAG_AND_REQUIRE_MANUAL 由人工决定优先级；本模块不选择。"))
        if RULE_INSPECTION in rules and len(rules) > 1:
            result.findings.append(PreferenceFinding(
                "INSPECTION_PREFERENCE_PRIORITY", [package_id], sorted(rules),
                "显式验货预留是更明确的单票操作指令，优先作为一般位置偏好的参考。",
                "仍须满足全部强制安全约束；优先级只影响偏好解释，不改动摆放。"))

    door_ids = {m.package_id for m in result.matches
                if m.preferred_zone == DOOR_ZONE}
    if RULE_INSPECTION in {m.rule for m in result.matches} and len(door_ids) > 1:
        result.findings.append(PreferenceFinding(
            "DOOR_ZONE_CONTENTION_REVIEW_REQUIRED", sorted(door_ids),
            sorted({m.rule for m in result.matches if m.package_id in door_ids}),
            "多件货物同时要求门口区域，存在资源竞争；未核算门口可用空间。",
            "人工复核门口尺寸、可接近性与强制安全约束后再执行。"))
    return result


def canonical_plan_metadata(plan: dict, result: PreferenceResult,
                            *, container: Any | None = None) -> dict:
    """Return a *new* canonical plan with preference metadata attached.

    This is the config-only helper: it copies the solver output unchanged and
    always reports ``solver_executed = False``, because this function did not run
    anything.  The executed path is :func:`preference_optimizer.report`, which
    measures the finished placements and is what ``build_plan`` attaches.
    """
    metadata = result.to_dict()
    metadata["zone_semantics"] = {
        "DOOR_ZONE": "靠近柜门的一侧（坐标由 coordinates.py 统一解释）",
        "INNER_ZONE": "远离柜门的柜内深处（坐标由 coordinates.py 统一解释）",
        "axis": coordinates.describe_axis(),
        "axis_source": ZONE_AXIS_SOURCE,
        "coordinate_emit": "SEE preference_optimizer.report",
    }
    metadata["container_snapshot"] = (
        {"code": getattr(container, "code", None),
         "door_width_mm": getattr(container, "door_width_mm", None),
         "door_height_mm": getattr(container, "door_height_mm", None),
         "internal_length_mm": getattr(container, "internal_length_mm", None)}
        if container is not None else None)
    out = copy.deepcopy(plan)
    out["loading_preferences"] = metadata
    return out
