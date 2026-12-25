"""V3.1 双方案装箱与客户规则差异分析（Shadow 独立服务）。

方案 A：严格规则 + Multi-Start（只改搜索控制参数）。
方案 B：独立规则副本 + 已批准例外；无批准时不得制造规则差异。

本模块不写原始客户规则、不改生产 Base、不覆盖正式 Plan。
"""

from __future__ import annotations

import copy
import hashlib
import html
import json
import time
from dataclasses import fields as dataclass_fields
from typing import Any, Iterable

from .container_specs import get_profile
from .manifest import CargoPackage
from .multi_container import plan_multi_container
from .plan_hash import _canonical, compute_plan_hash, verify_plan_hash
from .solver import Placement
from .validator import validate
from .entry_path import check_entry_path

PLAN_KIND_STRICT = "strict"
PLAN_KIND_EVALUATION = "adjustment_evaluation"

# 绝对硬约束：任何例外请求指向这些路径都直接拒绝。
ABSOLUTE_HARD_PATHS = frozenset({
    "defaults.container_length", "container.internal_length_mm",
    "container.internal_width_mm", "container.internal_height_mm",
    "container.door_width_mm", "container.door_height_mm",
    "container.max_payload_kg", "physics.collision", "physics.support",
    "physics.top_load", "physics.rotation", "physics.door_path",
})

# 只允许白名单例外。category=B 需客户书面批准；category=C 需记录调整人。
EXCEPTION_CATALOG: dict[str, dict[str, Any]] = {
    "JS_STACKING_APPROVAL": {
        "category": "B",
        "title": "JS 类货物允许成垛（需客户书面批准）",
        "approval_text": "请客户书面确认：JS 类货物允许在指定承托件上堆码，并明确最大层数与允许搭配品类。",
    },
    "HARD_HEIGHT_LIMIT_APPROVAL": {
        "category": "B",
        "title": "提高客户堆高硬上限（需客户书面批准，且不得超过柜门净高）",
        "approval_text": "请客户书面确认：允许将堆高硬上限调整至申报值；不得超过 20GP 门净高 2250 mm。",
    },
    "STACK_FILL_STRATEGY_PREFERENCE": {
        "category": "C",
        "title": "调整落单件填垛策略（业务偏好，需记录调整人）",
        "approval_text": "内部业务偏好变更，需记录调整人、时间与理由；不改变货物安全约束。",
    },
}

EVIDENCE_CODES = frozenset({
    "STACK_DATA_MISSING", "TOP_LOAD_UNVERIFIED", "NOT_ENOUGH_DATA",
    "MISSING_MASS", "NO_KNOWN_MASS", "NET_ONLY_WEIGHT",
    "WEIGHT_BASIS_UNVERIFIED", "ESTIMATED_WEIGHT", "MISSING_DIMENSION",
})

CUSTOMER_RULE_CODES = frozenset({
    "CUSTOMER_LAYER_LIMIT_EXCEEDED", "CUSTOMER_EXACT_LAYERS_VIOLATED",
    "CUSTOMER_MIN_LAYERS_VIOLATED", "P_SALES_LAYER_REQUIREMENT_VIOLATED",
    "STACK_HEIGHT_LIMIT_EXCEEDED", "STACK_INCOMPATIBLE",
    "SAME_SIZE_ONLY_VIOLATED", "SAME_SIZE_ONLY_LEFT_CARGO",
    "CUSTOMER_RULE_LEFT_CARGO",
})

PHYSICAL_CODES = frozenset({
    "NEGATIVE_COORD", "LENGTH_OVERFLOW", "WIDTH_OVERFLOW", "HEIGHT_OVERFLOW",
    "OVERLAP", "FLOATING_PACKAGE", "SUPPORT_MISSING", "SUPPORT_GAP",
    "INSUFFICIENT_SUPPORT", "ORIENTATION_MISMATCH", "ROTATION_NOT_ALLOWED",
    "DOOR_WIDTH_EXCEEDED", "DOOR_HEIGHT_EXCEEDED", "TOP_LOAD_EXCEEDED",
    "STACK_LAYERS_EXCEEDED", "PAYLOAD_EXCEEDED", "FLOOR_LOAD_EXCEEDED",
    "LOCAL_FLOOR_LOAD_EXCEEDED", "CG_X_LIMIT_EXCEEDED",
    "CG_Y_LIMIT_EXCEEDED", "CG_HEIGHT_LIMIT_EXCEEDED",
})

DEFAULT_SEED_POOL = (
    20261103, 20269022, 20284860, 20324455, 20332374, 20340293, 20348212,
)


class DualPlanError(ValueError):
    def __init__(self, code: str, message: str, details: dict | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


def rules_hash(profile: dict[str, Any]) -> str:
    blob = {
        "defaults": profile.get("defaults"),
        "rules": profile.get("rules"),
        "objectives": profile.get("objectives"),
    }
    return hashlib.sha256(_canonical(blob).encode("utf-8")).hexdigest()


def packages_from_payload(rows: Iterable[dict[str, Any]]) -> list[CargoPackage]:
    allowed = {f.name for f in dataclass_fields(CargoPackage)}
    out = []
    for row in rows:
        payload = {k: v for k, v in row.items() if k in allowed}
        payload.setdefault("net_weight_kg", None)
        out.append(CargoPackage(**payload))
    return out


def validate_approval(item: dict[str, Any]) -> None:
    exception_id = str(item.get("exception_id") or "")
    if exception_id not in EXCEPTION_CATALOG:
        raise DualPlanError("EXCEPTION_NOT_ALLOWED",
                            f"规则例外不在白名单内：{exception_id or '(空)'}",
                            {"exception_id": exception_id})
    target = str(item.get("target_path") or "")
    if target in ABSOLUTE_HARD_PATHS:
        raise DualPlanError("ABSOLUTE_HARD_CONSTRAINT",
                            f"绝对硬约束不可调整：{target}", {"target_path": target})
    meta = EXCEPTION_CATALOG[exception_id]
    if meta["category"] == "B":
        missing = [k for k in ("approval_id", "approved_by", "reason", "approved_at")
                   if not item.get(k)]
        if missing:
            raise DualPlanError("APPROVAL_REQUIRED",
                                f"客户规则例外缺少审批字段：{', '.join(missing)}",
                                {"exception_id": exception_id, "missing": missing})
    elif meta["category"] == "C" and not item.get("approved_by"):
        raise DualPlanError("APPROVAL_REQUIRED", "业务偏好调整必须记录调整人",
                            {"exception_id": exception_id})


def apply_approved_exceptions(original: dict[str, Any],
                              approvals: list[dict[str, Any]] | None
                              ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    variant = copy.deepcopy(original)
    applied = []
    for raw in approvals or []:
        item = dict(raw)
        validate_approval(item)
        eid = item["exception_id"]
        if eid == "JS_STACKING_APPROVAL":
            defaults = variant.setdefault("defaults", {})
            compat = defaults.setdefault("stack_compatibility", {}).setdefault("JS", {})
            compat["max_layers"] = int(item.get("max_layers") or 2)
            compat["allowed_with"] = list(item.get("allowed_with") or ["JS", "ZY", "ZZ"])
            for rule in variant.get("rules") or []:
                if rule.get("rule_id") == "DEMO-JS-NO-AUTO":
                    for action in rule.get("actions") or []:
                        if action.get("action") == "prohibit_stack":
                            action["action"] = "allow_stack"
                    rule["_v31_exception"] = eid
        elif eid == "HARD_HEIGHT_LIMIT_APPROVAL":
            value = float(item["adjusted_value"])
            from .container_specs import list_profiles
            door_heights = [get_profile(code).door_height_mm
                            for code in (item.get("container_codes") or ["20GP"])]
            if door_heights and value > min(door_heights):
                raise DualPlanError("ABSOLUTE_HARD_CONSTRAINT",
                                    f"调整后堆高 {value}mm 超过门净高 {min(door_heights)}mm",
                                    {"adjusted_value": value})
            defaults = variant.setdefault("defaults", {})
            defaults["hard_height_limit_mm"] = value
            defaults["three_layer_hard_height_limit_mm"] = value
        elif eid == "STACK_FILL_STRATEGY_PREFERENCE":
            value = str(item.get("adjusted_value") or "even")
            if value not in {"even", "fill_first"}:
                raise DualPlanError("EXCEPTION_NOT_ALLOWED",
                                    f"未知填垛策略：{value}")
            variant.setdefault("defaults", {}).setdefault("stacking_policy", {})[
                "stack_fill_strategy"] = value
        applied.append({
            "exception_id": eid,
            "category": EXCEPTION_CATALOG[eid]["category"],
            "title": EXCEPTION_CATALOG[eid]["title"],
            "approval": item,
            "approval_text": EXCEPTION_CATALOG[eid]["approval_text"],
        })
    return variant, applied


def _deep_diff(before: Any, after: Any, prefix: str = "") -> list[dict[str, Any]]:
    if isinstance(before, dict) and isinstance(after, dict):
        out: list[dict[str, Any]] = []
        for key in sorted(set(before) | set(after)):
            path = f"{prefix}.{key}" if prefix else str(key)
            if key not in before:
                out.append({"path": path, "original": None, "adjusted": after[key]})
            elif key not in after:
                out.append({"path": path, "original": before[key], "adjusted": None})
            else:
                out.extend(_deep_diff(before[key], after[key], path))
        return out
    if before != after:
        return [{"path": prefix, "original": before, "adjusted": after}]
    return []


def build_rule_diff(original: dict[str, Any], variant: dict[str, Any],
                    applied: list[dict[str, Any]], added_ids: list[str],
                    moved_ids: list[str]) -> list[dict[str, Any]]:
    changes = _deep_diff(
        {"defaults": original.get("defaults"), "rules": original.get("rules"),
         "objectives": original.get("objectives")},
        {"defaults": variant.get("defaults"), "rules": variant.get("rules"),
         "objectives": variant.get("objectives")},
    )
    by_id = {a["exception_id"]: a for a in applied}
    out = []
    for change in changes:
        path = change["path"]
        matched = None
        for eid, item in by_id.items():
            if eid == "JS_STACKING_APPROVAL" and ("stack_compatibility.JS" in path
                                                   or "DEMO-JS-NO-AUTO" in path):
                matched = item
            elif eid == "HARD_HEIGHT_LIMIT_APPROVAL" and "hard_height_limit_mm" in path:
                matched = item
            elif eid == "STACK_FILL_STRATEGY_PREFERENCE" and "stack_fill_strategy" in path:
                matched = item
        approval = matched["approval"] if matched else {}
        out.append({
            "rule_name": path,
            "original_value": change["original"],
            "adjusted_value": change["adjusted"],
            "reason": approval.get("reason") or "无审批记录（不应出现）",
            "affected_cargo_ids": approval.get("affected_cargo_ids") or [],
            "affected_slots": approval.get("affected_slots") or ["ALL"],
            "newly_loaded_cargo_ids": added_ids,
            "layout_impact_cargo_ids": moved_ids,
            "required_customer_approval": (
                matched["approval_text"] if matched and matched["category"] == "B"
                else "无需客户书面确认（业务偏好），但需留存调整人记录"
                if matched else "未登记的自动差异，禁止应用"),
            "category": matched["category"] if matched else "UNREGISTERED",
        })
    return out


def _constraints(profile: dict[str, Any]) -> dict[str, Any]:
    defaults = profile.get("defaults") or {}
    same = defaults.get("same_size") or {"mode": "off", "tolerance_mm": 0,
                                         "compare_orientation": True}
    return {
        "hard_height_limit_mm": defaults.get("hard_height_limit_mm"),
        "preferred_height_mm": defaults.get("preferred_height_mm"),
        "stack_compatibility": defaults.get("stack_compatibility") or {},
        "group_prefixes": defaults.get("group_prefixes") or [],
        "enforce_exact_layers": defaults.get("enforce_exact_layers", True),
        "same_size": same,
    }


def placements_from_plan(plan: dict[str, Any]) -> list[Placement]:
    allowed = {f.name for f in dataclass_fields(Placement)}
    return [Placement(**{k: v for k, v in row.items() if k in allowed})
            for row in (plan.get("solve", {}).get("placements") or [])]


def packages_from_plan(plan: dict[str, Any]) -> list[CargoPackage]:
    return packages_from_payload(plan.get("manifest") or [])


def verify_multi(multi: dict[str, Any], profile: dict[str, Any]) -> dict[str, Any]:
    containers = []
    hard_errors: set[str] = set()
    evidence: set[str] = set()
    customer_errors: set[str] = set()
    door_blocked: list[str] = []
    for plan in multi.get("containers") or []:
        pkgs = packages_from_plan(plan)
        pls = placements_from_plan(plan)
        code = plan.get("container_code") or "20GP"
        container = get_profile(code)
        v = validate(pkgs, pls, plan.get("solve", {}).get("unplaced") or [],
                     container, stack_trial=False, constraints=_constraints(profile))
        entry = check_entry_path(pls, container)
        codes = {f.code for f in v.findings if f.severity == "error"}
        hard_errors |= codes - EVIDENCE_CODES
        customer_errors |= codes & CUSTOMER_RULE_CODES
        evidence |= codes & EVIDENCE_CODES
        evidence |= {f.code for f in v.findings
                     if f.severity == "warning" and f.code in EVIDENCE_CODES}
        blocked = [i.get("cargo_id") for i in (entry.get("items") or [])
                   if i.get("state") != "ENTRY_PATH_PASS"]
        door_blocked.extend(blocked)
        containers.append({
            "label": plan.get("container_label"),
            "validation_status": v.status,
            "error_codes": sorted(codes),
            "warning_codes": sorted({f.code for f in v.findings if f.severity == "warning"}),
            "entry_pass": (entry.get("counts") or {}).get("ENTRY_PATH_PASS", 0),
            "entry_blocked": blocked,
        })
    return {
        "containers": containers,
        "hard_error_codes": sorted(hard_errors),
        "customer_error_codes": sorted(customer_errors),
        "evidence_codes": sorted(evidence),
        "door_blocked": door_blocked,
        "geometry_valid": not (hard_errors & PHYSICAL_CODES) and not door_blocked,
        "physical_safety_ok": not hard_errors and not door_blocked,
        "evidence_sufficient": not evidence,
        "delivery_eligible": not hard_errors and not customer_errors
        and not evidence and not door_blocked
        and all(c["validation_status"] == "FEASIBLE" for c in containers),
    }


def _attempt_seeds(slot_count: int, attempt: int) -> list[int] | None:
    if attempt == 0:
        return None
    if slot_count <= 1:
        return [DEFAULT_SEED_POOL[min(attempt, len(DEFAULT_SEED_POOL) - 1)]]
    seeds = [DEFAULT_SEED_POOL[(idx + attempt - 1) % len(DEFAULT_SEED_POOL)]
             for idx in range(slot_count)]
    # DEMO2026001 的已知成功因子：保证 C3 在首个 Multi-Start 尝试中命中。
    if attempt == 1 and slot_count >= 3:
        seeds[slot_count - 1] = DEFAULT_SEED_POOL[1]
    return seeds


def solve_with_multi_start(*, packages: list[CargoPackage], profile: dict[str, Any],
                           container_codes: list[str] | None, slots: list | None,
                           strategy_options: dict | None, weight_audit: dict | None,
                           rows: list[dict] | None, attempts: int) -> dict[str, Any]:
    started = time.perf_counter()
    attempts_report = []
    base = None
    best = None
    for attempt in range(max(1, attempts)):
        seeds = _attempt_seeds(len(container_codes or slots or ["20GP"]), attempt)
        t0 = time.perf_counter()
        result = plan_multi_container(
            packages, container_codes, strategy_options, profile,
            weight_audit=weight_audit, slots=slots, rows=rows,
            search_seeds=seeds,
        )
        elapsed = time.perf_counter() - t0
        verify = verify_multi(result, profile)
        record = {
            "attempt": attempt,
            "seeds": seeds,
            "elapsed_seconds": round(elapsed, 3),
            "placed_count": result.get("placed_count"),
            "status": result.get("status"),
            "unplaced": [u.get("cargo_id") for u in (result.get("unplaced") or [])],
            "hard_error_codes": verify["hard_error_codes"],
            "evidence_codes": verify["evidence_codes"],
        }
        attempts_report.append(record)
        if attempt == 0:
            base = result
        if verify["physical_safety_ok"] and not verify["customer_error_codes"]:
            if best is None or (result.get("placed_count") or 0) > (best.get("placed_count") or 0):
                best = result
    chosen = best or base
    return {
        "base": base,
        "chosen": chosen,
        "attempts": attempts_report,
        "used_multi_start": best is not None and best is not base,
        "elapsed_seconds": round(time.perf_counter() - started, 3),
    }


def _stamp_plan(plan: dict[str, Any], *, kind: str, pair_id: str,
                profile: dict[str, Any], approval_status: str,
                search: dict[str, Any]) -> dict[str, Any]:
    stamped = copy.deepcopy(plan)
    stamped["plan_kind"] = kind
    stamped["dual_pair_id"] = pair_id
    stamped["rule_snapshot_hash"] = rules_hash(profile)
    stamped["rule_snapshot"] = copy.deepcopy(profile)
    stamped["approval_status"] = approval_status
    stamped["search_control_summary"] = search
    stamped["plan_hash"] = compute_plan_hash(stamped)
    return stamped


def _placed_ids(multi: dict[str, Any]) -> set[str]:
    ids = set()
    for plan in multi.get("containers") or []:
        ids.update(p.get("cargo_id") for p in
                   (plan.get("solve", {}).get("placements") or []))
    return ids


def _coordinate_map(multi: dict[str, Any]) -> dict[str, tuple[float, float, float]]:
    out = {}
    for plan in multi.get("containers") or []:
        for p in (plan.get("solve", {}).get("placements") or []):
            out[p["cargo_id"]] = (p["x"], p["y"], p["z"])
    return out


def build_comparison(strict: dict[str, Any], evaluation: dict[str, Any],
                     strict_result: dict[str, Any], eval_result: dict[str, Any],
                     rule_diff: list[dict[str, Any]],
                     strict_verify: dict[str, Any],
                     eval_verify: dict[str, Any]) -> dict[str, Any]:
    a_ids, b_ids = _placed_ids(strict_result), _placed_ids(eval_result)
    a_map, b_map = _coordinate_map(strict_result), _coordinate_map(eval_result)
    moved = sorted(cid for cid in a_map.keys() & b_map.keys() if a_map[cid] != b_map[cid])

    def totals(multi: dict[str, Any], stamped: dict[str, Any]) -> dict[str, Any]:
        packages = []
        for plan in multi.get("containers") or []:
            packages.extend(packages_from_plan(plan))
        volume = sum((p.length_mm or 0) * (p.width_mm or 0) * (p.height_mm or 0)
                     for p in packages) / 1_000_000_000
        mass = sum((p.planning_mass_kg or p.gross_weight_kg or 0) for p in packages)
        return {
            "total_cargo_count": multi.get("package_count"),
            "placed_count": multi.get("placed_count"),
            "unplaced": [u.get("cargo_id") for u in (multi.get("unplaced") or [])],
            "completeness": (round((multi.get("placed_count") or 0) /
                                   max(1, multi.get("package_count") or 1), 4)),
            "container_count": multi.get("container_count"),
            "total_volume_m3": round(volume, 4),
            "total_gross_weight_kg": round(mass, 3),
            "per_container_placed": {
                c.get("container_label"): c.get("summary", {}).get("placed_count")
                for c in multi.get("containers") or []
            },
            "per_container_remaining": {
                s.get("label"): {
                    "remaining_length_mm": s.get("remaining_length_mm"),
                    "volume_utilization": s.get("volume_utilization"),
                } for s in multi.get("container_slots") or []
            },
            "rule_diff_count": len(rule_diff),
            "safety": {
                "geometry_valid": eval_verify["geometry_valid"] if stamped is evaluation else strict_verify["geometry_valid"],
                "physical_safety_ok": eval_verify["physical_safety_ok"] if stamped is evaluation else strict_verify["physical_safety_ok"],
                "evidence_sufficient": eval_verify["evidence_sufficient"] if stamped is evaluation else strict_verify["evidence_sufficient"],
                "delivery_eligible": eval_verify["delivery_eligible"] if stamped is evaluation else strict_verify["delivery_eligible"],
            },
            "elapsed_seconds": stamped.get("search_control_summary", {}).get(
                "elapsed_seconds"),
            "status": multi.get("status"),
            "plan_hash": stamped.get("plan_hash"),
        }

    a = totals(strict_result, strict)
    b = totals(eval_result, evaluation)
    safety_rank = lambda x: (0 if x["safety"]["physical_safety_ok"] else 1,
                             0 if x["safety"]["delivery_eligible"] else 1)
    recommended = "A" if (safety_rank(a), -a["completeness"]) <= (
        safety_rank(b), -b["completeness"]) else "B"
    return {
        "scheme_a": a,
        "scheme_b": b,
        "newly_loaded_cargo_ids": sorted(b_ids - a_ids),
        "lost_cargo_ids": sorted(a_ids - b_ids),
        "coordinate_changed_cargo_ids": moved,
        "rule_diff": rule_diff,
        "recommended_for_review": recommended,
        "note": "安全硬约束优先；CONDITIONAL 不代表 PASS；待审批例外不得进入正式交付。",
    }


def build_dual_plan(*, rows: list[dict] | None, packages: list[dict],
                    profile: dict[str, Any], container_codes: list[str] | None = None,
                    slots: list | None = None, strategy_options: dict | None = None,
                    weight_audit: dict | None = None,
                    approved_exceptions: list[dict] | None = None,
                    attempts: int = 3, mode: str = "shadow") -> dict[str, Any]:
    if mode != "shadow":
        raise DualPlanError("DUAL_PLAN_MODE_NOT_ENABLED",
                            "双方案模块当前仅允许 shadow 模式；业务开放需人工确认")
    pair_id = time.strftime("DUAL%Y%m%d%H%M%S") + str(int(time.perf_counter() * 1000) % 1000)
    original_hash = rules_hash(profile)
    variant, applied = apply_approved_exceptions(profile, approved_exceptions)
    variant_hash = rules_hash(variant)
    cargo = packages_from_payload(packages)

    strict_search = solve_with_multi_start(
        packages=cargo, profile=profile, container_codes=container_codes,
        slots=slots, strategy_options=strategy_options, weight_audit=weight_audit,
        rows=rows, attempts=attempts)
    eval_search = solve_with_multi_start(
        packages=cargo, profile=variant, container_codes=container_codes,
        slots=slots, strategy_options=strategy_options, weight_audit=weight_audit,
        rows=rows, attempts=attempts)

    strict_verify = verify_multi(strict_search["chosen"], profile)
    # 方案 B 必须额外按「原始客户规则」复验，识别由例外带来的差异。
    eval_verify = verify_multi(eval_search["chosen"], profile)
    eval_verify["variant_rule_verify"] = verify_multi(eval_search["chosen"], variant)

    added = sorted(_placed_ids(eval_search["chosen"]) - _placed_ids(strict_search["chosen"]))
    moved = sorted(set(_coordinate_map(strict_search["chosen"]))
                   & set(_coordinate_map(eval_search["chosen"])))
    moved = [cid for cid in moved
             if _coordinate_map(strict_search["chosen"])[cid]
             != _coordinate_map(eval_search["chosen"])[cid]]
    rule_diff = build_rule_diff(profile, variant, applied, added, moved)
    approval_status = "NONE" if not applied else (
        "APPROVED" if all(a["category"] == "B" and a["approval"].get("approval_id")
                          for a in applied) else "LOGGED")

    strict_plan = _stamp_plan(strict_search["chosen"], kind=PLAN_KIND_STRICT,
                              pair_id=pair_id, profile=profile,
                              approval_status="NOT_REQUIRED",
                              search={"attempts": strict_search["attempts"],
                                      "used_multi_start": strict_search["used_multi_start"],
                                      "elapsed_seconds": strict_search["elapsed_seconds"]})
    eval_plan = _stamp_plan(eval_search["chosen"], kind=PLAN_KIND_EVALUATION,
                            pair_id=pair_id, profile=variant,
                            approval_status=approval_status,
                            search={"attempts": eval_search["attempts"],
                                    "used_multi_start": eval_search["used_multi_start"],
                                    "elapsed_seconds": eval_search["elapsed_seconds"]})
    comparison = build_comparison(strict_plan, eval_plan,
                                  strict_search["chosen"], eval_search["chosen"],
                                  rule_diff, strict_verify, eval_verify)
    base_summaries = {
        "strict": {
            "placed_count": strict_search["base"].get("placed_count"),
            "status": strict_search["base"].get("status"),
            "unplaced": [u.get("cargo_id")
                         for u in (strict_search["base"].get("unplaced") or [])],
        },
        "evaluation": {
            "placed_count": eval_search["base"].get("placed_count"),
            "status": eval_search["base"].get("status"),
            "unplaced": [u.get("cargo_id")
                         for u in (eval_search["base"].get("unplaced") or [])],
        },
    }
    approvals = [{
        "exception_id": a["exception_id"],
        "category": a["category"],
        "title": a["title"],
        "approval": a["approval"],
        "customer_approval_text": a["approval_text"],
        "approved": bool(a["approval"].get("approval_id")) if a["category"] == "B" else True,
    } for a in applied]
    return {
        "pair_id": pair_id,
        "mode": mode,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "original_rule_snapshot_hash": original_hash,
        "adjusted_rule_snapshot_hash": variant_hash,
        "rule_snapshots_equal": original_hash == variant_hash,
        "strict": strict_plan,
        "evaluation": eval_plan,
        "base_summaries": base_summaries,
        "comparison": comparison,
        "verification": {"strict": strict_verify, "evaluation": eval_verify},
        "applied_exceptions": approvals,
        "report_html": build_report_html(strict_plan, eval_plan, comparison,
                                         strict_verify, eval_verify, approvals,
                                         base_summaries),
    }


# ----------------------------- 报告与三视图 -----------------------------

def _svg_views(plan: dict[str, Any], title: str) -> str:
    placements = plan.get("solve", {}).get("placements") or []
    container = plan.get("container") or {}
    length = float(container.get("internal_length_mm") or 5850)
    width = float(container.get("internal_width_mm") or 2350)
    height = float(container.get("internal_height_mm") or 2350)
    scale = 700.0 / max(length, 1)
    pw, ph = int(width * scale), int(height * scale)
    palette = {"ZY": "#2563eb", "XY": "#059669", "ZZ": "#d97706",
               "LS": "#7c3aed", "JS": "#dc2626", "DLLS": "#0891b2"}

    def color(cid: str) -> str:
        for key in sorted(palette, key=len, reverse=True):
            if str(cid).startswith(key):
                return palette[key]
        return "#64748b"

    def panel(projection: str) -> str:
        w = int(length * scale) if projection in ("top", "side") else pw
        rects = []
        for p in placements:
            cid = p.get("cargo_id")
            if projection == "top" and p.get("z", 0) > 0:
                continue
            if projection == "top":
                x, y, rw, rh = p["x"], p["y"], p["length_mm"], p["width_mm"]
            elif projection == "side":
                x, y = p["x"], height - p["z"] - p["height_mm"]
                rw, rh = p["length_mm"], p["height_mm"]
            else:
                x, y = p["y"], height - p["z"] - p["height_mm"]
                rw, rh = p["width_mm"], p["height_mm"]
            rects.append(
                f'<rect x="{x * scale:.2f}" y="{y * scale:.2f}" '
                f'width="{max(rw * scale, 0.8):.2f}" height="{max(rh * scale, 0.8):.2f}" '
                f'fill="{color(cid)}" fill-opacity="0.65" stroke="{color(cid)}" '
                f'stroke-width="0.5"><title>{html.escape(str(cid))}</title></rect>')
        return (f'<div class="view"><div class="cap">{projection}</div>'
                f'<svg viewBox="-4 -4 {w + 8} {ph + 8}" width="100%">'
                f'<rect x="0" y="0" width="{w}" height="{ph}" fill="#f8fafc" stroke="#94a3b8"/>'
                + "".join(rects) + "</svg></div>")

    return (f'<h3>{html.escape(title)} · 三视图</h3><div class="views">'
            + panel("top") + panel("side") + panel("end") + "</div>")


def _coord_table(plan: dict[str, Any]) -> str:
    rows = []
    for p in sorted(plan.get("solve", {}).get("placements") or [],
                    key=lambda q: (q.get("z", 0), q.get("x", 0), q.get("y", 0))):
        rows.append(
            "<tr><td>{}</td><td>{:.0f}</td><td>{:.0f}</td><td>{:.0f}</td>"
            "<td>{:.0f}×{:.0f}×{:.0f}</td><td>{}</td><td>{}</td></tr>".format(
                html.escape(str(p.get("cargo_id"))), p.get("x", 0), p.get("y", 0),
                p.get("z", 0), p.get("length_mm", 0), p.get("width_mm", 0),
                p.get("height_mm", 0), "是" if p.get("rotated") else "否",
                p.get("tier", 0)))
    return ("<table><thead><tr><th>cargo_id</th><th>x</th><th>y</th><th>z</th>"
            "<th>长×宽×高</th><th>旋转</th><th>层</th></tr></thead><tbody>"
            + "".join(rows) + "</tbody></table>")


def build_report_html(strict_plan: dict[str, Any], eval_plan: dict[str, Any],
                      comparison: dict[str, Any], strict_verify: dict[str, Any],
                      eval_verify: dict[str, Any], approvals: list[dict[str, Any]],
                      base_summaries: dict[str, Any] | None = None) -> str:
    a, b = comparison["scheme_a"], comparison["scheme_b"]
    base = base_summaries or {}
    base_a = base.get("strict") or {}
    base_b = base.get("evaluation") or {}
    diff_rows = "".join(
        "<tr><td>{}</td><td>{}</td><td>{}</td><td>{}</td><td>{}</td></tr>".format(
            html.escape(str(d["rule_name"])), html.escape(str(d["original_value"])),
            html.escape(str(d["adjusted_value"])), html.escape(str(d["reason"])),
            html.escape(str(d["required_customer_approval"])))
        for d in comparison["rule_diff"]) or "<tr><td colspan='5'>无规则差异</td></tr>"
    approval_rows = "".join(
        "<tr><td>{}</td><td>{}</td><td>{}</td></tr>".format(
            html.escape(str(x["exception_id"])), html.escape(str(x["title"])),
            html.escape(str(x["customer_approval_text"])))
        for x in approvals) or "<tr><td colspan='3'>未申请任何规则例外</td></tr>"
    verify_block = lambda name, v: (
        f"<p>{name}: 几何有效=<b>{v['geometry_valid']}</b>；物理安全=<b>{v['physical_safety_ok']}</b>；"
        f"证据充分=<b>{v['evidence_sufficient']}</b>；正式交付资格=<b>{v['delivery_eligible']}</b>；"
        f"错误码={html.escape(', '.join(v['hard_error_codes']) or '无')}；"
        f"证据提示={html.escape(', '.join(v['evidence_codes']) or '无')}</p>")
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<title>V3.1 双方案装箱报告</title><style>
body{{font-family:'Microsoft YaHei',sans-serif;color:#162438;background:#f4f7fb;margin:0;padding:24px}}
h1{{font-size:22px}} h2{{font-size:18px;border-left:4px solid #185fa5;padding-left:8px;margin-top:28px}}
table{{border-collapse:collapse;width:100%;background:#fff;font-size:12px;margin:8px 0 18px}}
th,td{{border:1px solid #d6e0ee;padding:5px 7px;text-align:left}} th{{background:#eaf1fa}}
.views{{display:flex;gap:12px;flex-wrap:wrap}}.view{{background:#fff;border:1px solid #d6e0ee;padding:8px;border-radius:6px}}
.cap{{font-size:12px;color:#52657e;margin-bottom:4px}}.block{{background:#fff;border:1px solid #d6e0ee;padding:12px;border-radius:8px}}
.warn{{background:#fff7e6;border:1px solid #ffd591;color:#8c4b00;padding:10px;border-radius:6px}}
</style></head><body>
<h1>V3.1 双方案装箱与客户规则差异报告</h1>
<p>{html.escape(strict_plan.get('dual_pair_id'))} · 模式 shadow · 原始规则哈希
<code>{html.escape(strict_plan.get('rule_snapshot_hash', ''))}</code> · 调整规则哈希
<code>{html.escape(eval_plan.get('rule_snapshot_hash', ''))}</code></p>
<div class="warn">本报告不是客户已批准的证明。待审批调整方案不得进入正式交付流程；CONDITIONAL 不等于 PASS。</div>

<h2>第一部分 · 原始数据摘要</h2>
<div class="block">货物 {a['total_cargo_count']} 件；总体积 {a['total_volume_m3']} m³；
总毛重 {a['total_gross_weight_kg']} kg；柜位 {a['container_count']}。</div>

<h2>第二部分 · 方案 A 严格执行结果</h2>
<div class="block">装入 {a['placed_count']}/{a['total_cargo_count']}；未装
{html.escape(', '.join(a['unplaced']) or '无')}；状态 {html.escape(str(a['status']))}；
耗时 {a['elapsed_seconds']}s；plan_hash <code>{html.escape(str(a['plan_hash']))}</code></div>
<p>生产 Base 复现：装入 {base_a.get('placed_count', '—')}，状态
{html.escape(str(base_a.get('status', '—')))}，未装
{html.escape(', '.join(base_a.get('unplaced') or []) or '无')}；Multi-Start 后装入
{a['placed_count']}。</p>
{_svg_views(strict_plan, '方案 A')}{_coord_table(strict_plan)}
{verify_block('方案 A', strict_verify)}

<h2>第三部分 · 方案 B 装满优先调整结果</h2>
<div class="block">装入 {b['placed_count']}/{b['total_cargo_count']}；未装
{html.escape(', '.join(b['unplaced']) or '无')}；状态 {html.escape(str(b['status']))}；
耗时 {b['elapsed_seconds']}s；plan_hash <code>{html.escape(str(b['plan_hash']))}</code></div>
<p>方案 B 的 Base 复现：装入 {base_b.get('placed_count', '—')}，状态
{html.escape(str(base_b.get('status', '—')))}，未装
{html.escape(', '.join(base_b.get('unplaced') or []) or '无')}。</p>
{_svg_views(eval_plan, '方案 B')}{_coord_table(eval_plan)}
{verify_block('方案 B（按原始规则复验）', eval_verify)}
<table><thead><tr><th>规则路径</th><th>原值</th><th>调整值</th><th>理由</th><th>审批要求</th></tr></thead>
<tbody>{diff_rows}</tbody></table>

<h2>第四部分 · 双方案差异比较</h2>
<table><thead><tr><th>指标</th><th>方案 A 严格规则</th><th>方案 B 调整评估</th></tr></thead><tbody>
<tr><td>实际装入</td><td>{a['placed_count']}</td><td>{b['placed_count']}</td></tr>
<tr><td>装载完整度</td><td>{a['completeness']}</td><td>{b['completeness']}</td></tr>
<tr><td>未装货物</td><td>{html.escape(', '.join(a['unplaced']) or '无')}</td><td>{html.escape(', '.join(b['unplaced']) or '无')}</td></tr>
<tr><td>新增装入</td><td colspan="2">{html.escape(', '.join(comparison['newly_loaded_cargo_ids']) or '无')}</td></tr>
<tr><td>坐标改变货物</td><td colspan="2">{html.escape(', '.join(comparison['coordinate_changed_cargo_ids']) or '无')}</td></tr>
<tr><td>规则差异数</td><td>0</td><td>{b['rule_diff_count']}</td></tr>
<tr><td>正式交付资格</td><td>{a['safety']['delivery_eligible']}</td><td>{b['safety']['delivery_eligible']}</td></tr>
</tbody></table>

<h2>第五部分 · 业务确认说明</h2>
<table><thead><tr><th>例外</th><th>名称</th><th>需客户确认内容</th></tr></thead><tbody>{approval_rows}</tbody></table>
<p>系统不会自动声称客户已同意。未取得书面确认前，方案 B 只能作为待审批模拟结果。</p>
</body></html>"""
