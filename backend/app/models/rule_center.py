"""V4.4 — append-only business rule centre tables.

Only new tables; no existing customer_rule_profiles row is altered.  A rule
set's version rows are immutable: edits append a new version, history stays
readable forever.
"""
from datetime import datetime

from sqlalchemy import Boolean, DateTime, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base
from app.models.entities import uid, utcnow


class BusinessRuleSet(Base):
    __tablename__ = "business_rule_sets"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    name: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    customer_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    current_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)


class BusinessRuleVersion(Base):
    """Immutable content snapshot.  Service layer never UPDATEs/DELETEs rows."""

    __tablename__ = "business_rule_versions"
    __table_args__ = (UniqueConstraint("ruleset_id", "version", name="uq_business_rule_version"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    ruleset_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    content_json: Mapped[str] = mapped_column(Text, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    compile_status: Mapped[str] = mapped_column(String(24), nullable=False, default="PENDING")
    created_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    parent_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class BusinessRuleTestRun(Base):
    """Append-only record of rule tests/simulations for execution evidence."""

    __tablename__ = "business_rule_test_runs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    ruleset_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    input_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    result_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
