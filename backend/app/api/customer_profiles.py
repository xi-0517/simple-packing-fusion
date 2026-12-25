"""Customer rule profiles and multi-container evaluation API."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import desc
from sqlalchemy.orm import Session

from app.api.common import envelope
from app.db.session import get_db
from app.models.entities import CustomerRuleProfile
from app.services.loading import condition_library
from app.services.loading.customer_rules import validate_rule
from app.services.loading.manifest import CargoPackage
from app.services.loading.multi_container import plan_multi_container
from app.services.loading.strategy_modes import (
    enforce_experiment_permission, resolve_strategy_mode,
)

from app.services import auth as quote_auth
profiles_router = APIRouter(dependencies=[Depends(quote_auth.module_guard_any(("customer-rules", "loading")))])
RESOURCE = Path(__file__).resolve().parents[1] / "resources" / "sample_customer_profile.json"


class ProfileCreate(BaseModel):
    customer_id: str | None = None
    name: str = Field(min_length=1, max_length=255)
    aliases: list[str] = Field(default_factory=list)
    rules: list[dict] = Field(default_factory=list)
    defaults: dict = Field(default_factory=dict)
    objectives: list[str] = Field(default_factory=list)
    validation: dict = Field(default_factory=dict)


class ProfileUpdate(BaseModel):
    name: str | None = None
    aliases: list[str] | None = None
    rules: list[dict] | None = None
    defaults: dict | None = None
    objectives: list[str] | None = None
    validation: dict | None = None
    enabled: bool | None = None


class ExplainRequest(BaseModel):
    packages: list[dict] = Field(default_factory=list)


class MultiPlanRequest(BaseModel):
    packages: list[dict] = Field(min_length=1)
    container_codes: list[str] | None = None
    #: Per-slot dimensions.  Each entry may be a bare code or a slot dict with its
    #: own length/width/height/corner height; a slot's numbers always win over the
    #: preset its code points at.
    slots: list[dict | str] | None = None
    strategy: dict | None = None
    #: Footer declarations from the import step, so a re-solve still reconciles
    #: each container against what the deck actually declared.
    weight_audit: dict | None = None
    #: Packing conditions for this run, compiled into solver keys below.  They
    #: apply to every container position until per-slot scoping lands; the
    #: response says which conditions were used rather than leaving it implicit.
    conditions: list[dict] | None = None
    #: The parsed workbook row scan.  Without it the per-container quality
    #: report cannot see file-level facts (a formula with no cached value), and
    #: the plan says so explicitly instead of looking as though it checked.
    rows: list[dict] = Field(default_factory=list)
    #: V3.0 P1: opt-in multi-strategy candidate optimization, applied PER
    #: container (never changing the specified container count).  Default False
    #: keeps the existing multi-container path byte-for-byte unchanged.
    candidate_optimization: bool = False
    candidate_optimization_options: dict | None = None
    #: V3.0 P4: production / shadow / experiment, applied per container.
    #: Non-production modes require loading-experiments write access.
    strategy_mode: str = "production"


def _payload(row: CustomerRuleProfile) -> dict:
    return {
        "profile_id": row.id, "customer_id": row.customer_id, "name": row.name,
        "version": row.version, "aliases": json.loads(row.aliases_json or "[]"),
        "rules": json.loads(row.rules_json or "[]"),
        "defaults": json.loads(row.defaults_json or "{}"),
        "objectives": json.loads(row.objectives_json or "[]"),
        "validation": json.loads(row.validation_json or "{}"),
        "enabled": row.enabled,
        "last_used_at": row.last_used_at.isoformat() if row.last_used_at else None,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def _validate_rules(rules: list[dict]) -> list[dict]:
    errors = []
    for rule in rules:
        rule_errors = validate_rule(rule)
        if rule_errors:
            errors.append({"rule_id": rule.get("rule_id"), "errors": rule_errors})
    return errors


def _create_version(db: Session, base: CustomerRuleProfile | None, payload: dict) -> CustomerRuleProfile:
    name = payload.get("name") or (base.name if base else "")
    customer_id = payload.get("customer_id", base.customer_id if base else None)
    prior = db.query(CustomerRuleProfile).filter(
        CustomerRuleProfile.name == name,
        CustomerRuleProfile.customer_id == customer_id,
    ).order_by(desc(CustomerRuleProfile.version)).first()
    version = (prior.version + 1) if prior else 1
    if prior:
        db.query(CustomerRuleProfile).filter(
            CustomerRuleProfile.name == name,
            CustomerRuleProfile.customer_id == customer_id,
            CustomerRuleProfile.enabled.is_(True),
        ).update({CustomerRuleProfile.enabled: False})
    row = CustomerRuleProfile(
        customer_id=customer_id, name=name, version=version,
        aliases_json=json.dumps(payload.get("aliases", []), ensure_ascii=False),
        rules_json=json.dumps(payload.get("rules", []), ensure_ascii=False),
        defaults_json=json.dumps(payload.get("defaults", {}), ensure_ascii=False),
        objectives_json=json.dumps(payload.get("objectives", []), ensure_ascii=False),
        validation_json=json.dumps(payload.get("validation", {}), ensure_ascii=False),
        enabled=bool(payload.get("enabled", True)),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


@profiles_router.get("/loading/customer-profiles")
def list_profiles(request: Request, customer_id: str | None = None,
                  active_only: bool = True, db: Session = Depends(get_db)):
    query = db.query(CustomerRuleProfile)
    if customer_id:
        query = query.filter(CustomerRuleProfile.customer_id == customer_id)
    if active_only:
        query = query.filter(CustomerRuleProfile.enabled.is_(True))
    rows = query.order_by(desc(CustomerRuleProfile.updated_at)).all()
    return envelope(request, [_payload(row) for row in rows])


@profiles_router.post("/loading/customer-profiles", status_code=201, dependencies=[Depends(quote_auth.optional_write)])
def create_profile(payload: ProfileCreate, request: Request, db: Session = Depends(get_db)):
    errors = _validate_rules(payload.rules)
    if errors:
        raise HTTPException(status_code=422, detail={"code": "INVALID_RULE", "errors": errors})
    row = _create_version(db, None, payload.model_dump())
    return envelope(request, _payload(row))


@profiles_router.get("/loading/customer-profiles/{profile_id}")
def get_profile(profile_id: str, request: Request, db: Session = Depends(get_db)):
    row = db.get(CustomerRuleProfile, profile_id)
    if not row:
        raise HTTPException(status_code=404, detail={"code": "PROFILE_NOT_FOUND"})
    return envelope(request, _payload(row))


@profiles_router.put("/loading/customer-profiles/{profile_id}", dependencies=[Depends(quote_auth.optional_write)])
def update_profile(profile_id: str, payload: ProfileUpdate, request: Request,
                   db: Session = Depends(get_db)):
    base = db.get(CustomerRuleProfile, profile_id)
    if not base:
        raise HTTPException(status_code=404, detail={"code": "PROFILE_NOT_FOUND"})
    merged = _payload(base)
    data = payload.model_dump(exclude_none=True)
    merged.update(data)
    errors = _validate_rules(merged.get("rules", []))
    if errors:
        raise HTTPException(status_code=422, detail={"code": "INVALID_RULE", "errors": errors})
    row = _create_version(db, base, merged)
    return envelope(request, _payload(row))


@profiles_router.delete("/loading/customer-profiles/{profile_id}", dependencies=[Depends(quote_auth.optional_write)])
def disable_profile(profile_id: str, request: Request, db: Session = Depends(get_db)):
    row = db.get(CustomerRuleProfile, profile_id)
    if not row:
        raise HTTPException(status_code=404, detail={"code": "PROFILE_NOT_FOUND"})
    row.enabled = False
    db.commit()
    return envelope(request, {"profile_id": profile_id, "enabled": False})


@profiles_router.get("/loading/customer-profiles/{profile_id}/versions")
def profile_versions(profile_id: str, request: Request, db: Session = Depends(get_db)):
    base = db.get(CustomerRuleProfile, profile_id)
    if not base:
        raise HTTPException(status_code=404, detail={"code": "PROFILE_NOT_FOUND"})
    rows = db.query(CustomerRuleProfile).filter(
        CustomerRuleProfile.name == base.name,
        CustomerRuleProfile.customer_id == base.customer_id,
    ).order_by(desc(CustomerRuleProfile.version)).all()
    return envelope(request, [_payload(row) for row in rows])


@profiles_router.get("/loading/customer-profiles/{profile_id}/export")
def export_profile(profile_id: str, request: Request, db: Session = Depends(get_db)):
    row = db.get(CustomerRuleProfile, profile_id)
    if not row:
        raise HTTPException(status_code=404, detail={"code": "PROFILE_NOT_FOUND"})
    return envelope(request, _payload(row))


@profiles_router.post("/loading/customer-profiles/import", status_code=201, dependencies=[Depends(quote_auth.optional_write)])
def import_profile(payload: dict, request: Request, db: Session = Depends(get_db)):
    rules = payload.get("rules") or []
    errors = _validate_rules(rules)
    if errors:
        raise HTTPException(status_code=422, detail={"code": "INVALID_RULE", "errors": errors})
    row = _create_version(db, None, {
        "name": payload.get("name") or "Imported profile",
        "customer_id": payload.get("customer_id"),
        "aliases": payload.get("aliases") or [],
        "rules": rules, "defaults": payload.get("defaults") or {},
        "objectives": payload.get("objectives") or [],
        "validation": payload.get("validation") or {},
    })
    return envelope(request, _payload(row))


@profiles_router.post("/loading/customer-profiles/seed-sample", status_code=201, dependencies=[Depends(quote_auth.optional_write)])
def seed_sample(request: Request, db: Session = Depends(get_db)):
    data = json.loads(RESOURCE.read_text(encoding="utf-8"))
    row = _create_version(db, None, {
        "name": data["name"], "customer_id": None,
        "aliases": data.get("aliases", []), "rules": data.get("rules", []),
        "defaults": data.get("defaults", {}), "objectives": data.get("objectives", []),
    })
    return envelope(request, _payload(row))


@profiles_router.post("/loading/customer-profiles/{profile_id}/explain", dependencies=[Depends(quote_auth.optional_write)])
def explain_profile(profile_id: str, payload: ExplainRequest, request: Request,
                    db: Session = Depends(get_db)):
    row = db.get(CustomerRuleProfile, profile_id)
    if not row:
        raise HTTPException(status_code=404, detail={"code": "PROFILE_NOT_FOUND"})
    from app.services.loading.multi_container import _apply_constraints
    packages = [_package(p) for p in payload.packages]
    _, explanations, conflicts = _apply_constraints(packages, _payload(row))
    return envelope(request, {"explanations": explanations, "conflicts": conflicts})


@profiles_router.post("/loading/customer-profiles/{profile_id}/plan", dependencies=[Depends(quote_auth.optional_write)])
def plan_profile(profile_id: str, payload: MultiPlanRequest, request: Request,
                 db: Session = Depends(get_db),
                 user=Depends(quote_auth.get_optional_user)):
    row = db.get(CustomerRuleProfile, profile_id)
    if not row:
        raise HTTPException(status_code=404, detail={"code": "PROFILE_NOT_FOUND"})
    profile = _payload(row)
    packages = [_package(p) for p in payload.packages]
    try:
        strategy = condition_library.compile_strategy(payload.strategy, payload.conditions)
    except condition_library.ConditionSetError as exc:
        raise HTTPException(status_code=422, detail=exc.to_dict()) from exc
    # V3.0 P4 opt-in travels inside strategy_options; each container's plan is
    # compared/optimized independently by build_plan, never adding containers.
    mode = resolve_strategy_mode(payload.strategy_mode, payload.candidate_optimization)
    enforce_experiment_permission(mode, user)
    if mode != "production":
        strategy = dict(strategy or {})
        strategy["strategy_mode"] = mode
        strategy["candidate_optimization"] = True
        if payload.candidate_optimization_options:
            strategy["candidate_optimization_options"] = payload.candidate_optimization_options
    try:
        result = plan_multi_container(
            packages, payload.container_codes, strategy, profile,
            weight_audit=payload.weight_audit, slots=payload.slots,
            rows=payload.rows,
        )
    except condition_library.ConditionSetError as exc:
        # A condition naming a container position that does not exist is a bad
        # request, not an engine crash.  The library explains which label it was.
        raise HTTPException(status_code=422, detail=exc.to_dict()) from exc
    row.last_used_at = datetime.now(timezone.utc)
    db.commit()
    # Only when conditions were sent: an older caller must not start seeing an
    # empty list and conclude the run was condition-free by design.
    if payload.conditions is not None:
        result["conditions"] = list((strategy or {}).get("conditions") or [])
        result["strategy_code_source"] = (strategy or {}).get("strategy_code_source")
        result["condition_overrides"] = list((strategy or {}).get("condition_overrides") or [])
    result["profile_snapshot"] = profile
    result["profile_id"] = row.id
    result["profile_version"] = row.version
    return envelope(request, result)


def _package(data: dict) -> CargoPackage:
    allowed = CargoPackage.__dataclass_fields__.keys()
    payload = {k: v for k, v in data.items() if k in allowed}
    payload.setdefault("net_weight_kg", None)
    payload.setdefault("quantity", 1)
    payload.setdefault("package_count", 1)
    return CargoPackage(**payload)
