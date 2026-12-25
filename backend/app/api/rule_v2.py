"""CR-01 Rule Center V2 HTTP surface (``/rule-center/v2/*``).

Additive to the V4.4 ``/rule-center/*`` routes: nothing here mutates the old
rule-set tables.  All rule outputs are advisory inputs to the solver; the
independent Validator remains the sole authority on final plan legality
(``is_authoritative`` is always ``false``).
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.api.common import envelope
from app.db.session import get_db
from app.services import auth as quote_auth
from app.services.rule_v2 import catalog, engine, knowledge
from app.services.rule_v2.report import build_center_report

rule_v2_router = APIRouter(
    prefix="/rule-center/v2",
    dependencies=[Depends(quote_auth.module_guard("simple-packing"))],
)


def _operator(user: Any, supplied: str | None = None) -> str | None:
    if user is not None:
        name = getattr(user, "username", None) or getattr(user, "email", None)
        if name and str(name).strip():
            return str(name).strip()
    text = (supplied or "").strip()
    return text or None


class RuleIn(BaseModel):
    rule_id: str = ""
    rule_name: str = ""
    rule_domain: str = ""
    severity: str = "ADVISORY"
    status: str = "DRAFT"
    applicability: dict = Field(default_factory=dict)
    preconditions: list[dict] = Field(default_factory=list)
    parameters: dict = Field(default_factory=dict)
    definition: dict = Field(default_factory=dict)
    source_type: str = "UNSPECIFIED"
    source_reference: str = ""
    evidence: list[dict] = Field(default_factory=list)
    jurisdiction: str | None = None
    customer_scope: str | None = None
    effective_from: str | None = None
    effective_until: str | None = None
    approval_status: str = "UNAPPROVED"
    override_policy: dict = Field(default_factory=dict)
    implementation_status: str = "IMPLEMENTED"
    operator: str | None = None


class TransitionIn(BaseModel):
    new_status: str = ""
    version: int | None = None
    note: str | None = None
    operator: str | None = None


class EvaluateIn(BaseModel):
    packages: list[dict] = Field(default_factory=list)
    context: dict = Field(default_factory=dict)
    persist: bool = False
    operator: str | None = None


class ExpertIn(BaseModel):
    title: str = ""
    cargo_types: list[str] = Field(default_factory=list)
    scenario: str = ""
    description: str = ""
    recommended_action: str = ""
    success_cases: list[dict] = Field(default_factory=list)
    failure_cases: list[dict] = Field(default_factory=list)
    evidence_refs: list[str] = Field(default_factory=list)
    severity_hint: str = "ADVISORY"
    operator: str | None = None


class ExpertConfirmIn(BaseModel):
    confirmed_by: str = ""
    status: str = "VALIDATED"
    evidence_refs: list[str] = Field(default_factory=list)
    success_cases: list[dict] = Field(default_factory=list)


class ExpertPromoteIn(BaseModel):
    severity: str = "SOFT"
    operator: str | None = None


class CaseIn(BaseModel):
    case_key: str = ""
    source: str = "MANUAL"
    original_plan: dict = Field(default_factory=dict)
    final_plan: dict = Field(default_factory=dict)
    manual_changes: list[dict] = Field(default_factory=list)
    unplaced_reasons: list[dict] = Field(default_factory=list)
    triggered_rules: list[str] = Field(default_factory=list)
    validator_result: dict = Field(default_factory=dict)
    user_feedback: str | None = None
    verification_status: str = "UNVERIFIED"


def _http_error(exc: Exception) -> HTTPException:
    if isinstance(exc, HTTPException):
        return exc
    if isinstance(exc, ValueError):
        return HTTPException(422, detail={"code": "RULE_V2_INVALID", "message": str(exc)})
    return HTTPException(400, detail={"code": "RULE_V2_ERROR",
                                      "message": f"{type(exc).__name__}: {exc}"})


# ---------------------------------------------------------------------------
# catalog / metadata
# ---------------------------------------------------------------------------

@rule_v2_router.get("/catalog")
def rule_v2_catalog(request: Request, db=Depends(get_db)):
    try:
        rows = engine.list_rules(db)
        return envelope(request, {
            "schema_version": engine.SCHEMA_VERSION,
            "rule_domains": [
                {"key": key, "label": catalog.DOMAIN_LABELS.get(key, key)}
                for key in catalog.RULE_DOMAINS
            ],
            "severities": list(catalog.SEVERITIES),
            "severity_rank": catalog.SEVERITY_RANK,
            "statuses": list(catalog.STATUSES),
            "allowed_transitions": {
                k: list(v) for k, v in catalog.ALLOWED_TRANSITIONS.items()
            },
            "source_types": list(catalog.SOURCE_TYPES),
            "implementation_statuses": list(catalog.IMPLEMENTATION_STATUSES),
            "rules": [engine.rule_view(r) for r in rows],
            "summary": build_center_report([engine.rule_view(r) for r in rows]),
        })
    except Exception as exc:  # pragma: no cover - defensive envelope
        raise _http_error(exc)
    finally:
        db.close()


@rule_v2_router.get("/rules")
def rule_v2_list_rules(request: Request, domain: str | None = None,
                       severity: str | None = None, status: str | None = None,
                       active_only: bool = False, db=Depends(get_db)):
    try:
        rows = engine.list_rules(db, domain=domain, severity=severity,
                                 status=status, active_only=active_only)
        return envelope(request, {"rules": [engine.rule_view(r) for r in rows],
                                  "count": len(rows)})
    except Exception as exc:
        raise _http_error(exc)
    finally:
        db.close()


@rule_v2_router.post("/rules", dependencies=[Depends(quote_auth.optional_write)])
def rule_v2_create_rule(payload: RuleIn, request: Request, db=Depends(get_db),
                        user: Any = Depends(quote_auth.get_optional_user)):
    body = payload.model_dump()
    operator = _operator(user, body.pop("operator", None))
    try:
        row = engine.create_rule(db, body, operator)
        return envelope(request, engine.rule_view(row))
    except Exception as exc:
        raise _http_error(exc)
    finally:
        db.close()


@rule_v2_router.get("/rules/{rule_id}")
def rule_v2_get_rule(rule_id: str, request: Request, version: int | None = None,
                     db=Depends(get_db)):
    try:
        rows = engine.list_rules(db)
        match = [r for r in rows if r.rule_id == rule_id]
        if not match:
            raise HTTPException(404, detail={"code": "RULE_NOT_FOUND",
                                             "message": f"找不到规则 {rule_id}"})
        return envelope(request, engine.rule_view(match[0]))
    except Exception as exc:
        raise _http_error(exc)
    finally:
        db.close()


@rule_v2_router.post("/rules/{rule_id}/versions",
                     dependencies=[Depends(quote_auth.optional_write)])
def rule_v2_new_version(rule_id: str, payload: RuleIn, request: Request,
                        db=Depends(get_db),
                        user: Any = Depends(quote_auth.get_optional_user)):
    body = payload.model_dump()
    operator = _operator(user, body.pop("operator", None))
    try:
        row = engine.add_rule_version(db, rule_id, body, operator)
        return envelope(request, engine.rule_view(row))
    except Exception as exc:
        raise _http_error(exc)
    finally:
        db.close()


@rule_v2_router.post("/rules/{rule_id}/transition",
                     dependencies=[Depends(quote_auth.optional_write)])
def rule_v2_transition(rule_id: str, payload: TransitionIn, request: Request,
                       db=Depends(get_db),
                       user: Any = Depends(quote_auth.get_optional_user)):
    operator = _operator(user, payload.operator)
    try:
        row = engine.transition_rule(db, rule_id, payload.version, payload.new_status,
                                     operator=operator, note=payload.note)
        return envelope(request, engine.rule_view(row))
    except Exception as exc:
        raise _http_error(exc)
    finally:
        db.close()


@rule_v2_router.post("/evaluate", dependencies=[Depends(quote_auth.optional_write)])
def rule_v2_evaluate(payload: EvaluateIn, request: Request, db=Depends(get_db),
                     user: Any = Depends(quote_auth.get_optional_user)):
    body = payload.model_dump()
    operator = _operator(user, body.get("operator"))
    try:
        result = engine.evaluate(db, body.get("packages") or [],
                                 body.get("context") or {},
                                 persist=bool(body.get("persist")), operator=operator)
        return envelope(request, result)
    except Exception as exc:
        raise _http_error(exc)
    finally:
        db.close()


@rule_v2_router.get("/snapshots/{snapshot_id}")
def rule_v2_snapshot(snapshot_id: str, request: Request, db=Depends(get_db)):
    try:
        return envelope(request, engine.get_snapshot(db, snapshot_id))
    except Exception as exc:
        raise _http_error(exc)
    finally:
        db.close()


# ---------------------------------------------------------------------------
# expert knowledge library
# ---------------------------------------------------------------------------

@rule_v2_router.get("/experts")
def rule_v2_list_experts(request: Request, status: str | None = None,
                         db=Depends(get_db)):
    try:
        rows = knowledge.list_expert_entries(db, status=status)
        return envelope(request, {"entries": [knowledge.expert_view(r) for r in rows]})
    except Exception as exc:
        raise _http_error(exc)
    finally:
        db.close()


@rule_v2_router.post("/experts", dependencies=[Depends(quote_auth.optional_write)])
def rule_v2_create_expert(payload: ExpertIn, request: Request, db=Depends(get_db),
                          user: Any = Depends(quote_auth.get_optional_user)):
    body = payload.model_dump()
    operator = _operator(user, body.pop("operator", None))
    try:
        row = knowledge.create_expert_entry(db, body, operator)
        return envelope(request, knowledge.expert_view(row))
    except Exception as exc:
        raise _http_error(exc)
    finally:
        db.close()


@rule_v2_router.post("/experts/{entry_id}/confirm",
                     dependencies=[Depends(quote_auth.optional_write)])
def rule_v2_confirm_expert(entry_id: str, payload: ExpertConfirmIn, request: Request,
                           db=Depends(get_db)):
    try:
        row = knowledge.confirm_expert_entry(
            db, entry_id, confirmed_by=payload.confirmed_by, status=payload.status,
            evidence_refs=payload.evidence_refs, success_cases=payload.success_cases)
        return envelope(request, knowledge.expert_view(row))
    except Exception as exc:
        raise _http_error(exc)
    finally:
        db.close()


@rule_v2_router.post("/experts/{entry_id}/promote",
                     dependencies=[Depends(quote_auth.optional_write)])
def rule_v2_promote_expert(entry_id: str, payload: ExpertPromoteIn, request: Request,
                           db=Depends(get_db),
                           user: Any = Depends(quote_auth.get_optional_user)):
    operator = _operator(user, payload.operator)
    try:
        row = knowledge.promote_expert_entry(db, entry_id, severity=payload.severity,
                                             operator=operator)
        return envelope(request, knowledge.expert_view(row))
    except Exception as exc:
        raise _http_error(exc)
    finally:
        db.close()


# ---------------------------------------------------------------------------
# historical case feedback
# ---------------------------------------------------------------------------

@rule_v2_router.post("/cases", dependencies=[Depends(quote_auth.optional_write)])
def rule_v2_create_case(payload: CaseIn, request: Request, db=Depends(get_db)):
    try:
        row = knowledge.create_case_record(db, payload.model_dump())
        return envelope(request, knowledge.case_view(row))
    except Exception as exc:
        raise _http_error(exc)
    finally:
        db.close()


@rule_v2_router.get("/cases/{case_id}")
def rule_v2_get_case(case_id: str, request: Request, db=Depends(get_db)):
    try:
        from app.models.rule_v2 import Rc2CaseRecord
        row = db.get(Rc2CaseRecord, case_id)
        if row is None:
            raise HTTPException(404, detail={"code": "CASE_NOT_FOUND",
                                             "message": "找不到案例记录"})
        return envelope(request, knowledge.case_view(row))
    except Exception as exc:
        raise _http_error(exc)
    finally:
        db.close()


@rule_v2_router.post("/cases/{case_id}/suggestions",
                     dependencies=[Depends(quote_auth.optional_write)])
def rule_v2_case_suggestions(case_id: str, request: Request, db=Depends(get_db)):
    """Derive PENDING_REVIEW suggestions. Never writes to ``rc2_rules``."""
    try:
        rows = knowledge.derive_suggestions(db, case_id)
        return envelope(request, {
            "case_id": case_id,
            "suggestions": [knowledge.suggestion_view(r) for r in rows],
            "rules_created": 0,
        })
    except Exception as exc:
        raise _http_error(exc)
    finally:
        db.close()
