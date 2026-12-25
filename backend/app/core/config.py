"""Application settings for Simple Packing Fusion.

Environment variables (prefix ``SPF_``) override values from a local ``.env``
file; process environment overrides ``.env``; ``.env`` overrides the defaults
below. ``SPF_DATA_DIR`` relocates both the SQLite database and the storage
root under one explicit directory, which is how an isolated verification
instance (e.g. port 8012) is kept away from any other instance.
"""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_name: str = "Simple Packing Fusion"
    app_env: str = "development"  # development / test / production
    app_version: str = "1.0.0"
    api_prefix: str = "/api/v1"
    docs_enabled: bool = True

    # --- storage / database -------------------------------------------------
    database_url: str = "sqlite:///./data/app.db"
    storage_dir: Path = Path("./storage")
    max_upload_bytes: int = 30 * 1024 * 1024
    max_recognition_files: int = 20

    # --- HTTP ---------------------------------------------------------------
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    # --- authentication -----------------------------------------------------
    #: HMAC secret for bearer tokens. Empty means a random per-process secret
    #: is generated (tokens then expire on restart); set it for stable sessions.
    auth_secret: str = ""
    auth_token_ttl_seconds: int = 8 * 3600
    #: Optional ``username:password`` bootstrap admin, only applied while no
    #: account exists at all. Prefer the accounts file for normal operation.
    auth_admin_bootstrap: str = ""
    #: Manually maintained account + module permission file (see docs/ENVIRONMENT.md).
    accounts_file: Path = Path("./accounts.json")
    #: Read-only accounts must not mutate data; this flag reports it in /config.
    #: Anonymous access to formal business endpoints is denied by default.
    #: Development/test suites that intentionally probe anonymous flows must
    #: opt out explicitly via SPF_STRICT_MODULE_ACCESS=false.
    strict_module_access: bool = True
    login_max_attempts: int = 5
    login_lock_seconds: int = 900

    # --- experiment surface -------------------------------------------------
    #: Experimental 3D / Hybrid solver HTTP routes are mounted only when
    #: ``app_env`` is development/test AND this flag is true. Production never
    #: mounts them. They remain non-authoritative (``is_authoritative_plan=False``).
    enable_experimental_solver_api: bool = False
    #: Dedicated experiment database (never the formal one). Empty derives a
    #: sibling ``experiments.db`` for SQLite deployments.
    experiment_database_url: str = ""

    #: Optional built frontend directory; when present it is served at ``/``.
    frontend_dist: Path | None = None

    model_config = SettingsConfigDict(
        env_prefix="SPF_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @property
    def is_production(self) -> bool:
        return self.app_env.strip().lower() == "production"

    @property
    def cors_origin_list(self) -> list[str]:
        return [item.strip() for item in self.cors_origins.split(",") if item.strip()]

    def ensure_storage_dirs(self) -> None:
        self.storage_dir.mkdir(parents=True, exist_ok=True)
        for name in ("original", "templates", "exports", "work", "hybrid_runs"):
            (self.storage_dir / name).mkdir(parents=True, exist_ok=True)
        if self.database_url.startswith("sqlite:///"):
            db_location = self.database_url.removeprefix("sqlite:///")
            db_path = Path(db_location)
            if not db_path.is_absolute():
                db_path = Path.cwd() / db_path
            db_path.parent.mkdir(parents=True, exist_ok=True)


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    # ``SPF_DATA_DIR`` relocates the whole data root in one go. It is applied
    # before anything else reads a path so API and worker started with the same
    # variable can never disagree about where the database lives.
    data_dir = os.getenv("SPF_DATA_DIR")
    if data_dir:
        base = Path(data_dir).expanduser().resolve()
        settings.storage_dir = base / "storage"
        settings.database_url = f"sqlite:///{(base / 'data' / 'app.db').as_posix()}"
    settings.ensure_storage_dirs()
    return settings


settings = get_settings()


def experimental_solver_api_enabled() -> bool:
    """Server-side gate for the experimental 3D / Hybrid solver HTTP routes.

    Production never mounts them; development/test require an explicit opt-in.
    Hiding frontend buttons is not a security control — this is.
    """
    return (
        settings.app_env in ("development", "test")
        and bool(settings.enable_experimental_solver_api)
    )
