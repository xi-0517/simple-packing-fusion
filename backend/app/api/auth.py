"""Fusion authentication endpoints (standalone; no quotation dependencies)."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.api.common import envelope
from app.core.config import settings
from app.db.session import get_db
from app.models.auth import Account
from app.services import auth

auth_router = APIRouter(prefix="/auth")


class StrictIn(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LoginIn(StrictIn):
    username: str = Field(min_length=1, max_length=255)
    password: str = Field(min_length=1, max_length=255)


class ModuleHintIn(StrictIn):
    username: str = ""


class PasswordChangeIn(StrictIn):
    old_password: str
    new_password: str
    confirm_password: str


class StatusIn(StrictIn):
    status: str = Field(pattern="^(ACTIVE|DISABLED)$")


class AdminPasswordIn(StrictIn):
    new_password: str


class CreateUserIn(StrictIn):
    username: str = Field(min_length=2, max_length=255)
    password: str = Field(min_length=8, max_length=255)
    display_name: str | None = None
    role: str = "sales"
    modules: list[str] | None = None
    access_level: str = "write"
    must_change_password: bool = False


def _iso(value: Any) -> str | None:
    return value.isoformat() if value else None


def _user_view(user: Account) -> dict[str, Any]:
    return {
        "id": user.id,
        "username": user.username,
        "email": user.email,
        "display_name": user.display_name,
        "role": user.role,
        "status": auth.effective_status(user),
        "active": bool(user.active),
        "modules": auth.modules_of(user),
        "access_level": auth.access_level_of(user),
        "must_change_password": bool(getattr(user, "must_change_password", False)),
        "created_at": _iso(user.created_at),
        "last_login_at": _iso(user.last_login_at),
        "disabled_at": _iso(user.disabled_at),
    }


def _auth_http(exc: auth.AuthError, status_code: int = 400) -> HTTPException:
    return HTTPException(status_code=status_code, detail={"code": exc.code, "message": str(exc)})


@auth_router.post("/module-hint")
def module_hint(request: Request, payload: ModuleHintIn, db: Session = Depends(get_db)):
    """Login-page subtitle hint; never reveals account existence."""
    return envelope(request, data={"modules": auth.modules_for_login_hint(db, username=payload.username)})


@auth_router.get("/config")
def auth_config(request: Request):
    return envelope(request, data={
        "provisioning_mode": "accounts_file",
        "min_password_length": 8,
        "registration_enabled": False,
        "modules": sorted(auth.ALL_MODULES),
    })


@auth_router.post("/login")
def login(request: Request, payload: LoginIn, db: Session = Depends(get_db)):
    try:
        session = auth.login(db, username=payload.username, password=payload.password)
    except auth.AuthError as exc:
        code = "AUTH_LOGIN_LOCKED" if exc.code == "AUTH_LOGIN_LOCKED" else "AUTH_LOGIN_FAILED"
        raise HTTPException(status_code=401, detail={"code": code, "message": str(exc)}) from exc
    return envelope(request, data=session)


@auth_router.get("/me")
def me(request: Request, user: Account = Depends(auth.get_current_user_for_password_change)):
    return envelope(request, data=_user_view(user))


@auth_router.post("/logout")
def logout(request: Request, db: Session = Depends(get_db),
           user: Account = Depends(auth.get_current_user_for_password_change)):
    auth.logout(db, user)
    return envelope(request, data={"logged_out": True})


@auth_router.post("/change-password")
def change_password(request: Request, payload: PasswordChangeIn, db: Session = Depends(get_db),
                    user: Account = Depends(auth.get_current_user_for_password_change)):
    try:
        auth.change_password(
            db, user, old_password=payload.old_password,
            new_password=payload.new_password, confirm_password=payload.confirm_password,
        )
    except auth.AuthError as exc:
        raise _auth_http(exc, 422) from exc
    return envelope(request, data={"changed": True})


@auth_router.get("/users")
def list_users(request: Request, db: Session = Depends(get_db),
               _admin: Account = Depends(auth.require_admin)):
    return envelope(request, data=[_user_view(u) for u in auth.list_users(db)])


@auth_router.post("/users", status_code=201)
def create_user(request: Request, payload: CreateUserIn, db: Session = Depends(get_db),
                _admin: Account = Depends(auth.require_admin)):
    try:
        user = auth.create_user(
            db, username=payload.username, password=payload.password, role=payload.role,
            display_name=payload.display_name, modules=payload.modules,
            access_level=payload.access_level, must_change_password=payload.must_change_password,
        )
    except auth.AuthError as exc:
        raise _auth_http(exc, 409 if exc.code == "AUTH_USER_EXISTS" else 422) from exc
    return envelope(request, data=_user_view(user))


@auth_router.post("/users/{user_id}/status")
def set_status(user_id: str, request: Request, payload: StatusIn, db: Session = Depends(get_db),
               _admin: Account = Depends(auth.require_admin)):
    try:
        user = auth.set_user_status(db, user_id, payload.status)
    except auth.AuthError as exc:
        raise _auth_http(exc, 404 if exc.code == "AUTH_USER_NOT_FOUND" else 422) from exc
    return envelope(request, data=_user_view(user))


@auth_router.post("/users/{user_id}/reset-password")
def reset_password(user_id: str, request: Request, payload: AdminPasswordIn,
                   db: Session = Depends(get_db), _admin: Account = Depends(auth.require_admin)):
    try:
        user = auth.admin_reset_password(db, user_id, payload.new_password)
    except auth.AuthError as exc:
        raise _auth_http(exc, 404 if exc.code == "AUTH_USER_NOT_FOUND" else 422) from exc
    return envelope(request, data=_user_view(user))


__all__ = ["auth_router", "settings"]
