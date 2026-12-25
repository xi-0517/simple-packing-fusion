"""Rule Center V2 — metadata, lifecycle, evaluation and conflict detection.

Invariants
----------
* Every rule carries full provenance metadata (source, evidence, scope,
  validity window, override policy) and an explicit lifecycle status.
* Only APPROVED rules with an active validity window take part in evaluation.
* Evidence that is missing stays ``UNKNOWN``; it is never rounded to a pass.
* Two HARD rules that demand incompatible values on the same scope produce a
  reported conflict — the engine never silently picks one of them.
* The Rule Center compiles constraints/objectives/advisories only; the
  independent Validator remains the sole authority on final plan legality.
* Expert knowledge and case feedback never mutate active rules automatically.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.models.rule_v2 import (
    Rc2CaseRecord,
    Rc2ExpertEntry,
    Rc2ExpertSuggestion,
    Rc2Rule,
    Rc2RuleSnapshot,
)
from app.services.rule_v2 import catalog

SCHEMA_VERSION = "rc2.snapshot.v1"

_RULE_FIELDS = (
    "rule_name", "rule_domain", "severity", "status", "applicability_json",
    "preconditions_json", "parameters_json", "definition_json", "source_type",
    "source_reference", "evidence_json", "jurisdiction", "customer_scope",
    "effective_from", "effective_until", "approval_status", "override_policy_json",
    "implementation_status", "created_by",
)


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _sha(value: Any) -> str:
    return hashlib.sha256(_dumps(value).encode("utf-8")).hexdigest()


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _fail(status: int, code: str, message: str, **extra: Any) -> None:
    detail = {"code": code, "message": message}
    detail.update(extra)
    raise HTTPException(status_code=status, detail=detail)


def _parse_dt(value: Any) -> datetime | None:
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        return value.replace(tzinfo=None) if value.tzinfo else value
    try:
        text = str(value).replace("Z", "+00:00")
        parsed = datetime.fromisoformat(text)
        return parsed.replace(tzinfo=None) if parsed.tzinfo else parsed
    except ValueError as exc:
        raise ValueError(f"无效时间格式: {value!r}") from exc


def _json_or(value: Any, default: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value) if value else default
        except ValueError:
            return default
    return default if value is None else value


# ---------------------------------------------------------------------------
# serialization / catalog seeding
# ---------------------------------------------------------------------------

def rule_view(row: Rc2Rule) -> dict[str, Any]:
    return {
        "id": row.id,
        "rule_id": row.rule_id,
        "rule_version": row.rule_version,
        "rule_name": row.rule_name,
        "rule_domain": row.rule_domain,
        "rule_domain_label": catalog.DOMAIN_LABELS.get(row.rule_domain, row.rule_domain),
        "severity": row.severity,
        "status": row.status,
        "applicability": _json_or(row.applicability_json, {}),
        "preconditions": _json_or(row.preconditions_json, []),
        "parameters": _json_or(row.parameters_json, {}),
        "definition": _json_or(row.definition_json, {}),
        "source_type": row.source_type,
        "source_reference": row.source_reference,
        "evidence": _json_or(row.evidence_json, []),
        "jurisdiction": row.jurisdiction,
        "customer_scope": row.customer_scope,
        "effective_from": row.effective_from.isoformat() if row.effective_from else None,
        "effective_until": row.effective_until.isoformat() if row.effective_until else None,
        "approval_status": row.approval_status,
        "override_policy": _json_or(row.override_policy_json, {}),
        "implementation_status": row.implementation_status,
        "created_by": row.created_by,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "content_hash": _sha({
            "rule_id": row.rule_id, "rule_version": row.rule_version,
            "rule_name": row.rule_name, "rule_domain": row.rule_domain,
            "severity": row.severity, "status": row.status,
            "applicability": _json_or(row.applicability_json, {}),
            "preconditions": _json_or(row.preconditions_json, []),
            "parameters": _json_or(row.parameters_json, {}),
            "definition": _json_or(row.definition_json, {}),
            "source_type": row.source_type, "source_reference": row.source_reference,
            "evidence": _json_or(row.evidence_json, []),
            "override_policy": _json_or(row.override_policy_json, {}),
        }),
    }


def ensure_catalog(db: Session) -> list[Rc2Rule]:
    """Seed baseline catalog rules once per (rule_id, version=1)."""
    out: list[Rc2Rule] = []
    for spec in catalog.baseline_catalog():
        row = (
            db.query(Rc2Rule)
            .filter(Rc2Rule.rule_id == spec["rule_id"], Rc2Rule.rule_version == 1)
            .first()
        )
        if row is None:
            row = Rc2Rule(
                rule_id=spec["rule_id"],
                rule_version=1,
                rule_name=spec["rule_name"],
                rule_domain=spec["rule_domain"],
                severity=spec["severity"],
                status=spec["status"],
                applicability_json=_dumps(spec["applicability"]),
                preconditions_json=_dumps(spec["preconditions"]),
                parameters_json=_dumps(spec["parameters"]),
                definition_json=_dumps(spec["definition"]),
                source_type=spec["source_type"],
                source_reference=spec["source_reference"],
                evidence_json=_dumps(spec["evidence"]),
                jurisdiction=spec.get("jurisdiction"),
                customer_scope=spec.get("customer_scope"),
                approval_status=spec["approval_status"],
                override_policy_json=_dumps(spec["override_policy"]),
                implementation_status=spec["implementation_status"],
                created_by="catalog",
            )
            db.add(row)
        out.append(row)
    db.commit()
    for row in out:
        db.refresh(row)
    return out


# ---------------------------------------------------------------------------
# rule CRUD / lifecycle
# ---------------------------------------------------------------------------

def _apply_payload(row: Rc2Rule, data: dict[str, Any]) -> None:
    def _txt(key: str, default: str = "") -> str:
        val = data.get(key, default)
        return _dumps(val) if isinstance(val, (dict, list)) else (str(val) if val is not None else default)

    row.rule_name = str(data.get("rule_name") or row.rule_name or "").strip()
    row.rule_domain = str(data.get("rule_domain") or row.rule_domain or "").strip()
    row.severity = str(data.get("severity") or row.severity or "").strip().upper()
    row.status = str(data.get("status") or row.status or "DRAFT").strip().upper()
    row.applicability_json = _txt("applicability_json", _txt("applicability", "{}"))
    if "applicability" in data:
        row.applicability_json = _dumps(data["applicability"])
    elif "applicability_json" in data:
        row.applicability_json = _dumps(data["applicability_json"])
    if "preconditions" in data:
        row.preconditions_json = _dumps(data["preconditions"])
    elif "preconditions_json" in data:
        row.preconditions_json = _dumps(data["preconditions_json"])
    if "parameters" in data:
        row.parameters_json = _dumps(data["parameters"])
    elif "parameters_json" in data:
        row.parameters_json = _dumps(data["parameters_json"])
    if "definition" in data:
        row.definition_json = _dumps(data["definition"])
    elif "definition_json" in data:
        row.definition_json = _dumps(data["definition_json"])
    row.source_type = str(data.get("source_type") or row.source_type or "UNSPECIFIED").strip().upper()
    row.source_reference = str(data.get("source_reference") or row.source_reference or "").strip()
    if "evidence" in data:
        row.evidence_json = _dumps(data["evidence"])
    elif "evidence_json" in data:
        row.evidence_json = _dumps(data["evidence_json"])
    if "jurisdiction" in data:
        row.jurisdiction = data.get("jurisdiction")
    if "customer_scope" in data:
        row.customer_scope = data.get("customer_scope")
    if "effective_from" in data:
        row.effective_from = _parse_dt(data.get("effective_from"))
    if "effective_until" in data:
        row.effective_until = _parse_dt(data.get("effective_until"))
    if "approval_status" in data:
        row.approval_status = str(data.get("approval_status") or "UNAPPROVED").upper()
    if "override_policy" in data:
        row.override_policy_json = _dumps(data["override_policy"])
    elif "override_policy_json" in data:
        row.override_policy_json = _dumps(data["override_policy_json"])
    if "implementation_status" in data:
        row.implementation_status = str(data.get("implementation_status") or "IMPLEMENTED").upper()


def _validate_rule_fields(row: Rc2Rule, *, require_source: bool = True) -> None:
    if not row.rule_name:
        _fail(422, "RULE_NAME_REQUIRED", "规则名称不能为空")
    if row.rule_domain not in catalog.RULE_DOMAINS:
        _fail(422, "RULE_DOMAIN_INVALID", f"规则域必须是 {catalog.RULE_DOMAINS} 之一",
              rule_domain=row.rule_domain)
    if row.severity not in catalog.SEVERITIES:
        _fail(422, "RULE_SEVERITY_INVALID", f"规则效力必须是 {catalog.SEVERITIES} 之一",
              severity=row.severity)
    if row.status not in catalog.STATUSES:
        _fail(422, "RULE_STATUS_INVALID", f"规则状态必须是 {catalog.STATUSES} 之一",
              status=row.status)
    if row.source_type not in catalog.SOURCE_TYPES:
        _fail(422, "RULE_SOURCE_TYPE_INVALID", f"规则来源类型必须是 {catalog.SOURCE_TYPES} 之一",
              source_type=row.source_type)
    if row.implementation_status not in catalog.IMPLEMENTATION_STATUSES:
        _fail(422, "RULE_IMPLEMENTATION_INVALID",
              f"实现状态必须是 {catalog.IMPLEMENTATION_STATUSES} 之一")
    definition = _json_or(row.definition_json, {})
    if not isinstance(definition, dict) or not definition.get("effect_key"):
        _fail(422, "RULE_DEFINITION_INVALID", "definition 必须包含 effect_key")
    if require_source and not row.source_reference and not _json_or(row.evidence_json, []):
        _fail(422, "RULE_SOURCE_REQUIRED",
              "规则必须提供 source_reference 或 evidence 来源证据")
    if row.effective_from and row.effective_until and row.effective_until < row.effective_from:
        _fail(422, "RULE_EFFECTIVE_WINDOW_INVALID", "effective_until 不能早于 effective_from")


def create_rule(db: Session, data: dict[str, Any], operator: str | None = None) -> Rc2Rule:
    rule_id = str(data.get("rule_id") or "").strip()
    if not rule_id:
        _fail(422, "RULE_ID_REQUIRED", "rule_id 不能为空")
    if db.query(Rc2Rule).filter(Rc2Rule.rule_id == rule_id).first() is not None:
        _fail(409, "RULE_ID_EXISTS", f"规则 {rule_id} 已存在；请使用新版本接口追加版本")
    severity = str(data.get("severity") or "ADVISORY").upper()
    status = str(data.get("status") or "DRAFT").upper()
    if status == "APPROVED" and severity in ("HARD", "CONDITIONAL"):
        # New rules cannot jump straight to an approved hard constraint.
        _fail(422, "RULE_REQUIRES_VALIDATION",
              "新规则不能直接创建为已批准的强制约束，须经 DRAFT→PROPOSED→VALIDATED→APPROVED")
    row = Rc2Rule(rule_id=rule_id, rule_version=1, rule_name="", rule_domain="",
                  severity=severity, status=status, applicability_json="{}",
                  preconditions_json="[]", parameters_json="{}", definition_json="{}",
                  source_type="UNSPECIFIED", source_reference="", evidence_json="[]",
                  approval_status="UNAPPROVED", override_policy_json="{}",
                  implementation_status="IMPLEMENTED", created_by=operator)
    _apply_payload(row, data)
    row.rule_version = 1
    _validate_rule_fields(row)
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def add_rule_version(db: Session, rule_id: str, data: dict[str, Any],
                     operator: str | None = None) -> Rc2Rule:
    latest = (
        db.query(Rc2Rule).filter(Rc2Rule.rule_id == rule_id)
        .order_by(Rc2Rule.rule_version.desc()).first()
    )
    if latest is None:
        _fail(404, "RULE_NOT_FOUND", f"找不到规则 {rule_id}")
    clone = Rc2Rule(
        rule_id=rule_id, rule_version=latest.rule_version + 1,
        rule_name=latest.rule_name, rule_domain=latest.rule_domain,
        severity=latest.severity, status="DRAFT",
        applicability_json=latest.applicability_json,
        preconditions_json=latest.preconditions_json,
        parameters_json=latest.parameters_json,
        definition_json=latest.definition_json,
        source_type=latest.source_type,
        source_reference=latest.source_reference,
        evidence_json=latest.evidence_json,
        jurisdiction=latest.jurisdiction, customer_scope=latest.customer_scope,
        effective_from=latest.effective_from, effective_until=latest.effective_until,
        approval_status="UNAPPROVED",
        override_policy_json=latest.override_policy_json,
        implementation_status=latest.implementation_status,
        created_by=operator,
    )
    _apply_payload(clone, data)
    clone.status = "DRAFT"
    clone.approval_status = "UNAPPROVED"
    _validate_rule_fields(clone)
    db.add(clone)
    db.commit()
    db.refresh(clone)
    return clone


def transition_rule(db: Session, rule_id: str, version: int | None,
                    new_status: str, *, operator: str | None = None,
                    note: str | None = None) -> Rc2Rule:
    q = db.query(Rc2Rule).filter(Rc2Rule.rule_id == rule_id)
    if version is not None:
        q = q.filter(Rc2Rule.rule_version == version)
    row = q.order_by(Rc2Rule.rule_version.desc()).first()
    if row is None:
        _fail(404, "RULE_NOT_FOUND", f"找不到规则 {rule_id}")
    target = str(new_status or "").strip().upper()
    if target not in catalog.STATUSES:
        _fail(422, "RULE_STATUS_INVALID", f"未知目标状态 {new_status!r}")
    if target not in catalog.ALLOWED_TRANSITIONS.get(row.status, ()):
        _fail(422, "RULE_TRANSITION_INVALID",
              f"规则状态不允许从 {row.status} 迁移到 {target}",
              from_status=row.status, to_status=target)
    if target == "VALIDATED":
        definition = _json_or(row.definition_json, {})
        if not definition.get("effect_key"):
            _fail(422, "RULE_DEFINITION_INVALID", "缺少可验证的规则定义")
        if not _json_or(row.evidence_json, []) and not row.source_reference:
            _fail(422, "RULE_EVIDENCE_REQUIRED", "进入 VALIDATED 前必须提供来源证据")
    if target == "APPROVED":
        if row.status != "VALIDATED":
            _fail(422, "RULE_REQUIRES_VALIDATION", "必须先通过 VALIDATED 才能 APPROVED")
        row.approval_status = "APPROVED"
    if target == "DEPRECATED":
        row.approval_status = "DEPRECATED"
    row.status = target
    db.commit()
    db.refresh(row)
    return row


def list_rules(db: Session, *, domain: str | None = None, severity: str | None = None,
               status: str | None = None, active_only: bool = False) -> list[Rc2Rule]:
    ensure_catalog(db)
    q = db.query(Rc2Rule)
    if domain:
        q = q.filter(Rc2Rule.rule_domain == domain)
    if severity:
        q = q.filter(Rc2Rule.severity == severity.upper())
    if status:
        q = q.filter(Rc2Rule.status == status.upper())
    rows = q.order_by(Rc2Rule.rule_id, Rc2Rule.rule_version).all()
    latest: dict[str, Rc2Rule] = {}
    for row in rows:
        current = latest.get(row.rule_id)
        if current is None or row.rule_version > current.rule_version:
            latest[row.rule_id] = row
    out = list(latest.values())
    if active_only:
        out = [r for r in out if r.status == "APPROVED"]
    return sorted(out, key=lambda r: (r.rule_domain, r.rule_id))


# ---------------------------------------------------------------------------
# evaluation engine
# ---------------------------------------------------------------------------

def _get_field(source: dict[str, Any], field: str) -> tuple[bool, Any]:
    if field in source:
        return True, source[field]
    return False, None


def _eval_condition(cond: dict[str, Any], source: dict[str, Any]) -> bool | None:
    """True / False, or None when the required evidence field is missing."""
    field = str(cond.get("field") or "")
    op = str(cond.get("op") or "eq").lower()
    exists, actual = _get_field(source, field)
    if op == "exists":
        return exists and actual is not None and actual != [] and actual != ""
    if op == "not_exists":
        return not exists or actual is None
    if not exists or actual is None:
        return None
    expected = cond.get("value")
    try:
        if op == "eq":
            return actual == expected
        if op == "ne":
            return actual != expected
        if op == "in":
            return actual in (expected or [])
        if op == "not_in":
            return actual not in (expected or [])
        if op == "gte":
            return float(actual) >= float(expected)
        if op == "lte":
            return float(actual) <= float(expected)
        if op == "gt":
            return float(actual) > float(expected)
        if op == "lt":
            return float(actual) < float(expected)
        if op == "truthy":
            return bool(actual)
        if op == "falsy":
            return not bool(actual)
    except (TypeError, ValueError):
        return None
    return None


def _eval_conditions(conds: list[dict[str, Any]], source: dict[str, Any]) -> tuple[bool, list[dict]]:
    """Return (all_true, unknown_conditions).  Missing evidence yields unknown."""
    unknown: list[dict] = []
    for cond in conds or []:
        result = _eval_condition(cond, source)
        if result is None:
            unknown.append(cond)
            return False, unknown
        if result is False:
            return False, []
    return True, []


def _applies(rule: Rc2Rule, package: dict[str, Any], context: dict[str, Any],
             now: datetime) -> tuple[bool, bool, list[dict]]:
    """Return (applicable, unresolved_unknown, unknown_details)."""
    if rule.effective_from and now < rule.effective_from:
        return False, False, []
    if rule.effective_until and now > rule.effective_until:
        return False, False, []
    applicability = _json_or(rule.applicability_json, {})
    if not isinstance(applicability, dict):
        return True, False, []
    codes = applicability.get("container_codes")
    if codes:
        container_code = str(context.get("container_code") or "")
        if container_code not in [str(c) for c in codes]:
            return False, False, []
    scope = rule.customer_scope
    if scope and str(context.get("customer_scope") or context.get("customer_id") or "") != str(scope):
        return False, False, []
    cargo_fields = applicability.get("cargo_fields") or []
    if cargo_fields:
        ok, unknown = _eval_conditions(cargo_fields, package)
        if unknown:
            # The rule may apply but the evidence to decide is missing: keep UNKNOWN.
            return False, True, unknown
        if not ok:
            return False, False, []
    return True, False, []


def _dynamic_value(rule: Rc2Rule, package: dict[str, Any], context: dict[str, Any]) -> Any:
    definition = _json_or(rule.definition_json, {})
    value = definition.get("effect_value")
    if value is not None:
        return value
    key = str(definition.get("effect_key") or "")
    mapping = {
        "stacking.max_layers": "max_stack_layers",
        "stacking.max_top_load_kg": "max_top_load_kg",
        "stacking.forbid_top_of": "forbid_stacked_on",
        "stacking.bearing_zones": "top_load_zones",
        "weight.max_payload_kg": "max_payload_kg",
    }
    field = mapping.get(key)
    if field and package.get(field) is not None:
        return package.get(field)
    if field and context.get(field) is not None:
        return context.get(field)
    params = _json_or(rule.parameters_json, {})
    if key in ("stacking.min_support_ratio", "spatial.min_gap_mm"):
        return package.get("required_support_ratio", params.get("default_support_ratio", params.get("default_min_gap_mm")))
    return None


def _rule_ref(row: Rc2Rule) -> dict[str, Any]:
    return {
        "rule_id": row.rule_id,
        "rule_version": row.rule_version,
        "rule_name": row.rule_name,
        "rule_domain": row.rule_domain,
        "severity": row.severity,
        "source_type": row.source_type,
        "source_reference": row.source_reference,
        "evidence": _json_or(row.evidence_json, []),
        "implementation_status": row.implementation_status,
        "content_hash": rule_view(row)["content_hash"],
    }


def _approved_exception(context: dict[str, Any], rule_id: str, cargo_id: str) -> bool:
    exceptions = context.get("approved_exceptions") or []
    for ex in exceptions:
        if not isinstance(ex, dict):
            continue
        if str(ex.get("rule_id") or "") != rule_id:
            continue
        target = str(ex.get("cargo_id") or "*")
        if target in ("*", cargo_id) and (ex.get("reason") or ex.get("evidence")):
            return True
    return False


def _base_unknowns(package: dict[str, Any]) -> list[dict[str, Any]]:
    """Missing evidence that must remain UNKNOWN (never auto-passed)."""
    out: list[dict[str, Any]] = []
    cid = str(package.get("cargo_id") or package.get("package_id") or "")
    stackable = package.get("stackable")
    known = package.get("stackable_known")
    if stackable is None and not known:
        out.append({
            "code": "STACKABILITY_UNKNOWN", "cargo_id": cid,
            "message": "未声明是否可堆码：按 UNKNOWN 处理，不得推定允许在其上方堆码",
        })
    may_bear = stackable is not False
    has_top = (package.get("max_top_load_kg") is not None
               or package.get("declared_top_load_kg") is not None)
    bearing_known = bool(package.get("top_load_bearing_known"))
    if may_bear and not has_top and not bearing_known:
        out.append({
            "code": "TOP_LOAD_UNKNOWN", "cargo_id": cid,
            "message": "缺少顶部允许承载信息：不得推定为可承重，需补充证据或按条件性处理",
        })
    return out


def evaluate(db: Session, packages: list[dict[str, Any]],
             context: dict[str, Any] | None = None, *,
             persist: bool = False, operator: str | None = None) -> dict[str, Any]:
    """Compile applicable rules into constraints / objectives / advisories."""
    context = dict(context or {})
    ensure_catalog(db)
    now = _utcnow()
    rows = (
        db.query(Rc2Rule).filter(Rc2Rule.status == "APPROVED")
        .order_by(Rc2Rule.rule_id, Rc2Rule.rule_version).all()
    )
    latest: dict[str, Rc2Rule] = {}
    for row in rows:
        prev = latest.get(row.rule_id)
        if prev is None or row.rule_version > prev.rule_version:
            latest[row.rule_id] = row
    active_rules = list(latest.values())

    hard_constraints: list[dict[str, Any]] = []
    conditional_requirements: list[dict[str, Any]] = []
    objectives: list[dict[str, Any]] = []
    advisories: list[dict[str, Any]] = []
    unknowns: list[dict[str, Any]] = []
    hard_violations: list[dict[str, Any]] = []
    conditional_flags: list[dict[str, Any]] = []
    fired: dict[str, dict[str, Any]] = {}
    considered: list[Rc2Rule] = []

    for package in packages:
        cid = str(package.get("cargo_id") or package.get("package_id") or "")
        unknowns.extend(_base_unknowns(package))
        for rule in active_rules:
            applicable, unresolved, unknown_conditions = _applies(rule, package, context, now)
            if unresolved:
                for cond in unknown_conditions:
                    unknowns.append({
                        "code": "PRECONDITION_EVIDENCE_MISSING", "rule_id": rule.rule_id,
                        "cargo_id": cid, "field": cond.get("field"),
                        "message": f"规则 {rule.rule_id} 的判定字段 {cond.get('field')} 缺失，保持 UNKNOWN",
                    })
                continue
            if not applicable:
                continue
            considered.append(rule)
            definition = _json_or(rule.definition_json, {})
            pre_ok, pre_unknown = _eval_conditions(_json_or(rule.preconditions_json, []), package)
            if pre_unknown:
                for cond in pre_unknown:
                    unknowns.append({
                        "code": "PRECONDITION_EVIDENCE_MISSING", "rule_id": rule.rule_id,
                        "cargo_id": cid, "field": cond.get("field"),
                        "message": f"规则 {rule.rule_id} 前置条件缺少 {cond.get('field')}，保持 UNKNOWN",
                    })
                continue
            if not pre_ok:
                continue

            ref = _rule_ref(rule)
            fired[rule.rule_id] = ref
            value = _dynamic_value(rule, package, context)
            effect_key = str(definition.get("effect_key") or "")
            message = str(definition.get("message") or rule.rule_name)
            output = {
                **ref, "cargo_id": cid, "effect_key": effect_key,
                "effect_value": value, "message": message,
            }
            # Direct prohibition checks (e.g. fragile cargo declared stackable).
            forbidden = definition.get("forbidden_when") or []
            violated = False
            if forbidden:
                bad, bad_unknown = _eval_conditions(forbidden, package)
                if bad:
                    violated = True
                elif bad_unknown:
                    unknowns.append({
                        "code": "RULE_EVIDENCE_MISSING", "rule_id": rule.rule_id,
                        "cargo_id": cid,
                        "message": f"规则 {rule.rule_id} 的禁止条件证据不足，保持 UNKNOWN",
                    })

            if rule.severity == "HARD":
                if value is None and effect_key not in (
                    "spatial.container_envelope", "spatial.door_clearance",
                    "spatial.boundary", "customer.extra_constraints",
                    "weight.max_payload_kg",
                ):
                    unknowns.append({
                        "code": "RULE_PARAMETER_UNRESOLVED", "rule_id": rule.rule_id,
                        "cargo_id": cid,
                        "message": f"规则 {rule.rule_id} 的约束值无法从货物/上下文解析，保持 UNKNOWN",
                    })
                    continue
                hard_constraints.append(output)
                if violated:
                    hard_violations.append({**output, "violation": "HARD_FORBIDDEN"})
                if effect_key == "weight.max_payload_kg":
                    limit = value
                    total = sum(float(p.get("gross_weight_kg") or p.get("weight_kg") or p.get("planning_mass_kg") or 0)
                                for p in packages)
                    if limit is not None and total > float(limit):
                        hard_violations.append({**output, "violation": "PAYLOAD_EXCEEDED",
                                                "total_weight_kg": total, "limit_kg": float(limit)})
            elif rule.severity == "CONDITIONAL":
                if violated:
                    if _approved_exception(context, rule.rule_id, cid):
                        conditional_requirements.append({
                            **output, "status": "RESOLVED_BY_APPROVED_EXCEPTION",
                        })
                    else:
                        conditional_flags.append({**output, "flag": "CONDITIONALLY_FORBIDDEN"})
                conditional_requirements.append(output)
            elif rule.severity == "SOFT":
                objectives.append({
                    **output,
                    "direction": definition.get("objective_direction", "maximize"),
                    "weight": float(definition.get("objective_weight", 0.5) or 0.5),
                })
            else:  # ADVISORY
                advisories.append(output)

    # Conflict detection: same effect_key, same scope, incompatible HARD values.
    hard_by_key: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for item in hard_constraints:
        key = (str(item.get("cargo_id")), str(item.get("effect_key")))
        hard_by_key.setdefault(key, []).append(item)
    conflicts: list[dict[str, Any]] = []
    conflicting_rules: set[str] = set()
    for (cid, effect_key), items in hard_by_key.items():
        if len(items) < 2:
            continue
        values = {_dumps(i.get("effect_value")) for i in items}
        if len(values) > 1:
            conflict = {
                "code": "HARD_RULE_CONFLICT",
                "scope": cid,
                "effect_key": effect_key,
                "values": sorted(values),
                "rules": [{"rule_id": i["rule_id"], "rule_version": i["rule_version"],
                           "effect_value": i.get("effect_value")} for i in items],
                "message": "两条强制规则在同一作用域给出不兼容约束；系统不擅自选择其中一条",
            }
            conflicts.append(conflict)
            conflicting_rules.update(i["rule_id"] for i in items)
    if conflicts:
        # Conflicting HARD constraints are excluded from solver input.
        hard_constraints = [i for i in hard_constraints if i["rule_id"] not in conflicting_rules]

    # Approved expert knowledge contributes advisory messages only.
    expert_rows = (
        db.query(Rc2ExpertEntry).filter(Rc2ExpertEntry.status == "APPROVED").all()
    )
    for entry in expert_rows:
        types = _json_or(entry.cargo_types_json, [])
        if types:
            names = {
                str(p.get(key) or "")
                for p in packages
                for key in ("cargo_type_id", "sku_code", "cargo_name", "cargo_id")
            }
            if not (set(map(str, types)) & names):
                continue
        advisories.append({
            "rule_id": f"EXPERT-{entry.id[:8]}",
            "rule_version": entry.version,
            "rule_name": entry.title,
            "rule_domain": "customer_expert_knowledge",
            "severity": "ADVISORY",
            "source_type": "EXPERT",
            "source_reference": entry.confirmed_by or "Expert Knowledge Library",
            "message": entry.recommended_action or entry.description,
            "cargo_id": "*",
            "effect_key": "expert.advisory",
            "effect_value": None,
        })

    if conflicts:
        status = "CONFLICT"
    elif hard_violations:
        status = "VIOLATION"
    elif unknowns or conditional_flags:
        status = "CONDITIONAL"
    else:
        status = "OK"

    unique_considered = {r.rule_id: r for r in considered}
    rule_refs = [_rule_ref(r) for r in sorted(unique_considered.values(), key=lambda r: r.rule_id)]
    packages_fingerprint = _sha(packages)
    outputs = {
        "hard_constraints": hard_constraints,
        "conditional_requirements": conditional_requirements,
        "optimization_objectives": objectives,
        "advisory_messages": advisories,
        "hard_violations": hard_violations,
        "conditional_flags": conditional_flags,
    }
    snapshot_core = {
        "schema": SCHEMA_VERSION,
        "status": status,
        "container_code": context.get("container_code"),
        "customer_scope": context.get("customer_scope") or context.get("customer_id"),
        "packages_fingerprint": packages_fingerprint,
        "rules": [{k: r[k] for k in ("rule_id", "rule_version", "severity", "content_hash")}
                  for r in rule_refs],
        "fired_rules": [{k2: fired[k][k2] for k2 in ("rule_id", "rule_version", "content_hash")}
                        for k in sorted(fired)],
        "outputs": outputs,
        "conflicts": conflicts,
        "unknowns": unknowns,
    }
    snapshot_hash = _sha(snapshot_core)
    result = {
        **snapshot_core,
        "snapshot_hash": snapshot_hash,
        "is_authoritative": False,
        "authority_note": "规则中心只编译约束/目标/建议；最终合法性由独立 Validator 判定",
        "snapshot_id": None,
        "persisted": False,
    }
    if persist or context.get("persist_snapshot"):
        row = Rc2RuleSnapshot(
            snapshot_hash=snapshot_hash, status=status,
            container_code=context.get("container_code"),
            customer_scope=context.get("customer_scope") or context.get("customer_id"),
            packages_fingerprint=packages_fingerprint,
            rule_refs_json=_dumps(rule_refs),
            outputs_json=_dumps(outputs),
            conflicts_json=_dumps(conflicts),
            unknowns_json=_dumps(unknowns),
            created_by=operator,
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        result["snapshot_id"] = row.id
        result["persisted"] = True
    return result


def get_snapshot(db: Session, snapshot_id: str) -> dict[str, Any]:
    row = db.get(Rc2RuleSnapshot, snapshot_id)
    if row is None:
        _fail(404, "RULE_SNAPSHOT_NOT_FOUND", f"找不到规则快照 {snapshot_id}")
    return {
        "snapshot_id": row.id,
        "snapshot_hash": row.snapshot_hash,
        "status": row.status,
        "container_code": row.container_code,
        "customer_scope": row.customer_scope,
        "packages_fingerprint": row.packages_fingerprint,
        "rules": _json_or(row.rule_refs_json, []),
        "outputs": _json_or(row.outputs_json, {}),
        "conflicts": _json_or(row.conflicts_json, []),
        "unknowns": _json_or(row.unknowns_json, []),
        "is_authoritative": False,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }
