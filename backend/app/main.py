"""Simple Packing Fusion — independent FastAPI application.

Only packing-product routers are mounted. Experimental solver routes
(``/solver3d`` and ``/hybrid-solver``) are mounted **only** when
``experimental_solver_api_enabled()`` is true (development/test plus an explicit
flag). Production never sees them.

Route modules are imported at the top so route-table tests can enumerate them;
that is also why no unrelated business module (quotation, customs, express,
document templates) is imported here at all.
"""
from __future__ import annotations

import os
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from app import models  # noqa: F401 - registers formal ORM models on Base.metadata
from app.api.auth import auth_router
from app.api.cargo_library import cargo_library_router
from app.api.composite import composite_router
from app.api.common import envelope
from app.api.draft_batch import draft_batch_router
from app.api.conditions import conditions_router
from app.api.container_templates import templates_router
from app.api.customer_profiles import profiles_router
from app.api.excel_import import excel_router
from app.api.health import health_router
from app.api.miniprogram import miniprogram_router
from app.api.miniprogram_auth import miniprogram_auth_router
from app.api.loading import loading_router
from app.api.loading_dual import dual_router
from app.api.rule_center import rule_center_router
from app.api.rule_v2 import rule_v2_router
from app.api.simple_packing import simple_packing_router
from app.core.config import experimental_solver_api_enabled, settings
from app.core.logging import configure_logging, get_logger
from app.db import experiment as experiment_db
from app.db import session as db_session
from app.db.migrations import apply_lightweight_migrations, repair_relocated_storage_paths
from app.db.session import Base
from app.services.auth import sync_accounts_from_file, ensure_env_admin
from app.services.cleanup import cleanup_work_dir

logger = get_logger(__name__)


def _frontend_dist() -> Path | None:
    """Built frontend directory, if present (served at ``/``)."""
    configured = settings.frontend_dist or os.environ.get("SPF_FRONTEND_DIST")
    candidates = []
    if configured:
        candidates.append(Path(configured))
    candidates.append(Path(__file__).resolve().parents[2] / "frontend" / "dist")
    for candidate in candidates:
        if candidate.is_dir():
            return candidate
    return None


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Create storage, tables and accounts; nothing here touches other apps."""
    configure_logging("DEBUG" if settings.app_env == "development" else "INFO")
    settings.ensure_storage_dirs()
    Base.metadata.create_all(bind=db_session.engine)
    apply_lightweight_migrations(db_session.engine)
    repair_relocated_storage_paths(db_session.engine)
    cleanup_work_dir(max_age_seconds=0)
    with db_session.SessionLocal() as db:
        sync = sync_accounts_from_file(db)
        if sync.get("applied"):
            logger.info(
                "accounts.json synced: created=%d updated=%d skipped=%d",
                len(sync["created"]), len(sync["updated"]), len(sync["skipped"]),
            )
        else:
            logger.info("accounts.json not applied: %s", sync.get("reason"))
        ensure_env_admin(db)
    if experimental_solver_api_enabled():
        experiment_db.init_experiment_db()
    logger.info(
        "startup: app=%s version=%s env=%s experimental_solver_api=%s",
        settings.app_name, settings.app_version, settings.app_env,
        experimental_solver_api_enabled(),
    )
    yield
    logger.info("shutdown complete")


app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    description="Simple Packing Fusion API — independent smart container loading service.",
    lifespan=lifespan,
    **(dict(docs_url="/docs", redoc_url="/redoc", openapi_url="/openapi.json")
       if settings.docs_enabled else dict(docs_url=None, redoc_url=None, openapi_url=None)),
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(GZipMiddleware, minimum_size=1000)


@app.middleware("http")
async def asset_cache_middleware(request: Request, call_next):
    response = await call_next(request)
    path = request.url.path
    if path.startswith("/assets/"):
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    elif response.headers.get("content-type", "").startswith("text/html"):
        response.headers["Cache-Control"] = "no-cache, must-revalidate"
    return response


@app.middleware("http")
async def request_id_middleware(request: Request, call_next):
    request.state.request_id = request.headers.get("X-Request-ID") or str(uuid4())
    response = await call_next(request)
    response.headers["X-Request-ID"] = request.state.request_id
    return response


@app.exception_handler(HTTPException)
async def http_error_handler(request: Request, exc: HTTPException):
    detail = exc.detail
    if isinstance(detail, dict) and "code" in detail:
        error = detail
    else:
        code = "HTTP_ERROR"
        if exc.status_code == 404:
            code = "RESOURCE_NOT_FOUND"
        elif exc.status_code == 403:
            code = "RESOURCE_FORBIDDEN"
        error = {"code": code, "message": str(detail)}
    return JSONResponse(
        status_code=exc.status_code,
        content=envelope(request, data=None, error=error),
        headers=exc.headers,
    )


def _jsonable_errors(errors: list[dict]) -> list[dict]:
    """Make Pydantic v2 error entries JSON serialisable (ctx may hold exceptions)."""
    cleaned: list[dict] = []
    for item in errors:
        entry = {key: value for key, value in item.items() if key != "ctx"}
        ctx = item.get("ctx")
        if isinstance(ctx, dict):
            entry["ctx"] = {key: str(value) for key, value in ctx.items()}
        cleaned.append(entry)
    return cleaned


@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, exc: RequestValidationError):
    return JSONResponse(
        status_code=422,
        content=envelope(
            request, data=None,
            error={
                "code": "REQUEST_VALIDATION_ERROR",
                "message": "请求参数不合法",
                "details": _jsonable_errors(exc.errors()),
            },
        ),
    )


@app.exception_handler(Exception)
async def unhandled_error_handler(request: Request, exc: Exception):
    request_id = getattr(request.state, "request_id", None)
    logger.exception("unhandled error [%s] %s", request_id, type(exc).__name__)
    return JSONResponse(
        status_code=500,
        content=envelope(
            request, data=None,
            error={
                "code": "INTERNAL_ERROR",
                "message": "服务器内部错误，请使用请求编号联系维护人员。",
                "request_id": request_id,
            },
        ),
    )


#: Production surface — only packing-related routers.
FORMAL_ROUTERS = (
    health_router,
    auth_router,
    miniprogram_router,
    miniprogram_auth_router,
    loading_router,
    excel_router,
    profiles_router,
    templates_router,
    conditions_router,
    simple_packing_router,
    draft_batch_router,
    rule_center_router,
    rule_v2_router,
    composite_router,
    cargo_library_router,
    dual_router,
)

for _router in FORMAL_ROUTERS:
    app.include_router(_router, prefix=settings.api_prefix)

#: Experimental surface — mounted only when the server-side gate allows it.
_EXPERIMENTAL_ENABLED = experimental_solver_api_enabled()
# Backward-compatible alias kept for route-table probes in tests.
_EXPERIMENTAL_SOLVER_API_ENABLED = _EXPERIMENTAL_ENABLED
app.state.experimental_solver_api_enabled = _EXPERIMENTAL_ENABLED
if _EXPERIMENTAL_ENABLED:
    from app.api.hybrid_solver import hybrid_solver_router
    from app.api.solver3d import solver3d_router

    app.include_router(solver3d_router, prefix=settings.api_prefix)
    app.include_router(hybrid_solver_router, prefix=settings.api_prefix)
    logger.info("experimental solver APIs mounted: env=%s", settings.app_env)
else:
    logger.info("experimental solver APIs DISABLED: env=%s", settings.app_env)

_frontend = _frontend_dist()
if _frontend is None:
    @app.get("/", include_in_schema=False)
    def root():
        return {
            "app": settings.app_name,
            "version": settings.app_version,
            "docs": "/docs",
            "health": f"{settings.api_prefix}/health",
        }
else:
    # Registered last so every /api and /docs route still wins.
    app.mount("/", StaticFiles(directory=str(_frontend), html=True), name="frontend")
