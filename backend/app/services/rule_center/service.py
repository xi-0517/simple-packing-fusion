"""V4.4 business rule centre service.

Structured rules (nested AND/OR groups, typed conditions/actions, HARD/SOFT/
PREFERENCE, priority, enabled, versions) are stored append-only and compiled
through the existing ``rule_compiler``.  The compiler never declares legality:
a test run can optionally call the independent 3D solver + production Validator
and reports their real verdicts.
"""
from __future__ import annotations

import copy
import hashlib
import json
from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from app.models.rule_center import (
    BusinessRuleSet, BusinessRuleTestRun, BusinessRuleVersion,
)
from app.services.rule_center.capabilities import (
    EFFECT_INPUT_KEYS, FRONTEND_ACTIONS, action_capability, matrix_snapshot,
)
from app.services.rule_compiler import compile_ruleset, summary_of
from app.services.rule_compiler.capabilities import (
    SUPPORTED, UNSUPPORTED, UNKNOWN, PARTIAL, VALIDATOR_ONLY,
    effect_for_action,
)
from app.services.loading.customer_rules import matches_conditions

RULE_CENTER_VERSION = "v4.4-rule-center-1"
SEVERITIES = ("HARD", "SOFT", "PREFERENCE")


# ---------------------------------------------------------------------------
# Normalisation / validation
# ---------------------------------------------------------------------------

def _now() -> str:
    return datetime.utcnow().isoformat() + "Z"


def canonical_hash(payload: Any) -> str:
    text = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _value_for_storage(operator: str, value: Any) -> Any:
    if operator in ("in", "not_in") and isinstance(value, str):
        return [part.strip() for part in value.split(",") if part.strip()]
    return value


def normalize_condition(condition: Any) -> dict[str, Any] | None:
    """Accept UI nested {logic, children} or production {all/any/not} form."""
    if condition is None:
        return None
    if not isinstance(condition, dict):
        raise ValueError("condition must be an object")
    if "logic" in condition or "children" in condition:
        logic = str(condition.get("logic") or "AND").upper()
        if logic not in ("AND", "OR"):
            raise ValueError(f"unsupported condition logic: {logic}")
        children = condition.get("children") or []
        if not isinstance(children, list):
            raise ValueError("condition children must be a list")
        converted = []
        for child in children:
            item = normalize_condition(child)
            if item is not None:
                converted.append(item)
        if not converted:
            return None
        return {"all" if logic == "AND" else "any": converted}
    if "all" in condition or "any" in condition or "not" in condition:
        key = "all" if "all" in condition else ("any" if "any" in condition else "not")
        raw = condition[key]
        if key == "not":
            inner = normalize_condition(raw)
            return {"not": inner} if inner is not None else None
        if not isinstance(raw, list):
            raise ValueError(f"condition {key} must be a list")
        converted = []
        for child in raw:
            item = normalize_condition(child)
            if item is not None:
                converted.append(item)
        return {key: converted} if converted else None
    field = str(condition.get("field") or "").strip()
    if not field:
        raise ValueError("condition field is required")
    op = str(condition.get("op") or condition.get("operator") or "equals").strip()
    value = _value_for_storage(op, condition.get("value"))
    return {"field": field, "op": op, "value": value}


def normalize_rule(raw: Any, index: int = 0) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("rule must be an object")
    rid = str(raw.get("rule_id") or f"R-{index + 1:03d}").strip()
    name = str(raw.get("name") or raw.get("rule_name") or rid).strip()
    severity = str(raw.get("severity") or "SOFT").upper()
    if severity in ("PREFERENCE", "OPTIMIZATION", "PREF"):
        severity = "PREFERENCE"
    elif severity not in ("HARD", "SOFT"):
        raise ValueError(f"invalid severity: {severity}")
    cond_raw = raw.get("condition") if "condition" in raw else raw.get("conditions")
    condition = normalize_condition(cond_raw)
    # Keep production conditions shape for compiler.
    actions_raw = raw.get("actions") or []
    if not isinstance(actions_raw, list) or not actions_raw:
        raise ValueError(f"rule {rid} must have at least one action")
    actions: list[dict[str, Any]] = []
    for act in actions_raw:
        if not isinstance(act, dict):
            raise ValueError("action must be an object")
        name_a = str(act.get("action") or "").strip()
        if not name_a:
            raise ValueError("action name is required")
        item: dict[str, Any] = {"action": name_a}
        if "value" in act and act["value"] not in (None, ""):
            item["value"] = act["value"]
        actions.append(item)
    try:
        priority = int(raw.get("priority", 50))
    except (TypeError, ValueError):
        priority = 50
    return {
        "rule_id": rid,
        "name": name,
        "description": str(raw.get("description") or ""),
        "severity": severity,
        "enabled": bool(raw.get("enabled", True)),
        "priority": priority,
        "version": str(raw.get("version") or "1"),
        "condition": condition,
        "conditions_prod": condition,
        "actions": actions,
    }


def validate_ruleset_content(payload: dict[str, Any]) -> dict[str, Any]:
    rules_raw = payload.get("rules")
    if not isinstance(rules_raw, list):
        raise ValueError("rules must be a list")
    rules: list[dict[str, Any]] = []
    seen: set[str] = set()
    for idx, raw in enumerate(rules_raw):
        rule = normalize_rule(raw, idx)
        if rule["rule_id"] in seen:
            raise ValueError(f"duplicate rule_id: {rule['rule_id']}")
        seen.add(rule["rule_id"])
        for act in rule["actions"]:
            cap = action_capability(act["action"])
            if not cap["frontend_configurable"]:
                raise ValueError(f"action not supported by structured editor: {act['action']}")
        rules.append(rule)
    container_codes = payload.get("container_codes") or []
    if isinstance(container_codes, str):
        container_codes = [x.strip() for x in container_codes.split(",") if x.strip()]
    codes = [str(x).strip() for x in container_codes if str(x).strip()]
    return {
        "name": str(payload.get("name") or "").strip() or "未命名规则集",
        "description": str(payload.get("description") or "").strip(),
        "customer_name": str(payload.get("customer_name") or payload.get("customer") or "").strip(),
        "container_codes": codes,
        "enabled": bool(payload.get("enabled", True)),
        "rules": rules,
    }


def rules_for_compiler(content: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for rule in content.get("rules") or []:
        if not rule.get("enabled", True):
            continue
        out.append({
            "rule_id": rule["rule_id"],
            "rule_name": rule.get("name") or rule["rule_id"],
            "target_entity": "CargoCase",
            "constraint_type": "HARD" if rule.get("severity") == "HARD" else "SOFT",
            "conditions": rule.get("condition") or rule.get("conditions_prod"),
            "actions": copy.deepcopy(rule.get("actions") or []),
            "priority": int(rule.get("priority") or 0),
            "version": str(rule.get("version") or "1"),
            "enabled": True,
        })
    return out


def _safe_json(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _safe_json(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_safe_json(v) for v in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def _parse_diag(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(str(raw))
        if isinstance(parsed, dict):
            return parsed
    except Exception:
        pass
    return {"message": str(raw)}


def compile_content(content: dict[str, Any]) -> dict[str, Any]:
    """Compile normalised rules and build per-rule execution evidence."""
    ruleset = {
        "ruleset_id": "rule-center",
        "version": "1",
        "rules": rules_for_compiler(content),
        "default_evidence_status": "verified",
    }
    compiled = compile_ruleset(ruleset)
    summary = summary_of(compiled)
    diagnostics = [_parse_diag(d) for d in (summary.get("diagnostic_records") or [])]
    supported = list(getattr(compiled, "supported", ()) or ())
    unsupported = list(getattr(compiled, "unsupported", ()) or ())
    withheld = set(summary.get("withheld_effects") or [])
    solver_options = dict(summary.get("solver_options") or {})
    validator_constraints = dict(summary.get("validator_constraints") or {})
    classified = {str(item.get("rule_id")): item for item in (summary.get("classified_rules") or [])}
    diag_by_rule: dict[str, list[dict[str, Any]]] = {}
    for diag in diagnostics:
        rid = str(diag.get("rule_id") or "")
        if rid:
            diag_by_rule.setdefault(rid, []).append(diag)
    rule_statuses: list[dict[str, Any]] = []
    status_rank = {"ACTIVE": 4, "PARTIAL": 3, "REVIEW": 2, "DISABLED": 1, "UNSUPPORTED": 0}
    for rule in content.get("rules") or []:
        rid = rule["rule_id"]
        if not rule.get("enabled", True):
            rule_statuses.append({
                "rule_id": rid, "name": rule.get("name"), "severity": rule.get("severity"),
                "status": "DISABLED", "effective": False,
                "actions": [action_capability(a["action"]) for a in rule.get("actions") or []],
                "diagnostics": [], "execution_evidence": {
                    "passed_to_solver": False, "solver_options_keys": [],
                    "validator_constraints_keys": [], "note": "规则已停用，不参与编译。",
                },
            })
            continue
        classified_item = classified.get(rid) or {}
        compiler_severity = str(classified_item.get("severity") or "SOFT")
        labels = [f"{rid}:{a['action']}" for a in (rule.get("actions") or [])]
        action_caps = [action_capability(a["action"]) for a in (rule.get("actions") or [])]
        emitted_keys_solver: list[str] = []
        emitted_keys_validator: list[str] = []
        for act, cap in zip(rule.get("actions") or [], action_caps):
            effect = cap["effect"]
            vkeys, okeys = EFFECT_INPUT_KEYS.get(effect, ((), ()))
            emitted_keys_solver.extend(k for k in okeys if k in solver_options)
            emitted_keys_validator.extend(k for k in vkeys if k in validator_constraints)
        emitted_keys_solver = sorted(set(emitted_keys_solver))
        emitted_keys_validator = sorted(set(emitted_keys_validator))
        emitted = bool(emitted_keys_solver or emitted_keys_validator)
        held = any(lbl in withheld or lbl in unsupported for lbl in labels)
        hard = rule.get("severity") == "HARD"
        is_preference = rule.get("severity") == "PREFERENCE" and all(
            c["effect"].startswith("pref_") for c in action_caps)
        action_diag = diag_by_rule.get(rid, [])
        solver_ok = any(c["solver_2d_support"] == SUPPORTED or c["solver_3d_support"] == SUPPORTED
                        for c in action_caps)
        solver_any = any(c["solver_2d_support"] in (SUPPORTED, PARTIAL)
                         or c["solver_3d_support"] in (SUPPORTED, PARTIAL)
                         for c in action_caps)
        all_validator_ok = all(c["validator_support"] == SUPPORTED for c in action_caps)
        all_no_support = all(
            c["solver_2d_support"] in (UNSUPPORTED, UNKNOWN)
            and c["solver_3d_support"] in (UNSUPPORTED, UNKNOWN)
            and c["validator_support"] in (UNSUPPORTED, UNKNOWN)
            for c in action_caps)
        if all_no_support:
            status = "UNSUPPORTED"
            reason = "所有 Solver/Validator 均不支持该效果，未下发。"
        elif compiler_severity == "REVIEW" or held:
            status = "UNSUPPORTED" if all_no_support else "REVIEW"
            reason = "Compiler 判定 REVIEW/未下发：不支持的 HARD 规则不得伪装生效。"
        elif not emitted:
            status = "REVIEW"
            reason = "Compiler 未产生可执行输入（缺少可映射的 options/constraints）。"
        elif hard and not all_validator_ok:
            status = "REVIEW"
            reason = "HARD 规则缺少 Validator 权威裁决能力，不得标记为生效。"
        elif hard and not solver_ok:
            status = "PARTIAL" if solver_any else "REVIEW"
            reason = "HARD 规则仅被 Solver 部分支持，完整执行条件未满足。"
        elif (not hard) and not solver_ok:
            status = "PARTIAL" if solver_any else "REVIEW"
            reason = "SOFT/偏好仅获得部分 Solver 支持，按偏好范围执行。"
        elif is_preference and emitted and solver_ok:
            status = "ACTIVE"
            reason = "Compiler 已下发 Hybrid 候选评分偏好（P2.5）；仅影响合法候选选择，不覆盖 HARD/Validator。"
        else:
            status = "ACTIVE"
            reason = "Compiler 已下发执行输入，执行条件完整。"
        effective = status == "ACTIVE"
        rule_statuses.append({
            "rule_id": rid,
            "name": rule.get("name"),
            "severity": rule.get("severity"),
            "compiler_severity": compiler_severity,
            "status": status,
            "effective": effective,
            "reason": reason,
            "actions": action_caps,
            "diagnostics": action_diag,
            "execution_evidence": {
                "passed_to_solver": bool(emitted and solver_ok),
                "solver_options_keys": emitted_keys_solver,
                "validator_constraints_keys": emitted_keys_validator,
                "solver_2d_supported": any(c["solver_2d_support"] == SUPPORTED for c in action_caps),
                "solver_3d_supported": any(c["solver_3d_support"] == SUPPORTED for c in action_caps),
                "validator_supported": all_validator_ok,
                "scope": "HARD" if hard else "SELECTION_PREFERENCE_ONLY",
            },
        })
    active = [r["rule_id"] for r in rule_statuses if r["status"] == "ACTIVE"]
    review = [r["rule_id"] for r in rule_statuses if r["status"] in ("REVIEW", "PARTIAL")]
    unsupported_ids = [r["rule_id"] for r in rule_statuses if r["status"] == "UNSUPPORTED"]
    disabled = [r["rule_id"] for r in rule_statuses if r["status"] == "DISABLED"]
    return {
        "rule_center_version": RULE_CENTER_VERSION,
        "compiler_version": str(getattr(compiled, "compiler_version", "")),
        "contract_mode": summary.get("contract_mode"),
        "input_hash": str(getattr(compiled, "input_hash", "")),
        "output_hash": str(getattr(compiled, "output_hash", "")),
        "rule_count": len(content.get("rules") or []),
        "active_rule_ids": active,
        "review_rule_ids": review,
        "unsupported_rule_ids": unsupported_ids,
        "disabled_rule_ids": disabled,
        "supported_labels": supported,
        "unsupported_labels": unsupported,
        "withheld_effects": sorted(withheld),
        "partial_effects": list(summary.get("partial_effects") or []),
        "validator_only_effects": list(summary.get("validator_only_effects") or []),
        "solver_options": solver_options,
        "validator_constraints": validator_constraints,
        "diagnostic_records": diagnostics,
        "rule_statuses": rule_statuses,
        "authority_note": "Rule Compiler 只生成执行输入，不宣称 PASS；合法性由 Validator 裁决。",
    }


# ---------------------------------------------------------------------------
# DB operations (append-only versions)
# ---------------------------------------------------------------------------

def _content_version_row(row: BusinessRuleVersion) -> dict[str, Any]:
    return {
        "id": row.id,
        "ruleset_id": row.ruleset_id,
        "version": row.version,
        "content_hash": row.content_hash,
        "compile_status": row.compile_status,
        "created_by": row.created_by,
        "note": row.note,
        "parent_version": row.parent_version,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


def create_ruleset(db: Session, payload: dict[str, Any], operator: str | None = None) -> dict[str, Any]:
    content = validate_ruleset_content(payload)
    compiled = compile_content(content)
    row = BusinessRuleSet(
        name=content["name"], description=content["description"],
        customer_name=content["customer_name"] or None,
        enabled=bool(content.get("enabled", True)),
        current_version=1, created_by=operator,
    )
    db.add(row)
    db.flush()
    version = BusinessRuleVersion(
        ruleset_id=row.id, version=1,
        content_json=json.dumps(content, ensure_ascii=False, sort_keys=True),
        content_hash=canonical_hash(content),
        compile_status=compiled["rule_count"] and ("HAS_REVIEW" if compiled["review_rule_ids"] or compiled["unsupported_rule_ids"] else "COMPILED") or "COMPILED",
        created_by=operator, note=str(payload.get("note") or "初始版本"), parent_version=None,
    )
    db.add(version)
    db.commit()
    db.refresh(row)
    db.refresh(version)
    return get_ruleset(db, row.id)


def append_version(db: Session, ruleset_id: str, payload: dict[str, Any],
                   operator: str | None = None) -> dict[str, Any]:
    row = db.query(BusinessRuleSet).filter(BusinessRuleSet.id == ruleset_id).first()
    if row is None:
        raise LookupError(f"ruleset not found: {ruleset_id}")
    content = validate_ruleset_content(payload)
    compiled = compile_content(content)
    last = (db.query(BusinessRuleVersion)
            .filter(BusinessRuleVersion.ruleset_id == ruleset_id)
            .order_by(BusinessRuleVersion.version.desc()).first())
    next_version = (last.version + 1) if last else 1
    version = BusinessRuleVersion(
        ruleset_id=ruleset_id, version=next_version,
        content_json=json.dumps(content, ensure_ascii=False, sort_keys=True),
        content_hash=canonical_hash(content),
        compile_status="HAS_REVIEW" if (compiled["review_rule_ids"] or compiled["unsupported_rule_ids"]) else "COMPILED",
        created_by=operator, note=str(payload.get("note") or f"版本 {next_version}"),
        parent_version=last.version if last else None,
    )
    db.add(version)
    # Update only the current pointer/display metadata; old version rows stay untouched.
    row.current_version = next_version
    row.name = content["name"]
    row.description = content["description"]
    row.customer_name = content["customer_name"] or None
    row.enabled = bool(content.get("enabled", True))
    row.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(row)
    return get_ruleset(db, ruleset_id)


def _latest_version(db: Session, ruleset_id: str) -> BusinessRuleVersion | None:
    return (db.query(BusinessRuleVersion)
            .filter(BusinessRuleVersion.ruleset_id == ruleset_id)
            .order_by(BusinessRuleVersion.version.desc()).first())


def get_ruleset(db: Session, ruleset_id: str, *, include_test_runs: bool = True) -> dict[str, Any]:
    row = db.query(BusinessRuleSet).filter(BusinessRuleSet.id == ruleset_id).first()
    if row is None:
        raise LookupError(f"ruleset not found: {ruleset_id}")
    versions = (db.query(BusinessRuleVersion)
                .filter(BusinessRuleVersion.ruleset_id == ruleset_id)
                .order_by(BusinessRuleVersion.version.desc()).all())
    latest = versions[0] if versions else None
    if latest is None:
        raise LookupError(f"ruleset has no versions: {ruleset_id}")
    content = json.loads(latest.content_json)
    compiled = compile_content(content)
    test_runs = []
    if include_test_runs:
        runs = (db.query(BusinessRuleTestRun)
                .filter(BusinessRuleTestRun.ruleset_id == ruleset_id)
                .order_by(BusinessRuleTestRun.created_at.desc()).limit(3).all())
        for run in runs:
            try:
                result = json.loads(run.result_json)
            except Exception:
                result = {}
            test_runs.append({
                "id": run.id, "version": run.version,
                "input_hash": run.input_hash, "created_by": run.created_by,
                "created_at": run.created_at.isoformat() if run.created_at else None,
                "summary": result.get("summary"),
            })
    return {
        "id": row.id,
        "name": row.name,
        "description": row.description,
        "customer_name": row.customer_name,
        "enabled": row.enabled,
        "current_version": row.current_version,
        "created_by": row.created_by,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        "content": content,
        "content_hash": latest.content_hash,
        "compile": compiled,
        "versions": [_content_version_row(v) for v in versions],
        "test_runs": test_runs,
        "is_authoritative_plan": False,
    }


def get_version_content(db: Session, ruleset_id: str, version: int) -> dict[str, Any]:
    """Read-only content of an append-only historical version."""
    row = (db.query(BusinessRuleVersion)
           .filter(BusinessRuleVersion.ruleset_id == ruleset_id,
                   BusinessRuleVersion.version == int(version)).first())
    if row is None:
        raise LookupError(f"ruleset version not found: {ruleset_id} v{version}")
    return json.loads(row.content_json)


def load_compiled_ruleset(db: Session, ruleset_id: str, *,
                          version: int | None = None) -> dict[str, Any]:
    """Single authoritative compile entry for Hybrid Solver and the rule centre UI.

    Reuses ``compile_content``; never creates a second rule compiler or store.
    A disabled ruleset produces empty solver_options / validator_constraints so
    that no rule can leak into a solver after being switched off.
    """
    row = db.query(BusinessRuleSet).filter(BusinessRuleSet.id == ruleset_id).first()
    if row is None:
        raise LookupError(f"ruleset not found: {ruleset_id}")
    selected_version = int(version) if version is not None else int(row.current_version)
    content = get_version_content(db, ruleset_id, selected_version)
    compiled = compile_content(content)
    enabled = bool(row.enabled)
    if not enabled:
        compiled = dict(compiled)
        compiled["solver_options"] = {}
        compiled["validator_constraints"] = {}
        compiled["active_rule_ids"] = []
        compiled["rule_statuses"] = [
            dict(s, status="DISABLED", effective=False) for s in compiled["rule_statuses"]
        ]
        compiled["disabled_rule_ids"] = [s["rule_id"] for s in compiled["rule_statuses"]]
    return {
        "ruleset_id": ruleset_id,
        "name": row.name,
        "customer_name": row.customer_name,
        "enabled": enabled,
        "current_version": int(row.current_version),
        "selected_version": selected_version,
        "content_hash": canonical_hash(content),
        "compile": compiled,
        "is_authoritative_plan": False,
    }


def list_rulesets(db: Session) -> list[dict[str, Any]]:
    rows = db.query(BusinessRuleSet).order_by(BusinessRuleSet.created_at.desc()).all()
    out = []
    for row in rows:
        latest = _latest_version(db, row.id)
        if latest is None:
            continue
        content = json.loads(latest.content_json)
        compiled = compile_content(content)
        out.append({
            "id": row.id, "name": row.name, "description": row.description,
            "customer_name": row.customer_name, "enabled": row.enabled,
            "current_version": row.current_version,
            "rule_count": len(content.get("rules") or []),
            "active_rule_count": len(compiled["active_rule_ids"]),
            "review_rule_count": len(compiled["review_rule_ids"]) + len(compiled["unsupported_rule_ids"]),
            "content_hash": latest.content_hash,
            "created_at": row.created_at.isoformat() if row.created_at else None,
            "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        })
    return out


# ---------------------------------------------------------------------------
# Rule testing / simulation
# ---------------------------------------------------------------------------

def _entity_from_package(raw: dict[str, Any]) -> dict[str, Any]:
    entity = dict(raw or {})
    cid = (raw.get("cargo_id") or raw.get("package_id")
           or raw.get("physical_package_id") or raw.get("case_id") or "")
    entity.setdefault("cargo_id", cid)
    entity.setdefault("case_id", raw.get("case_id") or cid)
    entity.setdefault("cargo_name", raw.get("cargo_name") or raw.get("description") or "")
    entity.setdefault("description", raw.get("description") or raw.get("cargo_name") or "")
    entity.setdefault("package_id", raw.get("package_id") or cid)
    return entity


def test_ruleset(db: Session, ruleset_id: str, payload: dict[str, Any],
                 operator: str | None = None) -> dict[str, Any]:
    detail = get_ruleset(db, ruleset_id, include_test_runs=False)
    content = detail["content"]
    compiled = detail["compile"]
    packages = payload.get("packages") or []
    if not isinstance(packages, list):
        raise ValueError("packages must be a list")
    matched_by_rule: dict[str, dict[str, Any]] = {}
    for rule in content.get("rules") or []:
        if not rule.get("enabled", True):
            matched_by_rule[rule["rule_id"]] = {"matched_count": 0, "matched_ids": [], "skipped": "DISABLED"}
            continue
        ids: list[str] = []
        errors = 0
        for raw in packages:
            entity = _entity_from_package(raw if isinstance(raw, dict) else {})
            try:
                if matches_conditions(entity, rule.get("condition") or rule.get("conditions_prod")):
                    ids.append(str(entity.get("cargo_id") or entity.get("case_id") or ""))
            except Exception:
                errors += 1
        matched_by_rule[rule["rule_id"]] = {
            "matched_count": len(ids), "matched_ids": ids,
            "evaluation_errors": errors,
        }
    rule_results = []
    for status in compiled["rule_statuses"]:
        extra = matched_by_rule.get(status["rule_id"], {})
        rule_results.append({**status, **extra})
    solver_run = None
    if bool(payload.get("run_solver")) and packages:
        container_code = str(payload.get("container_code") or "40GP")
        codes = content.get("container_codes") or []
        if codes and container_code not in codes:
            raise ValueError(f"ruleset not applicable to container {container_code}: {codes}")
        try:
            from app.services.loading.container_specs import get_profile
            from experiments.solver3d import SearchConfig, solve_3d
            profile = get_profile(container_code)
            cfg = SearchConfig(
                strategy=str(payload.get("strategy") or "ems"),
                time_limit_s=float(payload.get("time_limit_s") or 2.0),
                max_attempts=int(payload.get("max_attempts") or 4),
                top_k=2,
            )
            result = solve_3d(
                packages, profile, config=cfg,
                constraints=compiled["validator_constraints"],
                solver_options=compiled["solver_options"],
            )
            best = result.get("best")
            solver_run = {
                "ran": True,
                "container_code": container_code,
                "solver3d_version": result.get("solver3d_version"),
                "attempts": result.get("attempts"),
                "legal_candidate_count": result.get("legal_candidate_count"),
                "delivery_eligible_candidate_count": result.get("delivery_eligible_candidate_count"),
                "best_placed_count": best["placed_count"] if best else 0,
                "best_unplaced_count": len(best["unplaced"]) if best else len(packages),
                "validator": best["validator"] if best else None,
                "constraints_passed": result.get("constraints_passed"),
                "solver_options_received": result.get("solver_options_received"),
                "solver_options_not_implemented": result.get("solver_options_not_implemented"),
                "total_elapsed_s": result.get("total_elapsed_s"),
            }
        except Exception as exc:
            solver_run = {"ran": False, "error": f"{type(exc).__name__}: {exc}"}
    result_payload = {
        "ruleset_id": ruleset_id,
        "version": detail["current_version"],
        "content_hash": detail["content_hash"],
        "compiled": compiled,
        "rule_results": rule_results,
        "solver_run": solver_run,
        "summary": {
            "tested_packages": len(packages),
            "active_rules": len(compiled["active_rule_ids"]),
            "review_rules": len(compiled["review_rule_ids"]) + len(compiled["unsupported_rule_ids"]),
            "solver_ran": bool(solver_run and solver_run.get("ran")),
            "solver_passed": bool(solver_run and solver_run.get("validator", {}).get("passed")),
            "solver_delivery_eligible": bool(
                solver_run and solver_run.get("delivery_eligible_candidate_count", 0) > 0),
        },
        "authority_note": "测试结果不写入正式 Plan；合法性以生产 Validator 为准。",
    }
    input_hash = canonical_hash({"ruleset_id": ruleset_id, "version": detail["current_version"],
                                 "packages": packages, "container_code": payload.get("container_code")})
    run = BusinessRuleTestRun(
        ruleset_id=ruleset_id, version=detail["current_version"],
        input_hash=input_hash,
        result_json=json.dumps(_safe_json(result_payload), ensure_ascii=False, default=str),
        created_by=operator,
    )
    db.add(run)
    db.commit()
    db.refresh(run)
    result_payload["test_run_id"] = run.id
    result_payload["input_hash"] = input_hash
    result_payload["created_at"] = run.created_at.isoformat() if run.created_at else _now()
    return result_payload


def set_enabled(db: Session, ruleset_id: str, enabled: bool,
                operator: str | None = None) -> dict[str, Any]:
    """Toggle the ruleset's active flag without touching version content."""
    row = db.query(BusinessRuleSet).filter(BusinessRuleSet.id == ruleset_id).first()
    if row is None:
        raise LookupError(f"ruleset not found: {ruleset_id}")
    row.enabled = bool(enabled)
    row.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(row)
    return get_ruleset(db, ruleset_id)


def list_test_runs(db: Session, ruleset_id: str, *, limit: int = 20) -> list[dict[str, Any]]:
    row = db.query(BusinessRuleSet).filter(BusinessRuleSet.id == ruleset_id).first()
    if row is None:
        raise LookupError(f"ruleset not found: {ruleset_id}")
    runs = (db.query(BusinessRuleTestRun)
            .filter(BusinessRuleTestRun.ruleset_id == ruleset_id)
            .order_by(BusinessRuleTestRun.created_at.desc())
            .limit(max(1, int(limit))).all())
    out = []
    for run in runs:
        try:
            result = json.loads(run.result_json)
        except Exception:
            result = {}
        out.append({
            "id": run.id,
            "version": run.version,
            "input_hash": run.input_hash,
            "created_by": run.created_by,
            "created_at": run.created_at.isoformat() if run.created_at else None,
            "result": result,
        })
    return out


# 防止 pytest 将业务函数 test_ruleset 误收集为测试用例。
test_ruleset.__test__ = False
