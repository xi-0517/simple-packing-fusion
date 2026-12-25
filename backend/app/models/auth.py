"""Account model for the standalone Fusion authentication service.

Passwords are PBKDF2-HMAC-SHA256 hashes. Module permissions are mirrored from
``accounts.json`` on every start; they are intentionally stored as JSON text so
an unknown legacy value never breaks startup.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base
from app.models.entities import uid, utcnow


class Account(Base):
    __tablename__ = "accounts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    username: Mapped[str] = mapped_column(String(120), nullable=False, unique=True, index=True)
    display_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    role: Mapped[str] = mapped_column(String(16), nullable=False, default="sales")
    password_hash: Mapped[str] = mapped_column(Text, nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    normalized_email: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    status: Mapped[str | None] = mapped_column(String(24), nullable=True, default="ACTIVE")
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    disabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    failed_login_count: Mapped[int | None] = mapped_column(Integer, nullable=True, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    token_version: Mapped[int | None] = mapped_column(Integer, nullable=True, default=0)
    must_change_password: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    #: JSON array of module keys; NULL means "inherit role defaults".
    allowed_modules_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: "write" (default) or "read".
    access_level: Mapped[str | None] = mapped_column(String(16), nullable=True, default="write")
