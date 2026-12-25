"""Independent 3D solver HTTP surface (V4.3/V4.5).

Returns validated candidates only; never writes a formal Plan.  Optional
``ruleset_id`` compiles the rule centre's current version through the existing
Rule Compiler and passes only its supported ``validator_constraints`` /
``solver_options`` into the solver.  Every candidate still goes through the
authoritative production ``validator.validate``.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.api.common import envelope
from app.db.session import get_db
from app.services.loading.container_specs import get_profile
from app.services import auth as quote_auth
from experiments.solver3d import SearchConfig, SOLVER3D_VERSION, solve_3d

solver3d_router = APIRouter(
    prefix="/loading/simple-packing/solver3d",
    dependencies=[Depends(quote_auth.module_guard("simple-packing"))],
)


class Solver3DIn(BaseModel):
    packages: list[dict] = Field(default_factory=list)
    container_code: str = "40GP"
    strategy: str = "ems"  # ems | extreme_points | compare
    time_limit_s: float = 3.0
    max_nodes: int = 4000
    max_attempts: int = 8
    top_k: int = 5
    seed: int = 1
    allow_rotate: bool = True
    order_variants: list[str] | None = None
    constraints: dict = Field(default_factory=dict)
    solver_options: dict = Field(default_factory=dict)
    ruleset_id: str | None = None


@solver3d_router.get("/capabilities")
def solver3d_capabilities(request: Request):
    return envelope(request, {
        "solver3d_version": SOLVER3D_VERSION,
        "strategies": ["ems", "extreme_points", "compare"],
        "is_authoritative_plan": False,
        "authority_note": "solver3d 仅生成候选方案；合法性以生产 Validator 为准，不直接写入正式 Plan。",
        "validator": "app.services.loading.validator.validate",
    })


@solver3d_router.post("/solve")
def solver3d_solve(payload: Solver3DIn, request: Request, db=Depends(get_db)):
    constraints = dict(payload.constraints or {})
    solver_options = dict(payload.solver_options or {})
    ruleset_meta: dict[str, Any] | None = None
    try:
        if payload.ruleset_id:
            from app.services.rule_center import service as rc
            detail = rc.get_ruleset(db, payload.ruleset_id, include_test_runs=False)
            compiled = detail["compile"]
            constraints.update(compiled.get("validator_constraints") or {})
            solver_options.update(compiled.get("solver_options") or {})
            ruleset_meta = {
                "ruleset_id": payload.ruleset_id,
                "version": detail["current_version"],
                "active_rule_ids": compiled.get("active_rule_ids") or [],
                "review_rule_ids": compiled.get("review_rule_ids") or [],
                "unsupported_rule_ids": compiled.get("unsupported_rule_ids") or [],
                "disabled_rule_ids": compiled.get("disabled_rule_ids") or [],
                "withheld_effects": compiled.get("withheld_effects") or [],
                "rule_statuses": compiled.get("rule_statuses") or [],
            }
        if not payload.packages:
            raise ValueError("packages must not be empty")
        profile = get_profile(payload.container_code)
        cfg = SearchConfig(
            strategy=payload.strategy,
            time_limit_s=payload.time_limit_s,
            max_nodes=payload.max_nodes,
            max_attempts=payload.max_attempts,
            top_k=payload.top_k,
            seed=payload.seed,
            allow_rotate=payload.allow_rotate,
            order_variants=tuple(payload.order_variants or SearchConfig().order_variants),
        )
        result = solve_3d(
            payload.packages, profile, config=cfg,
            constraints=constraints or None,
            solver_options=solver_options or None,
        )
        result["container_code"] = payload.container_code
        result["ruleset"] = ruleset_meta
        return envelope(request, result)
    except LookupError as exc:
        raise HTTPException(404, detail={"code": "RULESET_NOT_FOUND", "message": str(exc)})
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "SOLVER3D_INVALID_INPUT", "message": str(exc)})
    finally:
        db.close()
