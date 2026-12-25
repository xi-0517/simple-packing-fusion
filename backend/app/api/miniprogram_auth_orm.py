"""Mini-program OpenID binding and resource ownership tables (additive only).

This module never changes the core ``Account`` model or any protected
Validator / V351 lifecycle table. It creates two small independent tables on
the same SQLAlchemy engine:

* ``wx_openid_bindings``: maps WeChat OpenID -> local ``Account.username``.
  ``session_key`` is stored server-side only and never returned to clients.
* ``resource_ownership``: maps a business resource (e.g. a V351 plan) to the
  account that created it, so cross-user access can be refused without
  altering historical rows or desktop flows.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base


class WxOpenidUser(Base):
    __tablename__ = "wx_openid_bindings"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    openid: Mapped[str] = mapped_column(String(128), nullable=False, unique=True, index=True)
    username: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    unionid: Mapped[str | None] = mapped_column(String(128), nullable=True)
    session_key: Mapped[str | None] = mapped_column(Text, nullable=True)  # server-only
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class ResourceOwner(Base):
    __tablename__ = "resource_ownership"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    resource_type: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    resource_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    owner_username: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)


_initialized = False


def ensure_tables() -> None:
    """Idempotent additive creation on the active engine."""
    global _initialized
    if _initialized:
        return
    from app.db.session import engine

    Base.metadata.create_all(
        bind=engine,
        tables=[WxOpenidUser.__table__, ResourceOwner.__table__],
        checkfirst=True,
    )
    _initialized = True
