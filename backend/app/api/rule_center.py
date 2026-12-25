"""V4.4 autonomous business rule centre HTTP surface.

Independent from the old JSON ``CustomerRuleProfile`` page: structured rules are
validated, compiled through the existing Rule Compiler, versioned append-only,
and can be tested against sample cargo without saving any formal Plan.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.api.common import envelope
from app.db.session import get_db
from app.services import auth as quote_auth
from app.services.rule_center import service as rc

rule_center_router = APIRouter(
    prefix="/rule-center",
    dependencies=[Depends(quote_auth.module_guard("simple-packing"))],
)


def _operator(user: Any, supplied: str | None) -> str | None:
    if user is not None:
        name = getattr(user, "username", None) or getattr(user, "display_name", None)
        if name and str(name).strip():
            return str(name).strip()
    text = (supplied or "").strip()
    return text or None


class RuleSetIn(BaseModel):
    name: str = ""
    description: str | None = None
    customer_name: str | None = None
    container_codes: list[str] = Field(default_factory=list)
    rules: list[dict] = Field(default_factory=list)
    enabled: bool = True
    note: str | None = None
    operator: str | None = None


class RuleSetVersionIn(BaseModel):
    name: str = ""
    description: str | None = None
    customer_name: str | None = None
    container_codes: list[str] = Field(default_factory=list)
    rules: list[dict] = Field(default_factory=list)
    enabled: bool = True
    note: str | None = None
    operator: str | None = None


class EnabledIn(BaseModel):
    enabled: bool
    operator: str | None = None


class RuleSetTestIn(BaseModel):
    packages: list[dict] = Field(default_factory=list)
    container_code: str = "40GP"
    run_solver: bool = False
    strategy: str = "ems"
    time_limit_s: float = 2.0
    max_attempts: int = 4
    operator: str | None = None


class CompilePreviewIn(BaseModel):
    name: str = "preview"
    description: str | None = None
    customer_name: str | None = None
    container_codes: list[str] = Field(default_factory=list)
    rules: list[dict] = Field(default_factory=list)
    enabled: bool = True


def _http_error(exc: Exception, *, not_found: bool = False) -> HTTPException:
    if isinstance(exc, LookupError):
        return HTTPException(404, detail={"code": "RULESET_NOT_FOUND", "message": str(exc)})
    if isinstance(exc, ValueError):
        return HTTPException(422, detail={"code": "RULESET_INVALID", "message": str(exc)})
    return HTTPException(400, detail={"code": "RULESET_ERROR", "message": f"{type(exc).__name__}: {exc}"})


@rule_center_router.get("/capabilities")
def rule_center_capabilities(request: Request):
    """Unified capability matrix: frontend / compiler / solver / validator."""
    from app.services.rule_center.capabilities import matrix_snapshot
    return envelope(request, matrix_snapshot())


class RuleBlocksCompileIn(BaseModel):
    block_ids: list[str] = Field(default_factory=list)
    name: str = "规则块组合预览"
    container_codes: list[str] = Field(default_factory=list)


@rule_center_router.get("/rule-blocks")
def rule_center_blocks(request: Request):
    """Selectable rule-block catalog with honest capability labels."""
    from app.services.rule_center.preferences import block_catalog
    return envelope(request, block_catalog())


@rule_center_router.post("/rule-blocks/compile")
def rule_center_blocks_compile(payload: RuleBlocksCompileIn, request: Request):
    """Generate real RuleDraft rows from selected blocks and compile them."""
    from app.services.rule_center.preferences import rules_from_blocks
    try:
        rules = rules_from_blocks(payload.block_ids)
        content = rc.validate_ruleset_content({
            "name": payload.name,
            "container_codes": payload.container_codes,
            "rules": rules,
        })
        return envelope(request, {
            "content": content,
            "compile": rc.compile_content(content),
            "is_authoritative_plan": False,
        })
    except Exception as exc:
        raise _http_error(exc)


@rule_center_router.post("/compile-preview")
def rule_center_compile_preview(payload: CompilePreviewIn, request: Request):
    try:
        content = rc.validate_ruleset_content(payload.model_dump())
        return envelope(request, {
            "content": content,
            "compile": rc.compile_content(content),
            "is_authoritative_plan": False,
        })
    except Exception as exc:
        raise _http_error(exc)


@rule_center_router.get("/rule-sets")
def rule_center_list(request: Request, db=Depends(get_db)):
    try:
        return envelope(request, {"rule_sets": rc.list_rulesets(db)})
    finally:
        db.close()


@rule_center_router.post("/rule-sets")
def rule_center_create(payload: RuleSetIn, request: Request, db=Depends(get_db),
                       user: Any = Depends(quote_auth.get_optional_user)):
    try:
        body = payload.model_dump()
        operator = _operator(user, body.pop("operator", None))
        return envelope(request, rc.create_ruleset(db, body, operator))
    except Exception as exc:
        raise _http_error(exc)
    finally:
        db.close()


@rule_center_router.get("/rule-sets/{ruleset_id}")
def rule_center_detail(ruleset_id: str, request: Request, db=Depends(get_db)):
    try:
        return envelope(request, rc.get_ruleset(db, ruleset_id))
    except Exception as exc:
        raise _http_error(exc)
    finally:
        db.close()


@rule_center_router.post("/rule-sets/{ruleset_id}/versions",
                         dependencies=[Depends(quote_auth.optional_write)])
def rule_center_append_version(ruleset_id: str, payload: RuleSetVersionIn, request: Request,
                               db=Depends(get_db),
                               user: Any = Depends(quote_auth.get_optional_user)):
    try:
        body = payload.model_dump()
        operator = _operator(user, body.pop("operator", None))
        return envelope(request, rc.append_version(db, ruleset_id, body, operator))
    except Exception as exc:
        raise _http_error(exc)
    finally:
        db.close()


@rule_center_router.post("/rule-sets/{ruleset_id}/enabled",
                         dependencies=[Depends(quote_auth.optional_write)])
def rule_center_set_enabled(ruleset_id: str, payload: EnabledIn, request: Request,
                            db=Depends(get_db),
                            user: Any = Depends(quote_auth.get_optional_user)):
    try:
        operator = _operator(user, payload.operator)
        return envelope(request, rc.set_enabled(db, ruleset_id, payload.enabled, operator))
    except Exception as exc:
        raise _http_error(exc)
    finally:
        db.close()


@rule_center_router.get("/rule-sets/{ruleset_id}/versions")
def rule_center_versions(ruleset_id: str, request: Request, db=Depends(get_db)):
    try:
        detail = rc.get_ruleset(db, ruleset_id, include_test_runs=False)
        return envelope(request, {"ruleset_id": ruleset_id, "versions": detail["versions"]})
    except Exception as exc:
        raise _http_error(exc)
    finally:
        db.close()


@rule_center_router.get("/rule-sets/{ruleset_id}/compiled")
def rule_center_compiled(ruleset_id: str, request: Request, db=Depends(get_db),
                         version: int | None = None):
    """Authoritative compile output for the selected version (read-only).

    Hybrid Solver consumes this exact response; REVIEW / UNSUPPORTED rules never
    appear in active_rule_ids, and a disabled ruleset emits no solver inputs.
    """
    try:
        return envelope(request, rc.load_compiled_ruleset(db, ruleset_id, version=version))
    except Exception as exc:
        raise _http_error(exc)
    finally:
        db.close()


@rule_center_router.get("/rule-sets/{ruleset_id}/test-runs")
def rule_center_test_runs(ruleset_id: str, request: Request, db=Depends(get_db),
                          limit: int = 20):
    try:
        return envelope(request, {"ruleset_id": ruleset_id,
                                  "test_runs": rc.list_test_runs(db, ruleset_id, limit=limit)})
    except Exception as exc:
        raise _http_error(exc)
    finally:
        db.close()


@rule_center_router.post("/rule-sets/{ruleset_id}/test",
                         dependencies=[Depends(quote_auth.optional_write)])
def rule_center_test(ruleset_id: str, payload: RuleSetTestIn, request: Request,
                     db=Depends(get_db),
                     user: Any = Depends(quote_auth.get_optional_user)):
    try:
        body = payload.model_dump()
        operator = _operator(user, body.pop("operator", None))
        return envelope(request, rc.test_ruleset(db, ruleset_id, body, operator))
    except Exception as exc:
        raise _http_error(exc)
    finally:
        db.close()
