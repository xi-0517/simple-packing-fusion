"""Read-only 3D residual-space analyser (Gate 2A).

This module never writes to a plan and never creates a placement.  It takes an
already-decided placement list, validates it as geometry, compresses the real
coordinates, partitions the empty region into disjoint cuboids, and reports
candidate envelopes separately.  Candidate envelopes are *not* volume.
"""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from dataclasses import dataclass
from typing import Any, Iterable, Mapping

from ..loading import coordinates
from ..loading.space_analysis import _merge_cells
from .models import (
    CandidateEnvelope,
    EnvelopeSearchBudget,
    FreePartition,
    PlacementBox,
    ResidualBudget,
)
from .search import search_maximal_empty_boxes

MODULE_VERSION = "residual3d-gate2a"
MICRONS_PER_MM = 1_000
MICRONS_PER_M = 1_000_000
VOLUME_MICRONS3_PER_M3 = MICRONS_PER_M**3
AREA_MICRONS2_PER_M2 = MICRONS_PER_M**2


@dataclass(frozen=True)
class _Box:
    cargo_id: str
    x: int
    y: int
    z: int
    x1: int
    y1: int
    z1: int
    container_index: int | None
    source_ref: str | None

    @classmethod
    def from_microns(cls, placement: PlacementBox) -> "_Box":
        return cls(
            cargo_id=placement.cargo_id,
            x=placement.x_mm,
            y=placement.y_mm,
            z=placement.z_mm,
            x1=placement.x1_mm,
            y1=placement.y1_mm,
            z1=placement.z1_mm,
            container_index=placement.container_index,
            source_ref=placement.source_ref,
        )

    @property
    def volume_microns3(self) -> int:
        return (self.x1 - self.x) * (self.y1 - self.y) * (self.z1 - self.z)


@dataclass(frozen=True)
class _Partition:
    partition_id: str
    i0: int
    i1: int
    j0: int
    j1: int
    k0: int
    k1: int
    x: int
    y: int
    z: int
    x1: int
    y1: int
    z1: int

    @property
    def cell_count(self) -> int:
        return (self.i1 - self.i0) * (self.j1 - self.j0) * (self.k1 - self.k0)


def _read(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _qmicron(value: Any) -> int:
    if value is None:
        raise ValueError("坐标/尺寸不能为空")
    number = float(value)
    if number != number or number in (float("inf"), float("-inf")):
        raise ValueError("坐标/尺寸必须是有限数字")
    return int(round(number * MICRONS_PER_MM))


def _mm(value: int) -> float:
    return round(value / MICRONS_PER_MM, 3)


def _m3(value: int) -> float:
    return round(value / VOLUME_MICRONS3_PER_M3, 9)


def _m2(value: int) -> float:
    return round(value / AREA_MICRONS2_PER_M2, 6)


def _issue(code: str, message: str, **details: Any) -> dict[str, Any]:
    return {"code": code, "message": message, **details}


def _empty_result(
    *,
    container_id: str,
    container: dict[str, Any],
    fingerprint: str,
    limits: dict[str, Any],
    observed: dict[str, Any],
    errors: list[dict[str, Any]],
    warnings: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        "status": "INVALID_INPUT" if errors and not any(
            e["code"].startswith("BUDGET_") for e in errors) else "DEGRADED",
        "module_version": MODULE_VERSION,
        "container_id": container_id,
        "coordinate_system": {
            **coordinates.describe_axis(),
            "coordinate_precision": "0.001 mm（仅用于坐标身份归一化，不是固定网格）",
            "grid_resolution_mm": None,
            "uses_fixed_grid": False,
        },
        "boundaries": container,
        "input_summary": {
            "placement_count": observed.get("placements", 0),
            "input_fingerprint": fingerprint,
            "container_index": observed.get("container_index"),
        },
        "budget": {"limits": limits, "observed": observed},
        "metrics": None,
        "partitions": [],
        "top_partitions": [],
        "largest_partition": None,
        "candidate_envelopes": [],
        "errors": errors,
        "warnings": warnings,
        "completeness": {
            "geometry_valid": False,
            "partition_complete": False,
            "adjacency_complete": False,
            "candidate_envelopes_complete": False,
        },
    }


def _normalise_container(container: Any, height_limit_mm: Any) -> dict[str, Any]:
    length = _qmicron(_read(container, "internal_length_mm"))
    width = _qmicron(_read(container, "internal_width_mm"))
    internal_height = _qmicron(_read(container, "internal_height_mm"))
    if length <= 0 or width <= 0 or internal_height <= 0:
        raise ValueError("容器内部长宽高必须为正数")

    height = internal_height
    source = "CONTAINER_INTERNAL"
    if height_limit_mm is not None:
        height = _qmicron(height_limit_mm)
        source = "CALLER_HEIGHT_LIMIT"
        if height <= 0 or height > internal_height:
            raise ValueError("height_limit_mm 必须大于 0 且不超过容器内高")

    door_width = _read(container, "door_width_mm")
    door_height = _read(container, "door_height_mm")
    return {
        "container_code": _read(container, "code") or _read(container, "container_code"),
        "internal_length_mm": _mm(length),
        "internal_width_mm": _mm(width),
        "internal_height_mm": _mm(internal_height),
        "door_width_mm": None if door_width is None else _mm(_qmicron(door_width)),
        "door_height_mm": None if door_height is None else _mm(_qmicron(door_height)),
        "height_limit_mm": _mm(height),
        "height_limit_source": source,
        "length_microns": length,
        "width_microns": width,
        "height_microns": height,
        "internal_height_microns": internal_height,
    }


def _normalise_placements(placements: Iterable[Any]) -> tuple[list[PlacementBox], str | None]:
    out: list[PlacementBox] = []
    indices: set[int] = set()
    for index, raw in enumerate(placements or []):
        cargo_id = str(_read(raw, "cargo_id") or _read(raw, "package_id")
                       or _read(raw, "case_id") or f"PLACEMENT-{index + 1}")
        item = PlacementBox(
            cargo_id=cargo_id,
            x_mm=_qmicron(_read(raw, "x")),
            y_mm=_qmicron(_read(raw, "y")),
            z_mm=_qmicron(_read(raw, "z")),
            length_mm=_qmicron(_read(raw, "length_mm")),
            width_mm=_qmicron(_read(raw, "width_mm")),
            height_mm=_qmicron(_read(raw, "height_mm")),
            container_index=_read(raw, "container_index"),
            source_ref=str(_read(raw, "source_line_id") or _read(raw, "source_ref"))
            if (_read(raw, "source_line_id") or _read(raw, "source_ref")) else None,
        )
        if item.length_mm <= 0 or item.width_mm <= 0 or item.height_mm <= 0:
            raise ValueError(f"{cargo_id}: 长宽高必须为正数")
        if item.container_index is not None:
            try:
                indices.add(int(item.container_index))
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{cargo_id}: container_index 必须是整数") from exc
        out.append(item)
    if len(indices) > 1:
        raise ValueError("一次只能分析一个柜子的 placements；检测到多个 container_index")
    return out, (next(iter(indices)) if indices else None)


def _fingerprint(placements: list[PlacementBox], bounds: dict[str, Any]) -> str:
    payload = {
        "module_version": MODULE_VERSION,
        "bounds": {k: bounds[k] for k in (
            "length_microns", "width_microns", "height_microns", "height_limit_source")},
        "placements": [p.__dict__ for p in placements],
    }
    text = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _validate_boxes(
    boxes: list[_Box], bounds: dict[str, Any], budget: ResidualBudget
) -> tuple[list[dict[str, Any]], int, bool]:
    errors: list[dict[str, Any]] = []
    for box in boxes:
        if box.x < 0 or box.y < 0 or box.z < 0:
            errors.append(_issue("NEGATIVE_COORDINATE", "placement 坐标不能为负", cargo_id=box.cargo_id))
        if box.x1 > bounds["length_microns"]:
            errors.append(_issue("LENGTH_OVERFLOW", "placement 超出箱体长度", cargo_id=box.cargo_id))
        if box.y1 > bounds["width_microns"]:
            errors.append(_issue("WIDTH_OVERFLOW", "placement 超出箱体宽度", cargo_id=box.cargo_id))
        if box.z1 > bounds["height_microns"]:
            errors.append(_issue("HEIGHT_OVERFLOW", "placement 超出分析高度上限", cargo_id=box.cargo_id))
    if errors:
        return errors, 0, False

    ordered = sorted(boxes, key=lambda b: (b.x, b.y, b.z, b.cargo_id))
    active: list[_Box] = []
    checks = 0
    for box in ordered:
        active = [item for item in active if item.x1 > box.x]
        for other in active:
            checks += 1
            if checks > budget.max_overlap_checks:
                errors.append(_issue(
                    "BUDGET_OVERLAP_CHECKS_EXCEEDED",
                    "重叠校验对数超过预算，未执行空间统计",
                    limit=budget.max_overlap_checks, checks=checks))
                return errors, checks, True
            if (other.y < box.y1 and box.y < other.y1
                    and other.z < box.z1 and box.z < other.z1):
                errors.append(_issue(
                    "PLACEMENT_OVERLAP", "最终 placements 存在三维重叠，拒绝空间统计",
                    cargo_id=box.cargo_id, other_cargo_id=other.cargo_id))
        active.append(box)
    return errors, checks, False


def _build_occupancy(
    boxes: list[_Box], xs: list[int], ys: list[int], zs: list[int]
) -> tuple[set[tuple[int, int, int]], int]:
    xi = {value: i for i, value in enumerate(xs)}
    yi = {value: i for i, value in enumerate(ys)}
    zi = {value: i for i, value in enumerate(zs)}
    occupied: set[tuple[int, int, int]] = set()
    for box in boxes:
        for i in range(xi[box.x], xi[box.x1]):
            for j in range(yi[box.y], yi[box.y1]):
                for k in range(zi[box.z], zi[box.z1]):
                    occupied.add((i, j, k))
    return occupied, len(occupied)


def _overlap_1d(a0: int, a1: int, b0: int, b1: int) -> bool:
    return a0 < b1 and b0 < a1


def _adjacent_cargo_ids(
    partition: _Partition, boxes: list[_Box], budget: ResidualBudget, checks: int = 0
) -> tuple[tuple[str, ...], int, bool]:
    found: set[str] = set()
    truncated = False
    for box in boxes:
        checks += 1
        if checks > budget.max_adjacency_pairs:
            truncated = True
            break
        touches = (
            (box.x1 == partition.x and _overlap_1d(box.y, box.y1, partition.y, partition.y1)
             and _overlap_1d(box.z, box.z1, partition.z, partition.z1))
            or (partition.x1 == box.x and _overlap_1d(partition.y, partition.y1, box.y, box.y1)
                and _overlap_1d(partition.z, partition.z1, box.z, box.z1))
            or (box.y1 == partition.y and _overlap_1d(box.x, box.x1, partition.x, partition.x1)
                and _overlap_1d(box.z, box.z1, partition.z, partition.z1))
            or (partition.y1 == box.y and _overlap_1d(partition.x, partition.x1, box.x, box.x1)
                and _overlap_1d(partition.z, partition.z1, box.z, box.z1))
            or (box.z1 == partition.z and _overlap_1d(box.x, box.x1, partition.x, partition.x1)
                and _overlap_1d(box.y, box.y1, partition.y, partition.y1))
            or (partition.z1 == box.z and _overlap_1d(partition.x, partition.x1, box.x, box.x1)
                and _overlap_1d(partition.y, partition.y1, box.y, box.y1))
        )
        if touches:
            found.add(box.cargo_id)
    return tuple(sorted(found)), checks, truncated


def _boundary_faces(partition: _Partition, bounds: dict[str, Any]) -> tuple[str, ...]:
    faces: list[str] = []
    if partition.x == 0:
        faces.append("FRONT_X0")
    if partition.x1 == bounds["length_microns"]:
        faces.append("DOOR_X1")
    if partition.y == 0:
        faces.append("LEFT_Y0")
    if partition.y1 == bounds["width_microns"]:
        faces.append("RIGHT_Y1")
    if partition.z == 0:
        faces.append("FLOOR_Z0")
    if partition.z1 == bounds["height_microns"]:
        faces.append("ROOF_Z1")
    return tuple(faces)


def _partitions_disjoint(
    partitions: list[_Partition], budget: ResidualBudget
) -> tuple[bool, bool, int]:
    """Return ``(disjoint, budget_hit, checks)``.

    Budget exhaustion must stay distinguishable from a real overlap.  The
    caller turns a budget hit into a DEGRADED result, not into an incorrect
    ``PARTITION_OVERLAP`` geometry assertion.
    """

    ordered = sorted(partitions, key=lambda p: (p.x, p.y, p.z, p.partition_id))
    active: list[_Partition] = []
    checks = 0
    for current in ordered:
        active = [p for p in active if p.x1 > current.x]
        for other in active:
            checks += 1
            if checks > budget.max_overlap_checks:
                return True, True, checks
            if (_overlap_1d(other.x, other.x1, current.x, current.x1)
                    and _overlap_1d(other.y, other.y1, current.y, current.y1)
                    and _overlap_1d(other.z, other.z1, current.z, current.z1)):
                return False, False, checks
        active.append(current)
    return True, False, checks


def _partition_bbox_volume(partition: _Partition, xs: list[int], ys: list[int], zs: list[int]) -> int:
    return ((xs[partition.i1] - xs[partition.i0])
            * (ys[partition.j1] - ys[partition.j0])
            * (zs[partition.k1] - zs[partition.k0]))


def _face_key(axis: str, value: int) -> tuple[str, int]:
    return axis, value


def _envelope_contains(first: CandidateEnvelope, second: CandidateEnvelope) -> bool:
    return (
        first.x_mm <= second.x_mm
        and first.y_mm <= second.y_mm
        and first.z_mm <= second.z_mm
        and first.x_mm + first.length_mm >= second.x_mm + second.length_mm
        and first.y_mm + first.width_mm >= second.y_mm + second.width_mm
        and first.z_mm + first.height_mm >= second.z_mm + second.height_mm
    )


def deduplicate_candidate_envelopes(
    envelopes: Iterable[CandidateEnvelope],
) -> list[CandidateEnvelope]:
    """Drop fully contained envelopes; keep partial overlaps intentionally."""

    ordered = sorted(
        envelopes,
        key=lambda item: (-item.volume_m3, item.x_mm, item.y_mm, item.z_mm, item.envelope_id),
    )
    kept: list[CandidateEnvelope] = []
    for envelope in ordered:
        if any(_envelope_contains(other, envelope) for other in kept):
            continue
        kept.append(envelope)
    return kept


def _candidate_envelopes(
    partitions: list[_Partition],
    empty_cells: set[tuple[int, int, int]],
    xs: list[int],
    ys: list[int],
    zs: list[int],
    container_id: str,
    budget: ResidualBudget,
) -> tuple[list[CandidateEnvelope], bool, int]:
    """Generate reserved envelopes from face-adjacent partition pairs.

    A candidate envelope is accepted only when its full bounding box is empty.
    Partial overlaps between envelopes are preserved; only full containment is
    deduplicated.  No cargo is matched here and no placement is created.
    """

    min_faces: list[dict[tuple[str, int], list[_Partition]]] = [defaultdict(list) for _ in range(3)]
    max_faces: list[dict[tuple[str, int], list[_Partition]]] = [defaultdict(list) for _ in range(3)]
    for partition in partitions:
        for axis, low, high in ((0, partition.x, partition.x1),
                                (1, partition.y, partition.y1),
                                (2, partition.z, partition.z1)):
            min_faces[axis][_face_key("v", low)].append(partition)
            max_faces[axis][_face_key("v", high)].append(partition)

    raw: list[dict[str, Any]] = []
    seen_pairs: set[tuple[str, str]] = set()
    budget_hit = False
    scan_cells = 0
    for partition in partitions:
        for axis, low, high in ((0, partition.x, partition.x1),
                                (1, partition.y, partition.y1),
                                (2, partition.z, partition.z1)):
            for face, plane, opposite in (
                ("MIN", low, max_faces),
                ("MAX", high, min_faces),
            ):
                for other in opposite[axis].get(_face_key("v", plane), []):
                    if other.partition_id == partition.partition_id:
                        continue
                    pair = tuple(sorted((partition.partition_id, other.partition_id)))
                    if pair in seen_pairs:
                        continue
                    seen_pairs.add(pair)
                    if len(seen_pairs) > budget.max_candidate_pairs:
                        budget_hit = True
                        break
                    i0, i1 = sorted((partition.i0, other.i0))[0], max(partition.i1, other.i1)
                    j0, j1 = min(partition.j0, other.j0), max(partition.j1, other.j1)
                    k0, k1 = min(partition.k0, other.k0), max(partition.k1, other.k1)
                    fully_empty = True
                    for i in range(i0, i1):
                        for j in range(j0, j1):
                            for k in range(k0, k1):
                                scan_cells += 1
                                if scan_cells > budget.max_candidate_scan_cells:
                                    budget_hit = True
                                    fully_empty = False
                                    break
                                if (i, j, k) not in empty_cells:
                                    fully_empty = False
                                    break
                            if not fully_empty:
                                break
                        if not fully_empty:
                            break
                    if budget_hit:
                        break
                    if not fully_empty:
                        continue
                    x0, x1 = min(partition.x, other.x), max(partition.x1, other.x1)
                    y0, y1 = min(partition.y, other.y), max(partition.y1, other.y1)
                    z0, z1 = min(partition.z, other.z), max(partition.z1, other.z1)
                    volume = (x1 - x0) * (y1 - y0) * (z1 - z0)
                    raw.append({
                        "source_partition_ids": tuple(sorted(pair)),
                        "x": x0, "y": y0, "z": z0, "x1": x1, "y1": y1, "z1": z1,
                        "volume": volume,
                        "generation_rule": f"FACE_ADJACENT_{axis}_{face}",
                    })
                    if len(raw) >= max(budget.max_candidate_envelopes, 0):
                        budget_hit = True
                        break
                if budget_hit:
                    break
            if budget_hit:
                break
        if budget_hit:
            break

    raw.sort(key=lambda item: (-item["volume"], item["x"], item["y"], item["z"],
                               item["source_partition_ids"]))
    generated = [
        CandidateEnvelope(
            envelope_id=f"RAW{index:03d}",
            container_id=container_id,
            source_partition_ids=item["source_partition_ids"],
            x_mm=_mm(item["x"]), y_mm=_mm(item["y"]), z_mm=_mm(item["z"]),
            length_mm=_mm(item["x1"] - item["x"]),
            width_mm=_mm(item["y1"] - item["y"]),
            height_mm=_mm(item["z1"] - item["z"]),
            volume_m3=_m3(item["volume"]),
            generation_rule=item["generation_rule"],
        )
        for index, item in enumerate(raw, start=1)
    ]
    kept = deduplicate_candidate_envelopes(generated)
    envelopes = [
        CandidateEnvelope(
            **{**envelope.__dict__, "envelope_id": f"CE{index:03d}"}
        )
        for index, envelope in enumerate(kept, start=1)
    ]
    return envelopes, budget_hit, len(seen_pairs)


def analyze_residual_space(
    placements: Iterable[Any],
    container: Any,
    *,
    container_id: str = "C1",
    height_limit_mm: float | None = None,
    budget: ResidualBudget | Mapping[str, int] | None = None,
    envelope_search_mode: str = "adjacent_pairs",
    envelope_search_budget: EnvelopeSearchBudget | Mapping[str, int] | None = None,
) -> dict[str, Any]:
    """Analyse residual space from final placements only.

    Parameters
    ----------
    placements:
        Final placements from either packing system.  Only geometry is used.
    container:
        Container profile/object/dict exposing internal dimensions.
    height_limit_mm:
        Optional usable ceiling (for example door height for simple packing).
        When omitted the container internal height is used.
    budget:
        Optional deterministic limits; a plain mapping is accepted.
    envelope_search_mode:
        ``adjacent_pairs`` (default, Gate 2A behaviour) or ``maximal_boxes``
        (Gate 2B-1 cross-partition search).  The default path is byte-for-byte
        identical to Gate 2A; the new mode is opt-in and additive.
    envelope_search_budget:
        Independent limits for the maximal-box search.  Never shared with the
        volume-accounting ``budget``.
    """

    resolved_budget = budget if isinstance(budget, ResidualBudget) else ResidualBudget(
        **(dict(budget or {}))
    )
    limits = resolved_budget.to_dict()
    observed: dict[str, Any] = {"placements": 0}

    try:
        bounds = _normalise_container(container, height_limit_mm)
        parsed, container_index = _normalise_placements(placements)
    except (TypeError, ValueError) as exc:
        observed["placements"] = len(list(placements or []))
        return _empty_result(
            container_id=container_id,
            container={"error": str(exc)},
            fingerprint="",
            limits=limits,
            observed=observed,
            errors=[_issue("INVALID_GEOMETRY_INPUT", str(exc))],
            warnings=[],
        )

    observed["placements"] = len(parsed)
    observed["container_index"] = container_index
    fingerprint = _fingerprint(parsed, bounds)
    container_report = {
        key: value for key, value in bounds.items()
        if not key.endswith("_microns")
    }

    if envelope_search_mode not in ("adjacent_pairs", "maximal_boxes"):
        return _empty_result(
            container_id=container_id, container=container_report,
            fingerprint=fingerprint, limits=limits, observed=observed,
            errors=[_issue(
                "INVALID_ENVELOPE_SEARCH_MODE",
                "envelope_search_mode 必须是 adjacent_pairs 或 maximal_boxes",
                actual=envelope_search_mode)],
            warnings=[],
        )

    if len(parsed) > resolved_budget.max_placements:
        return _empty_result(
            container_id=container_id, container=container_report,
            fingerprint=fingerprint, limits=limits, observed=observed,
            errors=[_issue("BUDGET_PLACEMENTS_EXCEEDED", "placement 数量超过预算，未执行空间统计",
                           limit=resolved_budget.max_placements, actual=len(parsed))],
            warnings=[],
        )

    boxes = [_Box.from_microns(item) for item in parsed]
    errors, overlap_checks, overlap_budget_hit = _validate_boxes(boxes, bounds, resolved_budget)
    observed["overlap_checks"] = overlap_checks
    if errors or overlap_budget_hit:
        return _empty_result(
            container_id=container_id, container=container_report,
            fingerprint=fingerprint, limits=limits, observed=observed,
            errors=errors, warnings=[],
        )

    xs = sorted({0, bounds["length_microns"], *(box.x for box in boxes),
                 *(box.x1 for box in boxes)})
    ys = sorted({0, bounds["width_microns"], *(box.y for box in boxes),
                 *(box.y1 for box in boxes)})
    zs = sorted({0, bounds["height_microns"], *(box.z for box in boxes),
                 *(box.z1 for box in boxes)})
    observed.update({
        "boundary_points_x": len(xs),
        "boundary_points_y": len(ys),
        "boundary_points_z": len(zs),
    })
    boundary_errors: list[dict[str, Any]] = []
    for axis, count in (("x", len(xs)), ("y", len(ys)), ("z", len(zs))):
        if count > resolved_budget.max_boundary_points_per_axis:
            boundary_errors.append(_issue(
                "BUDGET_BOUNDARY_POINTS_EXCEEDED",
                f"{axis} 轴压缩边界点超过预算，未执行空间分割",
                axis=axis, limit=resolved_budget.max_boundary_points_per_axis, actual=count))
    if boundary_errors:
        return _empty_result(
            container_id=container_id, container=container_report,
            fingerprint=fingerprint, limits=limits, observed=observed,
            errors=boundary_errors, warnings=[],
        )

    cells = (len(xs) - 1) * (len(ys) - 1) * (len(zs) - 1)
    observed["compressed_cells"] = cells
    budget_errors: list[dict[str, Any]] = []
    if cells > resolved_budget.max_compressed_cells:
        budget_errors.append(_issue("BUDGET_COMPRESSED_CELLS_EXCEEDED",
                                    "压缩单元数超过预算，未执行空间分割",
                                    limit=resolved_budget.max_compressed_cells, actual=cells))
    if cells > resolved_budget.max_merge_cells:
        budget_errors.append(_issue("BUDGET_MERGE_CELLS_EXCEEDED",
                                    "空间合并单元数超过预算，未执行空间分割",
                                    limit=resolved_budget.max_merge_cells, actual=cells))
    if budget_errors:
        return _empty_result(
            container_id=container_id, container=container_report,
            fingerprint=fingerprint, limits=limits, observed=observed,
            errors=budget_errors, warnings=[],
        )

    occupied, occupied_cells = _build_occupancy(boxes, xs, ys, zs)
    observed["occupied_cells"] = occupied_cells
    empty_cells: set[tuple[int, int, int]] = set()
    for i in range(len(xs) - 1):
        for j in range(len(ys) - 1):
            for k in range(len(zs) - 1):
                if (i, j, k) not in occupied:
                    empty_cells.add((i, j, k))
    observed["empty_cells"] = len(empty_cells)
    if len(empty_cells) > resolved_budget.max_merge_cells:
        return _empty_result(
            container_id=container_id, container=container_report,
            fingerprint=fingerprint, limits=limits, observed=observed,
            errors=[_issue("BUDGET_EMPTY_CELLS_EXCEEDED",
                           "空单元数超过合并预算，未执行空间分割",
                           limit=resolved_budget.max_merge_cells, actual=len(empty_cells))],
            warnings=[],
        )

    merged = _merge_cells(empty_cells, xs, ys, zs)
    if len(merged) > resolved_budget.max_partitions:
        return _empty_result(
            container_id=container_id, container=container_report,
            fingerprint=fingerprint, limits=limits, observed=observed,
            errors=[_issue("BUDGET_PARTITIONS_EXCEEDED",
                           "空腔 Partition 数量超过预算，未返回结果",
                           limit=resolved_budget.max_partitions, actual=len(merged))],
            warnings=[],
        )

    partitions = [
        _Partition(
            partition_id=f"P{index:03d}",
            i0=i0, i1=i2 + 1, j0=j0, j1=j2 + 1, k0=k0, k1=k2 + 1,
            x=xs[i0], x1=xs[i2 + 1],
            y=ys[j0], y1=ys[j2 + 1],
            z=zs[k0], z1=zs[k2 + 1],
        )
        for index, (i0, i2, j0, j2, k0, k2) in enumerate(sorted(merged), start=1)
    ]
    covered_cells = sum(partition.cell_count for partition in partitions)
    if covered_cells != len(empty_cells):
        return _empty_result(
            container_id=container_id, container=container_report,
            fingerprint=fingerprint, limits=limits, observed=observed,
            errors=[_issue("PARTITION_COVERAGE_MISMATCH",
                           "Partition 单元覆盖数与空单元数不一致",
                           covered=covered_cells, expected=len(empty_cells))],
            warnings=[],
        )

    disjoint, partition_overlap_budget_hit, partition_checks = _partitions_disjoint(
        partitions, resolved_budget)
    observed["partition_overlap_checks"] = partition_checks
    if partition_overlap_budget_hit:
        return _empty_result(
            container_id=container_id, container=container_report,
            fingerprint=fingerprint, limits=limits, observed=observed,
            errors=[_issue(
                "BUDGET_PARTITION_OVERLAP_CHECKS_EXCEEDED",
                "Partition 不重叠校验对数超过预算，无法确认体积数据完整性",
                limit=resolved_budget.max_overlap_checks,
                checks=partition_checks,
                stage="PARTITION_DISJOINTNESS")],
            warnings=[],
        )
    if not disjoint:
        return _empty_result(
            container_id=container_id, container=container_report,
            fingerprint=fingerprint, limits=limits, observed=observed,
            errors=[_issue("PARTITION_OVERLAP", "Partition 之间存在重叠，拒绝返回体积数据")],
            warnings=[],
        )

    container_volume = (bounds["length_microns"] * bounds["width_microns"]
                        * bounds["height_microns"])
    occupied_volume = sum(box.volume_microns3 for box in boxes)
    partition_volume = sum(_partition_bbox_volume(p, xs, ys, zs) for p in partitions)
    if occupied_volume + partition_volume != container_volume:
        return _empty_result(
            container_id=container_id, container=container_report,
            fingerprint=fingerprint, limits=limits, observed=observed,
            errors=[_issue("VOLUME_CONSERVATION_FAILED",
                           "占用体积 + Partition 体积与容器体积不一致，拒绝返回体积数据",
                           occupied_m3=_m3(occupied_volume),
                           partition_m3=_m3(partition_volume),
                           container_m3=_m3(container_volume))],
            warnings=[],
        )

    warnings: list[dict[str, Any]] = []
    public_partitions: list[FreePartition] = []
    adjacency_truncated = False
    adjacency_checks = 0
    for partition in partitions:
        adjacent, adjacency_checks, truncated = _adjacent_cargo_ids(
            partition, boxes, resolved_budget, adjacency_checks
        )
        adjacency_truncated = adjacency_truncated or truncated
        public_partitions.append(FreePartition(
            partition_id=partition.partition_id,
            container_id=container_id,
            x_mm=_mm(partition.x), y_mm=_mm(partition.y), z_mm=_mm(partition.z),
            length_mm=_mm(partition.x1 - partition.x),
            width_mm=_mm(partition.y1 - partition.y),
            height_mm=_mm(partition.z1 - partition.z),
            volume_m3=_m3(_partition_bbox_volume(partition, xs, ys, zs)),
            adjacent_cargo_ids=adjacent,
            boundary_faces=_boundary_faces(partition, bounds),
        ))
    observed["adjacency_checks"] = adjacency_checks
    if adjacency_truncated:
        warnings.append(_issue(
            "BUDGET_ADJACENCY_TRUNCATED",
            "相邻货物扫描超过预算；空间体积完整，但部分空腔 adjacent_cargo_ids 可能不完整",
            limit=resolved_budget.max_adjacency_pairs,
            checks=adjacency_checks))

    candidate_search: dict[str, Any] | None = None
    if envelope_search_mode == "maximal_boxes":
        partition_cells: dict[tuple[int, int, int], str] = {}
        for partition in partitions:
            for i in range(partition.i0, partition.i1):
                for j in range(partition.j0, partition.j1):
                    for k in range(partition.k0, partition.k1):
                        partition_cells[(i, j, k)] = partition.partition_id

        candidate_search = search_maximal_empty_boxes(
            xs=xs, ys=ys, zs=zs, empty_cells=empty_cells,
            container_id=container_id, partition_cells=partition_cells,
            budget=envelope_search_budget,
        )
        envelopes = list(candidate_search["envelopes"])
        envelope_budget_hit = candidate_search["completeness"]["candidates_truncated"] or (
            candidate_search["completeness"]["budget_exhausted"]
        )
        envelope_pairs = None
        observed["candidate_search"] = candidate_search["budget"]["observed"]
        if candidate_search["stats"].budget_hit_codes:
            warnings.append(_issue(
                "BUDGET_MAXIMAL_ENVELOPE_SEARCH",
                "三维候选搜索达到独立预算；Partition 与体积完整，但候选结果非穷尽",
                status=candidate_search["stats"].status,
                codes=list(candidate_search["stats"].budget_hit_codes)))
    else:
        envelopes, envelope_budget_hit, envelope_pairs = _candidate_envelopes(
            partitions, empty_cells, xs, ys, zs, container_id, resolved_budget
        )
        if resolved_budget.max_candidate_envelopes <= 0:
            envelopes = []
            envelope_budget_hit = True
    observed["candidate_pairs_scanned"] = envelope_pairs
    observed["candidate_envelopes"] = len(envelopes)
    if envelope_budget_hit and envelope_search_mode == "adjacent_pairs":
        warnings.append(_issue(
            "BUDGET_CANDIDATE_ENVELOPES_TRUNCATED",
            "Candidate Envelope 生成达到预算；Partition 与体积完整，候选包络不完整"))

    if bounds["height_microns"] < bounds["internal_height_microns"]:
        excluded = (bounds["length_microns"] * bounds["width_microns"]
                    * (bounds["internal_height_microns"] - bounds["height_microns"]))
        warnings.append(_issue(
            "USABLE_HEIGHT_LIMIT_APPLIED",
            "分析高度上限低于箱体物料内高；上方空间未计入 Partition 体积",
            excluded_top_band_m3=_m3(excluded)))

    floor_area = bounds["length_microns"] * bounds["width_microns"]
    base_area = sum(
        (box.x1 - box.x) * (box.y1 - box.y) for box in boxes if box.z == 0
    )
    metrics = {
        "container_volume_m3": _m3(container_volume),
        "occupied_cargo_volume_m3": _m3(occupied_volume),
        "residual_volume_m3": _m3(partition_volume),
        "volume_utilization": round(occupied_volume / container_volume, 9) if container_volume else 0.0,
        "floor_utilization": round(base_area / floor_area, 9) if floor_area else 0.0,
        "partition_count": len(partitions),
        "largest_partition_volume_m3": max((p.volume_m3 for p in public_partitions), default=0.0),
        "largest_candidate_envelope_m3": max((e.volume_m3 for e in envelopes), default=0.0),
        "largest_continuous_empty_box_m3": max(
            [max((p.volume_m3 for p in public_partitions), default=0.0)]
            + [max((e.volume_m3 for e in envelopes), default=0.0)]
        ),
        "largest_continuous_basis": (
            "PARTITION_OR_GENERATED_ENVELOPE_PARTIAL"
            if envelope_budget_hit
            else ("PARTITION_OR_BOUNDED_MAXIMAL_ENVELOPE"
                  if envelope_search_mode == "maximal_boxes"
                  else "PARTITION_OR_GENERATED_ENVELOPE_WITHIN_GATE2A_RULES")
        ),
        "candidate_envelope_count": len(envelopes),
        "candidate_envelopes_included_in_residual_volume": False,
        "volume_conservation": {
            "occupied_m3": _m3(occupied_volume),
            "partitions_m3": _m3(partition_volume),
            "container_m3": _m3(container_volume),
            "exact_integer_match": True,
        },
    }

    result: dict[str, Any] = {
        "status": "OK",
        "module_version": MODULE_VERSION,
        "container_id": container_id,
        "coordinate_system": {
            **coordinates.describe_axis(),
            "coordinate_precision": "0.001 mm（仅用于坐标身份归一化，不是固定网格）",
            "grid_resolution_mm": None,
            "uses_fixed_grid": False,
        },
        "boundaries": container_report,
        "input_summary": {
            "placement_count": len(parsed),
            "input_fingerprint": fingerprint,
            "container_index": container_index,
        },
        "budget": {"limits": limits, "observed": observed},
        "metrics": metrics,
        "partitions": [p.to_dict() for p in public_partitions],
        "top_partitions": [
            p.to_dict() for p in sorted(
                public_partitions,
                key=lambda item: (-item.volume_m3, item.x_mm, item.y_mm, item.z_mm, item.partition_id),
            )[:10]
        ],
        "largest_partition": None if not public_partitions else sorted(
            public_partitions,
            key=lambda item: (-item.volume_m3, item.x_mm, item.y_mm, item.z_mm, item.partition_id),
        )[0].to_dict(),
        "candidate_envelopes": [c.to_dict() for c in envelopes],
        "errors": [],
        "warnings": warnings,
        "completeness": {
            "geometry_valid": True,
            "partition_complete": True,
            "partitions_are_disjoint": True,
            "partition_covers_all_empty_cells": True,
            "adjacency_complete": not adjacency_truncated,
            "candidate_envelopes_complete": not envelope_budget_hit,
            "recomputed_from_final_placements": True,
        },
    }
    if candidate_search is not None:
        result["candidate_search"] = {
            "module_version": candidate_search["module_version"],
            "stats": candidate_search["stats"].to_dict(),
            "budget": candidate_search["budget"],
            "completeness": candidate_search["completeness"],
        }
    return result
