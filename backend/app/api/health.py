"""Health / capability endpoint for the Fusion API.

The frontend reads upload limits and supported input formats from here, so a
limit is declared once on the server instead of being duplicated in the client.
"""
from __future__ import annotations

from fastapi import APIRouter, Request

from app.api.common import envelope
from app.core.config import settings

health_router = APIRouter()

_ALLOWED_SOURCE_EXTENSIONS = [".xlsx", ".xls", ".csv"]


def _capabilities() -> dict:
    return {
        "product": "simple-packing-fusion",
        "allowed_source_extensions": list(_ALLOWED_SOURCE_EXTENSIONS),
        "max_upload_bytes": settings.max_upload_bytes,
        "max_recognition_files": settings.max_recognition_files,
        "ocr_enabled": False,
        "ocr_provider": "none",
        "experimental_solver_api": settings.app_env in ("development", "test")
        and bool(settings.enable_experimental_solver_api),
    }


@health_router.get("/health")
def health(request: Request):
    caps = _capabilities()
    return envelope(request, {
        "status": "ok",
        "app": settings.app_name,
        "version": settings.app_version,
        "allowed_source_extensions": caps["allowed_source_extensions"],
        "ocr_enabled": False,
        "ocr_provider": "none",
        "capabilities": caps,
    })
