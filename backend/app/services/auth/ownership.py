"""Additive resource-ownership guard for V351 cases.

Bindings are recorded by ``case_key`` so every append-only version of the same
case shares one owner. Legacy cases created before this table existed have no
binding and remain accessible to any authenticated user (desktop regression
safety); anonymous access is blocked by the strict module guard.
"""
from __future__ import annotations

from fastapi import Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.miniprogram_auth_orm import ResourceOwner, ensure_tables
from app.db.session import get_db
from app.services.auth.service import ROLE_ADMIN, Account, get_optional_user

RESOURCE_TYPE = "v351_case"


def bind_case_owner(db: Session, case_key: str, username: str | None) -> None:
    if not case_key or not username:
        return
    ensure_tables()
    existing = db.execute(
        select(ResourceOwner).where(
            ResourceOwner.resource_type == RESOURCE_TYPE,
            ResourceOwner.resource_id == case_key,
        )
    ).scalars().first()
    if existing is None:
        db.add(ResourceOwner(
            resource_type=RESOURCE_TYPE,
            resource_id=case_key,
            owner_username=username,
        ))
        db.commit()


def check_case_owner(db: Session, case_key: str, user: Account | None) -> None:
    if user is None or user.role == ROLE_ADMIN:
        return
    ensure_tables()
    existing = db.execute(
        select(ResourceOwner).where(
            ResourceOwner.resource_type == RESOURCE_TYPE,
            ResourceOwner.resource_id == case_key,
        )
    ).scalars().first()
    if existing is not None and existing.owner_username != user.username:
        raise HTTPException(
            status_code=403,
            detail={"code": "RESOURCE_FORBIDDEN", "message": "无权访问该方案：资源归属校验失败"},
        )


def require_case_owner(
    case_key: str,
    user: Account | None = Depends(get_optional_user),
    db: Session = Depends(get_db),
) -> Account | None:
    """FastAPI dependency for routes carrying a ``case_key`` query parameter."""
    check_case_owner(db, case_key, user)
    return user


def require_plan_owner(
    plan_id: str,
    user: Account | None = Depends(get_optional_user),
    db: Session = Depends(get_db),
) -> Account | None:
    """FastAPI dependency for routes carrying a ``plan_id`` path parameter."""
    from app.services.simple_packing.v351_plan_lifecycle import _get

    row = _get(db, plan_id)
    check_case_owner(db, row.case_key, user)
    return user
