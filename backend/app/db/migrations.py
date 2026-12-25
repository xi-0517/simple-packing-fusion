"""Idempotent schema top-ups applied at startup.

``create_all`` only creates *missing tables*; it never adds a column to a table
that already exists. Every statement below is an ``ADD COLUMN`` of a nullable
column, so it is idempotent, never rewrites data and never drops anything.
"""
from __future__ import annotations

import logging
from pathlib import Path

from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine

logger = logging.getLogger(__name__)

#: (table, column, DDL type). Nullable only.
_ADDITIVE_COLUMNS: tuple[tuple[str, str, str], ...] = (
    ("loading_plans", "customer_profile_id", "VARCHAR(36)"),
    ("loading_plans", "customer_profile_version", "INTEGER"),
    ("loading_plans", "customer_profile_snapshot_json", "TEXT"),
    ("loading_plans", "conditions_json", "TEXT"),
    ("loading_plans", "plan_hash", "VARCHAR(64)"),
    ("loading_plans", "slots_json", "TEXT"),
    ("customer_rule_profiles", "last_used_at", "DATETIME"),
    ("cargo_excel_templates", "structure_json", "TEXT"),
    ("cargo_excel_templates", "source_session_id", "VARCHAR(36)"),
    ("cargo_parse_sessions", "package_digest", "VARCHAR(64)"),
    ("cargo_parse_sessions", "packages_json", "TEXT"),
    ("cargo_parse_sessions", "current_digest", "VARCHAR(64)"),
    ("cargo_parse_sessions", "amendment_count", "INTEGER DEFAULT 0"),
    ("v351_plan_versions", "op", "VARCHAR(16)"),
    ("v351_plan_versions", "operation_id", "VARCHAR(64)"),
)


def _existing_columns(engine: Engine, table: str) -> set[str]:
    inspector = inspect(engine)
    if table not in inspector.get_table_names():
        return set()
    return {column["name"] for column in inspector.get_columns(table)}


def apply_lightweight_migrations(engine: Engine) -> list[str]:
    """Add missing nullable columns. Returns the list of statements applied."""
    applied: list[str] = []
    for table, column, ddl_type in _ADDITIVE_COLUMNS:
        try:
            present = _existing_columns(engine, table)
        except Exception as exc:  # noqa: BLE001 - never block startup on introspection
            logger.warning("schema inspection failed for %s: %s", table, exc.__class__.__name__)
            continue
        if not present or column in present:
            continue
        statement = f"ALTER TABLE {table} ADD COLUMN {column} {ddl_type}"
        try:
            with engine.begin() as connection:
                connection.execute(text(statement))
        except Exception as exc:  # noqa: BLE001 - a missing optional column is not fatal
            logger.warning("could not add %s.%s: %s", table, column, exc.__class__.__name__)
            continue
        applied.append(statement)
        logger.info("schema top-up applied: %s", statement)
    return applied


def repair_relocated_storage_paths(engine: Engine) -> list[str]:
    """Rewrite stored paths that point at a previous project location.

    Only rows whose recorded path is missing are touched, and only when a file
    with the same UUID filename exists in the current storage folder.
    """
    from app.core.config import settings

    candidates: dict[str, Path] = {}
    for folder_name in ("original", "exports", "work"):
        folder = settings.storage_dir / folder_name
        if not folder.is_dir():
            continue
        for entry in folder.iterdir():
            if entry.is_file():
                candidates.setdefault(entry.name, entry.resolve())
    if not candidates:
        return []

    repaired: list[str] = []
    try:
        with engine.begin() as connection:
            try:
                rows = connection.execute(
                    text("select id, stored_path from files where stored_path is not null")
                ).fetchall()
            except Exception:
                rows = []
            for row in rows:
                raw = row[1]
                if not raw:
                    continue
                path = Path(raw)
                if path.is_file():
                    continue
                found = candidates.get(path.name)
                if not found:
                    continue
                connection.execute(
                    text("update files set stored_path = :path where id = :id"),
                    {"path": str(found), "id": row[0]},
                )
                repaired.append(f"files:{row[0]}")
    except Exception as exc:  # noqa: BLE001 - never block startup
        logger.warning("storage path repair skipped: %s", exc.__class__.__name__)
        return repaired
    if repaired:
        logger.info("storage path repair: %d record(s) updated", len(repaired))
    return repaired
