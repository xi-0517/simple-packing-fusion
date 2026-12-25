"""Gate 2B-2: match unplaced cargo to Candidate Envelopes -- geometry only.

This module answers one narrow question: for each unplaced cargo, which
Candidate Envelopes could geometrically contain one of its allowed spatial
orientations, and why not for the ones that cannot.

It is deliberately NOT a placement generator and NOT a safety decision:

* it creates no Placement and mutates no cargo / placement / envelope;
* it does not check bearing, the 25kg rule, declared top load or customer
  rules -- those belong to the per-system validators;
* it does not check the door path -- every match is ENTRY_PATH_UNVERIFIED;
* an envelope may overlap another envelope; matches are NEVER summed into any
  volume and are never reported as "will fit safely".

A support-surface precheck is performed so a floating cavity is flagged, but it
is a geometric contact test only (floor or a real placement top face under the
envelope footprint), not a bearing proof.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Iterable, Mapping

from .orientation import MODULE_VERSION as ORIENTATION_VERSION
from .orientation import Orientation, enumerate_orientations, resolve_orientation_policy

MODULE_VERSION = "2B-2.0"
_EPS = 1e-6  # 0.001 mm, consistent with residual3d micron quantisation


@dataclass(frozen=True)
class MatchBudget:
    """Independent limits for matching. Never shared with geometry/search budgets."""

    max_unplaced_cargo: int = 5_000
    max_envelopes: int = 20_000
    max_orientations_per_cargo: int = 6
    max_fit_checks: int = 2_000_000
    max_matches: int = 100_000

    def to_dict(self) -> dict[str, int]:
        return asdict(self)


@dataclass(frozen=True)
class SupportPrecheck:
    """Geometric support-surface existence, NOT a bearing verdict."""

    support_state: str                 # FLOOR_SUPPORT | CARGO_TOP_SUPPORT | UNSUPPORTED
    supports: tuple[str, ...] = field(default_factory=tuple)
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["supports"] = list(self.supports)
        payload["is_bearing_verdict"] = False
        return payload


@dataclass(frozen=True)
class EnvelopeMatch:
    envelope_id: str
    cargo_id: str
    source_ref: str
    orientation_code: str
    axis_map: dict[str, str]
    x_mm: float
    y_mm: float
    z_mm: float
    length_mm: float
    width_mm: float
    height_mm: float
    gap_x_mm: float
    gap_y_mm: float
    gap_z_mm: float
    volume_m3: float
    source_partition_ids: tuple[str, ...]
    support: SupportPrecheck
    geometry_only: bool = True
    entry_path_state: str = "ENTRY_PATH_UNVERIFIED"
    safety_state: str = "NOT_EVALUATED_BY_MATCHER"

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["source_partition_ids"] = list(self.source_partition_ids)
        payload["support"] = self.support.to_dict()
        return payload


def _get(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _source_ref(cargo: Any) -> str:
    refs = _get(cargo, "source_refs", None) or []
    if isinstance(refs, (list, tuple)):
        for ref in refs:
            if isinstance(ref, Mapping) and ref.get("source_ref"):
                return str(ref["source_ref"])
    return str(_get(cargo, "package_id", None) or _get(cargo, "cargo_id", "UNKNOWN"))


def _cargo_volume_m3(orientation: Orientation) -> float:
    return orientation.length_mm * orientation.width_mm * orientation.height_mm / 1e9


def _envelope_box(env: Mapping[str, Any]) -> tuple[float, float, float, float, float, float] | None:
    try:
        box = (
            float(env["x_mm"]), float(env["y_mm"]), float(env["z_mm"]),
            float(env["length_mm"]), float(env["width_mm"]), float(env["height_mm"]),
        )
    except (KeyError, TypeError, ValueError):
        return None
    if min(box[3:]) <= 0 or min(box[:3]) < -_EPS:
        return None
    return box


def _support_precheck(env_box: tuple[float, float, float, float, float, float],
                      placements: Iterable[Mapping[str, Any]]) -> SupportPrecheck:
    """Does a real surface exist directly under the envelope footprint?

    This is a geometric contact existence test.  It does NOT assert that the
    supporting cargo can carry the load, nor that contact area is sufficient.
    """
    ex, ey, ez, el, ew, _eh = env_box
    if abs(ez) <= _EPS:
        return SupportPrecheck("FLOOR_SUPPORT", (), "空腔底面落在柜底 z=0；仅证明存在柜底接触面")

    supporters: list[str] = []
    for pl in placements:
        pl_x = _get(pl, "x", _get(pl, "x_mm", None))
        pl_y = _get(pl, "y", _get(pl, "y_mm", None))
        pl_z = _get(pl, "z", _get(pl, "z_mm", None))
        pl_l = _get(pl, "length_mm", None)
        pl_w = _get(pl, "width_mm", None)
        pl_h = _get(pl, "height_mm", None)
        try:
            top = float(pl_z) + float(pl_h)
        except (TypeError, ValueError):
            continue
        if abs(top - ez) > _EPS:
            continue
        try:
            overlap_x = min(ex + el, float(pl_x) + float(pl_l)) - max(ex, float(pl_x))
            overlap_y = min(ey + ew, float(pl_y) + float(pl_w)) - max(ey, float(pl_y))
        except (TypeError, ValueError):
            continue
        if overlap_x > _EPS and overlap_y > _EPS:
            supporters.append(str(_get(pl, "cargo_id", "UNKNOWN")))
    if supporters:
        return SupportPrecheck(
            "CARGO_TOP_SUPPORT", tuple(sorted(set(supporters))),
            "空腔底面与已有货物顶面同高且 xy 投影有交叠；仅证明存在接触面，未验证承压",
        )
    return SupportPrecheck(
        "UNSUPPORTED", (),
        "空腔底面既不在柜底，也没有同高的已有货物顶面；悬空候选，拒绝几何匹配",
    )


def _match_key(match: EnvelopeMatch, cargo_volume_m3: float, door_length_mm: float | None):
    """Deterministic ordering per task book section 4.4 (search order only).

    1) orientation preference (upright first); 2) dimension fit (sum of gaps);
    3) support condition; 4) placeable volume; 5) cargo volume; 6) door
    proximity (larger x = closer to doors); 7) cargo_id/source_ref tiebreak.
    """
    upright = 0 if match.orientation_code.endswith("H") else 1
    fit = match.gap_x_mm + match.gap_y_mm + match.gap_z_mm
    support_order = {"FLOOR_SUPPORT": 0, "CARGO_TOP_SUPPORT": 1, "UNSUPPORTED": 2}[match.support.support_state]
    near_door = -(match.x_mm + match.length_mm / 2.0) if door_length_mm is not None else 0.0
    return (
        upright,
        round(fit, 3),
        support_order,
        -round(match.volume_m3, 9),
        -round(cargo_volume_m3, 9),
        round(near_door, 3),
        match.cargo_id,
        match.source_ref,
        match.envelope_id,
        match.orientation_code,
    )


def match_cargo_to_envelopes(
    unplaced: Iterable[Any],
    envelopes: Iterable[Mapping[str, Any]],
    placements: Iterable[Mapping[str, Any]] = (),
    *,
    container: Mapping[str, Any] | None = None,
    budget: MatchBudget | Mapping[str, int] | None = None,
) -> dict[str, Any]:
    """Match unplaced cargo to residual Candidate Envelopes.

    Returns a dict result (same style as residual3d.analyze_residual_space).
    No input object is modified and no placement is produced.
    """
    resolved = MatchBudget(**dict(budget)) if isinstance(budget, Mapping) else (budget or MatchBudget())

    cargo_list = list(unplaced)
    env_list = [dict(e) for e in envelopes if isinstance(e, Mapping)]
    placement_list = [dict(p) for p in placements if isinstance(p, Mapping)]
    truncated_cargo = len(cargo_list) > resolved.max_unplaced_cargo
    cargo_list = cargo_list[:resolved.max_unplaced_cargo]
    truncated_env = len(env_list) > resolved.max_envelopes
    env_list = env_list[:resolved.max_envelopes]

    checked = [(e.get("envelope_id") or f"E{idx+1:03d}", _envelope_box(e), e) for idx, e in enumerate(env_list)]
    checked = [(eid, box, e) for eid, box, e in checked if box is not None]

    door_length: float | None = None
    if container is not None:
        try:
            door_length = float(container["internal_length_mm"])
        except (KeyError, TypeError, ValueError):
            door_length = None

    matches: list[EnvelopeMatch] = []
    per_cargo: list[dict[str, Any]] = []
    cargo_volume_by_id: dict[str, float] = {}
    fit_checks = 0
    budget_hit = False

    for cargo in cargo_list:
        cargo_id = str(_get(cargo, "package_id", None) or _get(cargo, "cargo_id", "UNKNOWN"))
        source_ref = _source_ref(cargo)
        policy = resolve_orientation_policy(cargo)
        orientations = enumerate_orientations(cargo, policy)
        if len(orientations) > resolved.max_orientations_per_cargo:
            orientations = orientations[:resolved.max_orientations_per_cargo]
            budget_hit = True

        reasons: list[dict[str, Any]] = []
        if not orientations:
            reasons.append({"code": "NO_VALID_ORIENTATION",
                            "message": "货物缺少正三维尺寸，无法生成任何有效朝向"})
        if getattr(cargo, "issues", None):
            for issue in cargo.issues:
                if isinstance(issue, Mapping) and issue.get("code") == "MISSING_DIMENSION":
                    reasons.append({"code": "MISSING_DIMENSION",
                                    "message": "源数据缺少长/宽/高，几何匹配不确定"})

        cargo_matches: list[EnvelopeMatch] = []
        for eid, box, env in checked:
            ex, ey, ez, el, ew, eh = box
            for orientation in orientations:
                fit_checks += 1
                if fit_checks > resolved.max_fit_checks:
                    budget_hit = True
                    reasons.append({"code": "BUDGET_FIT_CHECKS_EXCEEDED",
                                    "message": "几何适配检查达到预算，匹配结果非穷尽"})
                    break
                if (orientation.length_mm > el + _EPS
                        or orientation.width_mm > ew + _EPS
                        or orientation.height_mm > eh + _EPS):
                    continue
                support = _support_precheck(box, placement_list)
                if support.support_state == "UNSUPPORTED":
                    reasons.append({"code": "UNSUPPORTED_ENVELOPE", "envelope_id": eid,
                                    "message": "空腔底面悬空，无真实支撑面；拒绝几何匹配"})
                    continue
                if len(matches) >= resolved.max_matches:
                    budget_hit = True
                    reasons.append({"code": "BUDGET_MATCHES_EXCEEDED",
                                    "message": "匹配数量达到预算，后续候选被截断"})
                    break
                match = EnvelopeMatch(
                    envelope_id=eid,
                    cargo_id=cargo_id,
                    source_ref=source_ref,
                    orientation_code=orientation.orientation_code,
                    axis_map=dict(orientation.axis_map),
                    x_mm=ex, y_mm=ey, z_mm=ez,
                    length_mm=orientation.length_mm,
                    width_mm=orientation.width_mm,
                    height_mm=orientation.height_mm,
                    gap_x_mm=round(el - orientation.length_mm, 3),
                    gap_y_mm=round(ew - orientation.width_mm, 3),
                    gap_z_mm=round(eh - orientation.height_mm, 3),
                    volume_m3=round(_cargo_volume_m3(orientation), 9),
                    source_partition_ids=tuple(env.get("source_partition_ids") or ()),
                    support=support,
                )
                matches.append(match)
                cargo_matches.append(match)
            if budget_hit and fit_checks > resolved.max_fit_checks:
                break
            if budget_hit and len(matches) >= resolved.max_matches:
                break

        cargo_volume = max((_cargo_volume_m3(o) for o in orientations), default=0.0)
        cargo_volume_by_id[cargo_id] = cargo_volume
        cargo_matches.sort(key=lambda m: _match_key(m, cargo_volume, door_length))
        per_cargo.append({
            "cargo_id": cargo_id,
            "source_ref": source_ref,
            "original_dimensions_mm": {
                "length_mm": _get(cargo, "length_mm"),
                "width_mm": _get(cargo, "width_mm"),
                "height_mm": _get(cargo, "height_mm"),
            },
            "orientation_policy": policy.to_dict(),
            "allowed_orientation_codes": [o.orientation_code for o in orientations],
            "matched_envelope_count": len(cargo_matches),
            "best": cargo_matches[0].to_dict() if cargo_matches else None,
            "matches": [m.to_dict() for m in cargo_matches],
            "rejection_reasons": reasons,
        })

    matches.sort(key=lambda m: _match_key(
        m, cargo_volume_by_id.get(m.cargo_id, 0.0), door_length))

    status = "OK" if not (truncated_cargo or truncated_env or budget_hit) else "DEGRADED"
    warnings: list[dict[str, Any]] = []
    if truncated_cargo:
        warnings.append({"code": "BUDGET_UNPLACED_CARGO_TRUNCATED",
                         "message": "未装货物数量超过预算，仅匹配前若干件"})
    if truncated_env:
        warnings.append({"code": "BUDGET_ENVELOPES_TRUNCATED",
                         "message": "候选空间数量超过预算，仅匹配前若干候选取"})
    if budget_hit:
        warnings.append({"code": "BUDGET_MATCH_PARTIAL",
                         "message": "匹配达到预算；已确认匹配保留，但结果非穷尽"})

    matched_ids = {item["cargo_id"] for item in per_cargo if item["matched_envelope_count"] > 0}
    return {
        "status": status,
        "module_version": MODULE_VERSION,
        "orientation_module_version": ORIENTATION_VERSION,
        "basis": {
            "geometry_only": True,
            "placement_created": False,
            "cargo_or_envelope_mutated": False,
            "entry_path_state": "ENTRY_PATH_UNVERIFIED",
            "safety_state": "NOT_EVALUATED_BY_MATCHER",
            "exhaustive_all_placements": False,
        },
        "budget": {"limits": resolved.to_dict(),
                   "observed": {"fit_checks": fit_checks,
                                "matches": len(matches),
                                "cargo_considered": len(cargo_list),
                                "envelopes_considered": len(checked)}},
        "summary": {
            "cargo_considered": len(cargo_list),
            "cargo_with_match": len(matched_ids),
            "cargo_without_match": len(cargo_list) - len(matched_ids),
            "match_pairs": len(matches),
            "envelope_volume_counted": False,
            "candidate_envelopes_may_overlap": True,
        },
        "per_cargo": per_cargo,
        "ordered_matches": [m.to_dict() for m in matches],
        "errors": [],
        "warnings": warnings,
    }
