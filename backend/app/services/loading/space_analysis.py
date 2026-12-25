"""Three-dimensional residual-space analysis for an already-decided layout.

The decomposition is deliberately read-only: it never moves cargo.  It builds
coordinate-compressed empty cells, merges them into disjoint rectangular
spaces and classifies each space by geometric usability.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

from . import coordinates


@dataclass
class FreeSpace:
    free_space_id: str
    container_id: str
    x_mm: float
    y_mm: float
    z_mm: float
    length_mm: float
    width_mm: float
    height_mm: float
    volume_m3: float
    accessibility: str
    loadability_class: str
    adjacent_cargo_cases: list[str]

    def to_dict(self) -> dict:
        return asdict(self)


def _occupied(x: float, y: float, z: float, boxes: list[dict]) -> bool:
    for b in boxes:
        if (b["x"] < x < b["x"] + b["length_mm"]
                and b["y"] < y < b["y"] + b["width_mm"]
                and b["z"] < z < b["z"] + b["height_mm"]):
            return True
    return False


def _merge_cells(empty: set[tuple[int, int, int]], xs: list[float],
                 ys: list[float], zs: list[float]) -> list[tuple[int, int, int, int, int, int]]:
    """Greedy disjoint cuboid merge over empty grid cells (no duplicate volume)."""
    remaining = set(empty)
    boxes: list[tuple[int, int, int, int, int, int]] = []
    for i, j, k in sorted(remaining):
        if (i, j, k) not in remaining:
            continue
        # grow x
        i2 = i
        while (i2 + 1, j, k) in remaining:
            i2 += 1
        # grow y for the full x span
        j2 = j
        while all((ii, j2 + 1, k) in remaining for ii in range(i, i2 + 1)):
            j2 += 1
        # grow z for the full x/y rectangle
        k2 = k
        while all((ii, jj, k2 + 1) in remaining
                  for ii in range(i, i2 + 1) for jj in range(j, j2 + 1)):
            k2 += 1
        for ii in range(i, i2 + 1):
            for jj in range(j, j2 + 1):
                for kk in range(k, k2 + 1):
                    remaining.discard((ii, jj, kk))
        boxes.append((i, i2, j, j2, k, k2))
    return boxes


def analyze_space(plan: dict, container: dict, container_id: str) -> dict:
    length = float(container["internal_length_mm"])
    width = float(container["internal_width_mm"])
    height = float(container["internal_height_mm"])
    placements = list((plan.get("solve") or {}).get("placements") or [])
    boxes = [{
        "cargo_id": str(p.get("cargo_id")), "x": float(p.get("x") or 0),
        "y": float(p.get("y") or 0), "z": float(p.get("z") or 0),
        "length_mm": float(p.get("length_mm") or 0),
        "width_mm": float(p.get("width_mm") or 0),
        "height_mm": float(p.get("height_mm") or 0),
    } for p in placements]
    # Coordinate compression: only boundaries that come from cargo/container.
    xs = sorted({0.0, length, *(b["x"] for b in boxes), *(b["x"] + b["length_mm"] for b in boxes)})
    ys = sorted({0.0, width, *(b["y"] for b in boxes), *(b["y"] + b["width_mm"] for b in boxes)})
    zs = sorted({0.0, height, *(b["z"] for b in boxes), *(b["z"] + b["height_mm"] for b in boxes)})
    xs = [x for x in xs if 0 <= x <= length]
    ys = [y for y in ys if 0 <= y <= width]
    zs = [z for z in zs if 0 <= z <= height]
    empty: set[tuple[int, int, int]] = set()
    for i in range(len(xs) - 1):
        for j in range(len(ys) - 1):
            for k in range(len(zs) - 1):
                cx = (xs[i] + xs[i + 1]) / 2
                cy = (ys[j] + ys[j + 1]) / 2
                cz = (zs[k] + zs[k + 1]) / 2
                if not _occupied(cx, cy, cz, boxes):
                    empty.add((i, j, k))
    merged = _merge_cells(empty, xs, ys, zs)
    spaces: list[FreeSpace] = []
    for idx, (i, i2, j, j2, k, k2) in enumerate(merged):
        x0, x1 = xs[i], xs[i2 + 1]
        y0, y1 = ys[j], ys[j2 + 1]
        z0, z1 = zs[k], zs[k2 + 1]
        volume = (x1 - x0) * (y1 - y0) * (z1 - z0) / 1e9
        if volume < 0.005:
            continue
        # A free space must be geometrically large enough for at least a small
        # carton; this is a geometric classification, not a promise to load.
        usable = (x1 - x0) >= 600 and (y1 - y0) >= 400 and (z1 - z0) >= 300
        # Direction comes from coordinates.py, the single statement of the
        # convention: x=0 is the container front, the doors are at x=L.  This
        # used to read ``x0 < 900``, which labelled the *front* of the box as
        # the door side and made every residual-space verdict backwards.
        door_gap = coordinates.door_distance_mm(length, x0, x1 - x0)
        near_door = (door_gap is not None
                     and door_gap <= coordinates.DEFAULT_ZONE_BAND_MM)
        accessibility = "DOOR_SIDE" if near_door else "INNER"
        loadability = "USABLE" if usable and near_door else (
            "CONDITIONAL" if usable else "UNUSABLE")
        touching = sorted({
            b["cargo_id"] for b in boxes
            if (x0 <= b["x"] + b["length_mm"] and x1 >= b["x"]
                and y0 <= b["y"] + b["width_mm"] and y1 >= b["y"]
                and z0 <= b["z"] + b["height_mm"] and z1 >= b["z"])
        })
        spaces.append(FreeSpace(
            free_space_id=f"{container_id}-FS{idx + 1:03d}", container_id=container_id,
            x_mm=round(x0, 3), y_mm=round(y0, 3), z_mm=round(z0, 3),
            length_mm=round(x1 - x0, 3), width_mm=round(y1 - y0, 3),
            height_mm=round(z1 - z0, 3), volume_m3=round(volume, 6),
            accessibility=accessibility, loadability_class=loadability,
            adjacent_cargo_cases=touching,
        ))
    spaces.sort(key=lambda s: s.volume_m3, reverse=True)
    cargo_volume = sum(b["length_mm"] * b["width_mm"] * b["height_mm"] for b in boxes) / 1e9
    internal_volume = length * width * height / 1e9
    max_height = max((b["z"] + b["height_mm"] for b in boxes), default=0.0)
    # Floor footprint is the union of z=0 cells, not the sum of carton areas
    # (overlapping footprints are impossible, but this makes the metric explicit).
    floor_area = length * width / 1e6
    used_floor = 0.0
    for i in range(len(xs) - 1):
        for j in range(len(ys) - 1):
            cx = (xs[i] + xs[i + 1]) / 2
            cy = (ys[j] + ys[j + 1]) / 2
            if any(b["z"] <= 1e-6 and b["x"] <= cx <= b["x"] + b["length_mm"]
                   and b["y"] <= cy <= b["y"] + b["width_mm"] for b in boxes):
                used_floor += (xs[i + 1] - xs[i]) * (ys[j + 1] - ys[j]) / 1e6
    return {
        "container_id": container_id,
        "metrics": {
            "container_internal_volume_m3": round(internal_volume, 6),
            "cargo_actual_volume_m3": round(cargo_volume, 6),
            "nominal_unused_volume_m3": round(internal_volume - cargo_volume, 6),
            "volume_utilization": round(cargo_volume / internal_volume * 100, 3) if internal_volume else 0,
            "floor_area_utilization": round(used_floor / floor_area * 100, 3) if floor_area else 0,
            "residual_floor_area_m2": round(floor_area - used_floor, 6),
            "maximum_stack_height_mm": round(max_height, 3),
            "top_clearance_mm": round(height - max_height, 3),
            "largest_continuous_free_m3": spaces[0].volume_m3 if spaces else 0,
        },
        "free_spaces": [s.to_dict() for s in spaces],
        # This is an arithmetic sum of disjoint regions, NOT a loadable volume.
        # Two 0.5 m3 gaps on opposite sides of a stack cannot hold one 1 m3 box.
        "free_space_total_m3": round(sum(s.volume_m3 for s in spaces), 6),
        "free_space_count": len(spaces),
        "estimate_basis": {
            "kind": "DISJOINT_2D_FLOOR_ESTIMATE",
            "free_space_total_is_loadable": False,
            "note": ("剩余空间按二维底面估计；free_space_total_m3 是互不相连空腔体积的"
                     "算术和，不代表可再装入货物的可用空间。"
                     "判断能否再装须逐个查看 free_spaces，并以 largest_continuous_free_m3 为上限。"),
            "largest_continuous_free_m3": spaces[0].volume_m3 if spaces else 0,
        },
        "classification": {
            "USABLE": sum(1 for s in spaces if s.loadability_class == "USABLE"),
            "CONDITIONAL": sum(1 for s in spaces if s.loadability_class == "CONDITIONAL"),
            "UNUSABLE": sum(1 for s in spaces if s.loadability_class == "UNUSABLE"),
        },
    }
