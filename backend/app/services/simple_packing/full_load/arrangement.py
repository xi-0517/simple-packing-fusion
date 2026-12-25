"""满载寻优的「逐件搭配 + 剩余连续空间」分析层。

只读消费 solve_full_load 的最终结果：坐标来自 Solver 实际落位，规则来自
**原客户档案**（例外预览也不会改写它）。本模块不重新求解、不修改 Placements，
只把已有事实整理成可追溯的搭配关系、例外清单与连续空余长方体数据。
"""

from __future__ import annotations

from collections import Counter, defaultdict
from typing import Any, Iterable

from .rules import cargo_name_of, is_p_sales


def _stack_chains(coords: list[dict]) -> tuple[dict[str, str], dict[str, list[str]], dict[str, int], dict[str, int]]:
    """由 support_below 推导根件、子件、整垛层数与件在垛中的位置。"""
    by_id = {str(c["cargo_id"]): c for c in coords}
    children: dict[str, list[str]] = defaultdict(list)
    for c in coords:
        for parent in c.get("support_below") or []:
            parent = str(parent)
            if parent in by_id:
                children[parent].append(str(c["cargo_id"]))

    roots: dict[str, str] = {}

    def root_of(cid: str) -> str:
        if cid in roots:
            return roots[cid]
        seen: set[str] = set()
        cur = cid
        parents = by_id[cur].get("support_below") or []
        while parents and str(parents[0]) in by_id and str(parents[0]) not in seen:
            seen.add(cur)
            cur = str(parents[0])
            parents = by_id[cur].get("support_below") or []
        result = cur
        for item in seen | {cid}:
            roots[item] = result
        return result

    stack_ids = {cid: f"STACK-{root_of(cid)}" for cid in by_id}
    positions: dict[str, int] = {}
    for cid, c in by_id.items():
        # tier 由 Solver 给出；同时用支撑链最大深度复核，避免字段缺失时误判。
        depth = 0
        cur = cid
        seen: set[str] = set()
        parents = c.get("support_below") or []
        while parents and str(parents[0]) in by_id and str(parents[0]) not in seen:
            seen.add(cur)
            cur = str(parents[0])
            depth += 1
            parents = by_id[cur].get("support_below") or []
        positions[cid] = max(int(c.get("tier") or 0), depth) + 1
    # exact/min/max 层数针对整垛，底件与上层件都必须用同一个整垛层数判断。
    stack_layers: dict[str, int] = {}
    for cid, position in positions.items():
        key = stack_ids[cid]
        stack_layers[key] = max(stack_layers.get(key, 0), position)
    layers = {cid: stack_layers[stack_ids[cid]] for cid in by_id}
    return stack_ids, dict(children), layers, positions


def build_full_arrangement(result: dict, cargos: Iterable[Any],
                           profile: dict | None = None) -> dict:
    """逐件搭配、同箱同名统计与原规则下的例外清单。"""
    strict_constraints = ((result.get("combos") or {}).get("constraints") or {})
    groups = ((result.get("combos") or {}).get("groups") or [])
    group_of: dict[str, str] = {}
    for group in groups:
        gid = group.get("stack_group_id")
        for member in group.get("members") or []:
            group_of[str(member.get("cargo_id"))] = str(gid)

    cargo_list = list(cargos)
    name_of = {c.cargo_id: cargo_name_of(c) for c in cargo_list}
    color_of = {c.cargo_id: c.color_group for c in cargo_list}
    source_of = {c.cargo_id: c.source_ref for c in cargo_list}
    category_of = {c.cargo_id: c.category for c in cargo_list}
    raw_remarks = {c.cargo_id: (c.source_ref or {}).get("raw_remarks") or c.remarks
                   for c in cargo_list}
    objective_text = str((profile or {}).get("objectives") or "")
    require_same_color = "same_color_same_container" in objective_text

    items: list[dict] = []
    exceptions: list[dict] = []
    per_bin: list[dict] = []
    name_bins: dict[str, set[int]] = defaultdict(set)
    name_in_bin: dict[tuple[int, str], int] = Counter()

    def add_exception(cid: str, code: str, message: str, slot: int, severity: str) -> None:
        exceptions.append({
            "code": code, "cargo_id": cid, "cargo_name": name_of.get(cid, cid),
            "slot": slot, "severity": severity, "message": message,
            "source_ref": source_of.get(cid),
        })

    for bin_result in (result.get("result") or {}).get("per_bin") or []:
        slot = int(bin_result.get("slot") or 0)
        coords = bin_result.get("coords") or []
        stack_ids, children, layers, positions = _stack_chains(coords)
        color_count = Counter(str(color_of.get(c["cargo_id"]) or "NONE") for c in coords)
        mixed_color = require_same_color and len(color_count) > 1
        for c in coords:
            cid = str(c["cargo_id"])
            name = name_of.get(cid, cid)
            name_bins[name].add(slot)
            name_in_bin[(slot, name)] += 1
            parents = [str(x) for x in (c.get("support_below") or [])]
            kids = [str(x) for x in children.get(cid) or []]
            item_codes: list[str] = []
            con = strict_constraints.get(cid) or {}
            exact = con.get("exact_layers")
            minimum = con.get("min_layers")
            maximum = con.get("max_layers")
            actual_layers = layers.get(cid, 1)
            layer_ok = True
            if exact is not None:
                layer_ok = int(exact) == actual_layers
            else:
                if minimum is not None:
                    layer_ok = layer_ok and actual_layers >= int(minimum)
                if maximum is not None:
                    layer_ok = layer_ok and actual_layers <= int(maximum)
            if not layer_ok:
                if is_p_sales(raw_remarks.get(cid)):
                    item_codes.append("P_SALES_LAYER_REQUIREMENT_VIOLATED")
                else:
                    item_codes.append("CUSTOMER_LAYER_RULE_VIOLATED")
                add_exception(
                    cid, item_codes[-1],
                    f"实际垛层 {actual_layers}，原规则 exact={exact} min={minimum} max={maximum}",
                    slot, "customer_rule")
            allowed = set(con.get("allowed_with") or [])
            own_cat = category_of.get(cid) or con.get("category") or "UNKNOWN"
            for neighbour in parents + kids:
                other_cat = category_of.get(neighbour) or "UNKNOWN"
                if other_cat != own_cat and other_cat not in allowed and own_cat not in set(
                        (strict_constraints.get(neighbour) or {}).get("allowed_with") or []):
                    item_codes.append("STACK_INCOMPATIBLE")
                    add_exception(
                        cid, "STACK_INCOMPATIBLE",
                        f"与 {neighbour}（{other_cat}）同垛，原规则 allowed_with={sorted(allowed)}",
                        slot, "customer_rule")
                    break
            if mixed_color:
                item_codes.append("COLOR_MIXED_IN_CONTAINER")
                add_exception(
                    cid, "COLOR_MIXED_IN_CONTAINER",
                    "同柜存在多种颜色分组，与 same_color_same_container 目标不符",
                    slot, "objective")
            same_name_here = [
                other for other in coords
                if str(other["cargo_id"]) != cid
                and name_of.get(str(other["cargo_id"]), str(other["cargo_id"])) == name
            ]
            stacked_same_name = any(
                name_of.get(p, p) == name for p in parents + kids)
            if len(same_name_here) >= 2 and not stacked_same_name:
                item_codes.append("SAME_NAME_NOT_STACKED")
                add_exception(
                    cid, "SAME_NAME_NOT_STACKED",
                    f"本柜有 {len(same_name_here) + 1} 件同名货，但该件未与同名货同垛",
                    slot, "preference")
            items.append({
                "slot": slot,
                "cargo_id": cid,
                "cargo_name": name,
                "color_group": color_of.get(cid),
                "category": own_cat,
                "stack_group_id": group_of.get(cid),
                "stack_id": stack_ids.get(cid),
                "stack_layers": actual_layers,
                "position_in_stack": positions.get(cid),
                "tier": c.get("tier"),
                "x": c.get("x"), "y": c.get("y"), "z": c.get("z"),
                "length_mm": c.get("length_mm"), "width_mm": c.get("width_mm"),
                "height_mm": c.get("height_mm"), "rotated": bool(c.get("rotated")),
                "support_below": parents,
                "supports_above": kids,
                "same_name_in_bin": len(same_name_here) + 1,
                "stacked_with_same_name": stacked_same_name,
                "rule_ids": (strict_constraints.get(cid) or {}).get("rule_ids") or [],
                "exception_codes": sorted(set(item_codes)),
                "source_ref": source_of.get(cid),
            })
        per_bin.append({
            "slot": slot,
            "placed": len(coords),
            "color_groups": dict(color_count),
            "mixed_color": mixed_color,
            "stack_count": len({stack_ids[str(c["cargo_id"])] for c in coords}),
            "same_name_groups": {
                n: cnt for (s, n), cnt in name_in_bin.items() if s == slot and cnt > 1
            },
        })

    split_names = sorted(n for n, bins in name_bins.items() if len(bins) > 1)
    for name in split_names:
        ids = [cid for cid, n in name_of.items() if n == name]
        for cid in ids:
            add_exception(
                cid, "SAME_NAME_SPLIT_ACROSS_CONTAINERS",
                f"品名「{name}」分布在 {len(name_bins[name])} 个柜位："
                f"{sorted(name_bins[name])}",
                sorted(name_bins[name])[0], "preference")

    summary = {
        "placed_items": len(items),
        "items_with_exceptions": len({e["cargo_id"] for e in exceptions}),
        "exception_count": len(exceptions),
        "stack_count": sum(b["stack_count"] for b in per_bin),
        "same_name_stacked_items": sum(1 for i in items if i["stacked_with_same_name"]),
        "split_name_count": len(split_names),
        "split_names": split_names[:30],
    }
    return {"items": items, "exceptions": exceptions, "per_bin": per_bin, "summary": summary}


def analyze_container_space(result: dict, codes: list[str] | None = None,
                            slots: list[dict] | None = None,
                            *,
                            cargos: Iterable[Any] = (),
                            max_envelopes: int = 8) -> dict:
    """从最终落位重算每柜体积利用率与最大连续空余长方体（不求和、不承诺可装）。"""
    from app.services.loading.container_specs import apply_overrides, get_profile
    from app.services.residual3d import analyze_residual_space

    codes = codes or (result.get("request") or {}).get("container_codes") or []
    cargo_map = {c.cargo_id: c for c in cargos}
    unplaced_by_slot: dict[int, list[dict]] = defaultdict(list)
    for b in (result.get("result") or {}).get("per_bin") or []:
        for cid in b.get("unplaced") or []:
            c = cargo_map.get(str(cid))
            if c is not None:
                unplaced_by_slot[int(b.get("slot") or 0)].append({
                    "cargo_id": c.cargo_id,
                    "length_mm": c.length_mm, "width_mm": c.width_mm,
                    "height_mm": c.height_mm,
                    "can_rotate_90": c.can_rotate,
                    "source_ref": c.source_ref,
                })
    per_bin: list[dict] = []
    totals = {
        "container_volume_m3": 0.0, "occupied_cargo_volume_m3": 0.0,
        "residual_volume_m3": 0.0, "volume_utilization": None,
    }
    for bin_result in (result.get("result") or {}).get("per_bin") or []:
        slot = int(bin_result.get("slot") or 0)
        code = codes[slot] if slot < len(codes) else "20GP"
        try:
            spec = apply_overrides(get_profile(str(code)),
                                   (slots or [{}])[slot].get("overrides") if slots
                                   and slot < len(slots) and isinstance(slots[slot], dict)
                                   else None)
            height_limit = getattr(spec, "door_height_mm", None) or getattr(
                spec, "internal_height_mm", None)
            analysis = analyze_residual_space(
                bin_result.get("coords") or [], spec,
                container_id=f"C{slot + 1}",
                height_limit_mm=height_limit,
                envelope_search_mode="maximal_boxes",
                envelope_search_budget={
                    "max_search_nodes": 400_000,
                    "max_candidate_envelopes": 4_000,
                    "max_containment_checks": 400_000,
                    "max_candidate_scan_cells": 1_000_000,
                },
            )
            metrics = dict(analysis.get("metrics") or {})
            envelopes = [
                (e.to_dict() if hasattr(e, "to_dict") else dict(e))
                for e in (analysis.get("candidate_envelopes") or [])
            ]
            unplaced_fit: list[dict] = []
            if unplaced_by_slot.get(slot):
                from app.services.residual3d import match_cargo_to_envelopes
                fit = match_cargo_to_envelopes(
                    unplaced_by_slot[slot], envelopes,
                    bin_result.get("coords") or [], container=spec,
                )
                for row in fit.get("per_cargo") or []:
                    unplaced_fit.append({
                        "cargo_id": row.get("cargo_id"),
                        "source_ref": row.get("source_ref"),
                        "matched_envelope_count": row.get("matched_envelope_count"),
                        "best": row.get("best"),
                        "rejection_reasons": row.get("rejection_reasons") or [],
                        "status": "GEOMETRIC_TRIAL_ONLY",
                    })
            entry = {
                "slot": slot,
                "container_code": code,
                "container_dimensions_mm": {
                    "internal_length_mm": getattr(spec, "internal_length_mm", None),
                    "internal_width_mm": getattr(spec, "internal_width_mm", None),
                    "internal_height_mm": getattr(spec, "internal_height_mm", None),
                    "door_height_mm": getattr(spec, "door_height_mm", None),
                    "height_limit_mm": height_limit,
                },
                "metrics": metrics,
                "continuous_empty_boxes": envelopes[:max_envelopes],
                "envelope_count": len(envelopes),
                "unplaced_geometric_fit": unplaced_fit,
                "candidate_search": analysis.get("candidate_search") or {},
                "completeness": analysis.get("completeness") or {},
                "errors": analysis.get("errors") or [],
            }
        except (KeyError, ValueError, TypeError, OverflowError) as exc:
            entry = {
                "slot": slot, "container_code": code,
                "metrics": {}, "continuous_empty_boxes": [],
                "errors": [f"剩余空间分析失败：{type(exc).__name__}: {exc}"],
                "completeness": {"recomputed_from_final_placements": False},
            }
        per_bin.append(entry)
        metrics = entry.get("metrics") or {}
        totals["container_volume_m3"] += float(metrics.get("container_volume_m3") or 0)
        totals["occupied_cargo_volume_m3"] += float(metrics.get("occupied_cargo_volume_m3") or 0)
        totals["residual_volume_m3"] += float(metrics.get("residual_volume_m3") or 0)
    if totals["container_volume_m3"] > 0:
        totals["volume_utilization"] = round(
            totals["occupied_cargo_volume_m3"] / totals["container_volume_m3"], 6)
    for key in ("container_volume_m3", "occupied_cargo_volume_m3", "residual_volume_m3"):
        totals[key] = round(totals[key], 6)
    largest = [b for e in per_bin for b in e.get("continuous_empty_boxes") or []]
    largest.sort(key=lambda b: float(b.get("volume_m3") or 0), reverse=True)
    return {
        "per_bin": per_bin, "totals": totals,
        "largest_continuous_empty_box": largest[0] if largest else None,
        "note": (
            "连续空余长方体来自最终落位的重算；多个候选可部分重叠，"
            "不得相加，也不保证能放入任意指定货物。"),
    }
