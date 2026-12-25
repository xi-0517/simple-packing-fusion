"""Separate database for Hybrid / 3D experiment records.

Experiment tasks and their audit rows never share the formal database: this
module owns its own SQLAlchemy ``Base``, engine and session factory, pointed at
``SPF_EXPERIMENT_DATABASE_URL`` (default: ``experiments.db`` next to the formal
SQLite file). The formal database never imports or ``create_all``s these tables.
"""
from __future__ import annotations

from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from app.core.config import settings


class ExperimentBase(DeclarativeBase):
    pass


_engine = None
_SessionLocal = None


def experiment_database_url() -> str:
    """Resolve the experiment DB URL; defaults to a sibling ``experiments.db``."""
    if settings.experiment_database_url:
        return settings.experiment_database_url
    if settings.database_url.startswith("sqlite:///"):
        raw = settings.database_url.removeprefix("sqlite:///")
        db_path = Path(raw)
        if not db_path.is_absolute():
            db_path = Path.cwd() / db_path
        return f"sqlite:///{(db_path.parent / 'experiments.db').as_posix()}"
    raise RuntimeError(
        "SPF_EXPERIMENT_DATABASE_URL must be set explicitly when the formal "
        "database is not SQLite"
    )


def configure_experiment_engine(url: str | None = None):
    """(Re)bind the experiment engine. Tests call this with a temp SQLite file."""
    global _engine, _SessionLocal
    if _engine is not None:
        _engine.dispose()
    target = url or experiment_database_url()
    if target.startswith("sqlite:///") and ":memory:" not in target:
        raw = target.removeprefix("sqlite:///")
        Path(raw).parent.mkdir(parents=True, exist_ok=True)
    connect_args = {"check_same_thread": False} if target.startswith("sqlite") else {}
    _engine = create_engine(target, connect_args=connect_args, future=True)
    _SessionLocal = sessionmaker(bind=_engine, autoflush=False, autocommit=False, expire_on_commit=False)
    return _engine


def get_experiment_engine():
    if _engine is None:
        configure_experiment_engine()
    return _engine


def experiment_session_factory():
    if _SessionLocal is None:
        configure_experiment_engine()
    return _SessionLocal


def init_experiment_db() -> None:
    """Create experiment tables in the experiment database only."""
    from app.models import hybrid_experiment  # noqa: F401 - registers the table

    ExperimentBase.metadata.create_all(bind=get_experiment_engine())


def close_experiment_engine() -> None:
    global _engine, _SessionLocal
    if _engine is not None:
        _engine.dispose()
    _engine = None
    _SessionLocal = None
