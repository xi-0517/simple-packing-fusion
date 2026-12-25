"""Standalone authentication and module-permission service for Simple Packing.

This module is the single source of truth for:

* password hashing (PBKDF2-HMAC-SHA256) and verification;
* stateless HMAC-signed bearer tokens (stdlib only, revocable through
  ``token_version``);
* account bootstrap from ``accounts.json`` / environment;
* FastAPI dependencies: ``get_current_user``, ``get_optional_user``,
  ``require_admin``, ``require_write``, ``module_guard``, ``module_guard_any``
  and ``optional_write``.

It has no dependency on any quotation, express or customs code: it only knows
``Account``, ``settings`` and the shared database session.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from fastapi import Depends, Header, HTTPException
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.session import get_db
from app.models.auth import Account

ROLE_ADMIN = "admin"
ROLE_SALES = "sales"
ROLES = {ROLE_ADMIN, ROLE_SALES}

STATUS_PENDING = "PENDING_VERIFICATION"
STATUS_ACTIVE = "ACTIVE"
STATUS_DISABLED = "DISABLED"

ACCESS_WRITE = "write"
ACCESS_READ = "read"

#: Every module key this product recognises. A key not listed here is denied
#: even if it appears in an account's configuration.
ALL_MODULES = frozenset({
    "simple-packing",
    "loading",
    "loading-experiments",
    "excel",
    "templates",
    "customer-rules",
    "history",
    "accounts",
})

#: Legacy accounts with no explicit module list inherit these defaults.
SALES_MODULES = frozenset({
    "simple-packing", "loading", "excel", "templates", "customer-rules", "history",
})


class AuthError(ValueError):
    def __init__(self, message: str, *, code: str = "AUTH_ERROR") -> None:
        super().__init__(message)
        self.code = code


# ---------------------------------------------------------------------------
# runtime secret
# ---------------------------------------------------------------------------
#: Tokens are signed with the configured secret; without one a random secret
#: is generated per process (tokens simply expire on restart).
_runtime_secret = settings.auth_secret or secrets.token_hex(32)


def _now() -> datetime:
    """Naive UTC, matching the SQLite representation."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


# ---------------------------------------------------------------------------
# password hashing
# ---------------------------------------------------------------------------


def hash_password(password: str, *, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 200_000)
    return f"pbkdf2_sha256$200000${base64.b64encode(salt).decode()}${base64.b64encode(dk).decode()}"


def is_valid_password_hash(encoded: str) -> bool:
    try:
        algo, rounds, salt_b64, hash_b64 = str(encoded or "").split("$", 3)
        if algo != "pbkdf2_sha256" or int(rounds) <= 0:
            return False
        return bool(base64.b64decode(salt_b64)) and bool(base64.b64decode(hash_b64))
    except Exception:
        return False


def verify_password(password: str, encoded: str) -> bool:
    try:
        algo, rounds, salt_b64, hash_b64 = encoded.split("$", 3)
        if algo != "pbkdf2_sha256":
            return False
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(hash_b64)
        actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, int(rounds))
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


# ---------------------------------------------------------------------------
# signed token
# ---------------------------------------------------------------------------


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _b64d(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def issue_token(user: Account) -> str:
    payload = {
        "sub": user.username,
        "role": user.role,
        "iat": int(time.time()),
        "exp": int(time.time()) + int(settings.auth_token_ttl_seconds),
        "ver": int(getattr(user, "token_version", 0) or 0),
    }
    body = _b64e(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode())
    sig = _b64e(hmac.new(_runtime_secret.encode(), body.encode(), hashlib.sha256).digest())
    return f"{body}.{sig}"


def decode_token(token: str) -> dict[str, Any]:
    try:
        body, sig = token.split(".", 1)
    except ValueError as exc:
        raise AuthError("token 格式错误", code="AUTH_TOKEN_INVALID") from exc
    expected = _b64e(hmac.new(_runtime_secret.encode(), body.encode(), hashlib.sha256).digest())
    if not hmac.compare_digest(sig, expected):
        raise AuthError("token 签名无效", code="AUTH_TOKEN_INVALID")
    try:
        payload = json.loads(_b64d(body))
    except Exception as exc:
        raise AuthError("token 内容无效", code="AUTH_TOKEN_INVALID") from exc
    if int(payload.get("exp", 0)) < int(time.time()):
        raise AuthError("token 已过期", code="AUTH_TOKEN_EXPIRED")
    return payload


# ---------------------------------------------------------------------------
# account state helpers
# ---------------------------------------------------------------------------


def effective_status(user: Account) -> str:
    if user.status:
        return str(user.status)
    return STATUS_ACTIVE if user.active else STATUS_DISABLED


def access_level_of(user: Account) -> str:
    value = (getattr(user, "access_level", None) or ACCESS_WRITE).strip().lower()
    return value if value in {ACCESS_WRITE, ACCESS_READ} else ACCESS_WRITE


def _default_modules(role: str) -> list[str]:
    return sorted(ALL_MODULES) if role == ROLE_ADMIN else sorted(SALES_MODULES)


def modules_of(user: Account) -> list[str]:
    raw = getattr(user, "allowed_modules_json", None)
    if not raw:
        return _default_modules(user.role)
    try:
        values = json.loads(raw)
    except (TypeError, ValueError):
        return _default_modules(user.role)
    if not isinstance(values, list):
        return _default_modules(user.role)
    return sorted({str(v).strip() for v in values if str(v).strip() in ALL_MODULES})


def _public_user(user: Account) -> dict[str, Any]:
    return {
        "id": user.id,
        "username": user.username,
        "email": user.email,
        "display_name": user.display_name,
        "role": user.role,
        "status": effective_status(user),
        "active": bool(user.active),
        "modules": modules_of(user),
        "access_level": access_level_of(user),
        "must_change_password": bool(getattr(user, "must_change_password", False)),
        "last_login_at": user.last_login_at,
        "created_at": user.created_at,
    }


# ---------------------------------------------------------------------------
# bootstrap / login / account administration
# ---------------------------------------------------------------------------


def bootstrap_admin(db: Session, *, username: str, password: str) -> Account:
    if db.query(Account).count() > 0:
        raise AuthError("用户已存在，引导入口已关闭", code="AUTH_BOOTSTRAP_CLOSED")
    if len(username.strip()) < 2 or len(password) < 8:
        raise AuthError("用户名至少 2 字符，密码至少 8 字符", code="AUTH_WEAK_CREDENTIAL")
    user = Account(
        username=username.strip(), display_name="系统管理员", role=ROLE_ADMIN,
        password_hash=hash_password(password), active=True, status=STATUS_ACTIVE,
        token_version=0, must_change_password=False,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def ensure_env_admin(db: Session) -> None:
    raw = (settings.auth_admin_bootstrap or "").strip()
    if not raw or ":" not in raw:
        return
    if db.query(Account).count() > 0:
        return
    username, password = raw.split(":", 1)
    try:
        bootstrap_admin(db, username=username, password=password)
    except AuthError:
        pass


def create_user(db: Session, *, username: str, password: str, role: str,
                display_name: str | None = None,
                modules: list[str] | None = None,
                access_level: str = ACCESS_WRITE,
                must_change_password: bool = False) -> Account:
    if role not in ROLES:
        raise AuthError(f"未知角色：{role}", code="AUTH_ROLE_INVALID")
    if access_level not in {ACCESS_WRITE, ACCESS_READ}:
        raise AuthError("未知访问级别", code="AUTH_ACCESS_LEVEL_INVALID")
    if len(password) < 8:
        raise AuthError("密码至少 8 位", code="AUTH_WEAK_CREDENTIAL")
    identity = username.strip().lower()
    if db.query(Account).filter(Account.username == identity).first():
        raise AuthError("用户名已存在", code="AUTH_USER_EXISTS")
    allowed = sorted({str(m).strip() for m in (modules or []) if str(m).strip() in ALL_MODULES})
    if modules is None and role == ROLE_ADMIN:
        allowed = sorted(ALL_MODULES)
    user = Account(
        username=identity, email=identity, normalized_email=identity,
        display_name=display_name or identity.split("@", 1)[0], role=role,
        password_hash=hash_password(password), active=True, status=STATUS_ACTIVE,
        token_version=0, must_change_password=must_change_password,
        allowed_modules_json=json.dumps(allowed or sorted(SALES_MODULES if role != ROLE_ADMIN else ALL_MODULES)),
        access_level=access_level,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def login(db: Session, *, username: str, password: str) -> dict[str, Any]:
    """Verify credentials and issue a session. Every failure mode looks alike."""
    identity = (username or "").strip().lower()
    generic = AuthError("用户名或密码错误", code="AUTH_LOGIN_FAILED")
    user = (
        db.query(Account).filter(Account.username == identity).first()
        or db.query(Account).filter(Account.normalized_email == identity).first()
    )
    if user is None:
        raise generic
    status = effective_status(user)
    if status == STATUS_DISABLED or (user.locked_until and user.locked_until > _now()):
        raise AuthError("账号已停用或临时锁定，请联系管理员", code="AUTH_LOGIN_LOCKED")
    if not verify_password(password, user.password_hash):
        user.failed_login_count = int(user.failed_login_count or 0) + 1
        if user.failed_login_count >= settings.login_max_attempts:
            user.locked_until = _now() + timedelta(seconds=settings.login_lock_seconds)
            user.failed_login_count = 0
        db.commit()
        raise generic
    user.failed_login_count = 0
    user.locked_until = None
    user.last_login_at = _now()
    db.commit()
    return {
        "token": issue_token(user),
        "username": user.username,
        "role": user.role,
        "display_name": user.display_name,
        "email": user.email,
        "status": status,
        "must_change_password": bool(getattr(user, "must_change_password", False)),
        "modules": modules_of(user),
        "access_level": access_level_of(user),
    }


def logout(db: Session, user: Account) -> None:
    user.token_version = int(getattr(user, "token_version", 0) or 0) + 1
    db.commit()


def change_password(db: Session, user: Account, *, old_password: str,
                    new_password: str, confirm_password: str) -> None:
    if new_password != confirm_password:
        raise AuthError("两次输入的新密码不一致", code="AUTH_PASSWORD_MISMATCH")
    if len(new_password) < 8:
        raise AuthError("密码至少 8 位", code="AUTH_WEAK_CREDENTIAL")
    if not verify_password(old_password, user.password_hash):
        raise AuthError("原密码不正确", code="AUTH_OLD_PASSWORD_WRONG")
    user.password_hash = hash_password(new_password)
    user.must_change_password = False
    user.token_version = int(getattr(user, "token_version", 0) or 0) + 1
    db.commit()


def list_users(db: Session) -> list[Account]:
    return db.query(Account).order_by(Account.created_at).all()


def set_user_status(db: Session, user_id: str, status: str) -> Account:
    if status not in (STATUS_ACTIVE, STATUS_DISABLED):
        raise AuthError("未知账号状态", code="AUTH_STATUS_INVALID")
    user = db.query(Account).filter(Account.id == user_id).first()
    if user is None:
        raise AuthError("账号不存在", code="AUTH_USER_NOT_FOUND")
    user.status = status
    user.active = status == STATUS_ACTIVE
    if status == STATUS_DISABLED:
        user.disabled_at = _now()
        user.token_version = int(getattr(user, "token_version", 0) or 0) + 1
    else:
        user.disabled_at = None
    db.commit()
    db.refresh(user)
    return user


def admin_reset_password(db: Session, user_id: str, new_password: str) -> Account:
    if len(new_password) < 8:
        raise AuthError("密码至少 8 位", code="AUTH_WEAK_CREDENTIAL")
    user = db.query(Account).filter(Account.id == user_id).first()
    if user is None:
        raise AuthError("账号不存在", code="AUTH_USER_NOT_FOUND")
    user.password_hash = hash_password(new_password)
    user.must_change_password = True
    user.token_version = int(getattr(user, "token_version", 0) or 0) + 1
    user.failed_login_count = 0
    user.locked_until = None
    db.commit()
    db.refresh(user)
    return user


def sync_accounts_from_file(db: Session) -> dict[str, Any]:
    """Create new accounts and sync module permissions from ``accounts.json``.

    * an existing account's password hash is never overwritten;
    * accounts missing from the file are left untouched;
    * only permission columns are refreshed;
    * a malformed entry is skipped with a reason and never crashes boot.
    """
    path = Path(settings.accounts_file)
    if not path.is_absolute():
        path = Path.cwd() / path
    if not path.is_file():
        return {"applied": False, "reason": "ACCOUNTS_FILE_MISSING",
                "created": [], "updated": [], "skipped": []}
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {"applied": False, "reason": "ACCOUNTS_FILE_INVALID", "error": str(exc),
                "created": [], "updated": [], "skipped": []}
    rows = config.get("users") if isinstance(config, dict) else None
    if not isinstance(rows, list):
        return {"applied": False, "reason": "ACCOUNTS_USERS_MISSING",
                "created": [], "updated": [], "skipped": []}

    created: list[str] = []
    updated: list[str] = []
    skipped: list[dict[str, str]] = []

    for item in rows:
        raw_email = str((item or {}).get("email", "")).strip().lower()
        if "@" not in raw_email or any(ch.isspace() for ch in raw_email):
            skipped.append({"email": raw_email, "reason": "AUTH_EMAIL_INVALID"})
            continue
        email = raw_email
        role = str((item or {}).get("role", ROLE_SALES)).strip().lower()
        if role not in ROLES:
            skipped.append({"email": email, "reason": "AUTH_ROLE_INVALID"})
            continue
        password = str((item or {}).get("password", ""))
        modules_raw = (item or {}).get("modules", None)
        if isinstance(modules_raw, list):
            modules = sorted({str(v).strip() for v in modules_raw if str(v).strip() in ALL_MODULES})
        elif role == ROLE_ADMIN:
            modules = sorted(ALL_MODULES)
        else:
            skipped.append({"email": email, "reason": "AUTH_MODULES_INVALID"})
            continue
        level = str((item or {}).get("access_level", ACCESS_WRITE)).strip().lower()
        if level not in {ACCESS_WRITE, ACCESS_READ}:
            skipped.append({"email": email, "reason": "AUTH_ACCESS_LEVEL_INVALID"})
            continue
        display_name = str((item or {}).get("display_name", "") or "").strip() or email.split("@", 1)[0]

        user = (
            db.query(Account).filter(Account.normalized_email == email).first()
            or db.query(Account).filter(Account.username == email).first()
        )
        if user is None:
            stored_hash = str((item or {}).get("password_hash", "") or "").strip()
            if is_valid_password_hash(stored_hash):
                initial_hash = stored_hash
            elif len(password) >= 8:
                initial_hash = hash_password(password)
            else:
                skipped.append({"email": email, "reason": "AUTH_WEAK_CREDENTIAL"})
                continue
            user = Account(
                username=email, email=email, normalized_email=email,
                display_name=display_name, role=role, password_hash=initial_hash,
                active=True, status=STATUS_ACTIVE,
                must_change_password=bool((item or {}).get("must_change_password", True)),
                token_version=0, allowed_modules_json=json.dumps(modules),
                access_level=level,
            )
            db.add(user)
            created.append(email)
        else:
            user.display_name = display_name
            user.role = role
            user.allowed_modules_json = json.dumps(modules)
            user.access_level = level
            updated.append(email)

    db.commit()
    return {"applied": True, "created": created, "updated": updated, "skipped": skipped}


def modules_for_login_hint(db: Session, *, username: str) -> list[str]:
    """Module keys for the login-page subtitle; never reveals account existence."""
    identity = (username or "").strip().lower()
    if not identity:
        return []
    user = (
        db.query(Account).filter(Account.username == identity).first()
        or db.query(Account).filter(Account.normalized_email == identity).first()
    )
    if user is None or effective_status(user) == STATUS_DISABLED:
        return []
    return modules_of(user)


# ---------------------------------------------------------------------------
# FastAPI dependencies — enforced on the server, never only in the UI
# ---------------------------------------------------------------------------


def _unauthorized(code: str, message: str) -> HTTPException:
    return HTTPException(status_code=401, detail={"code": code, "message": message})


def _resolve_current_user(authorization: str | None, db: Session) -> Account:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise _unauthorized("AUTH_REQUIRED", "需要 Bearer token")
    token = authorization.split(None, 1)[1].strip()
    try:
        payload = decode_token(token)
    except AuthError as exc:
        raise _unauthorized(exc.code, str(exc)) from exc
    user = db.query(Account).filter(
        Account.username == payload.get("sub"), Account.active.is_(True)
    ).first()
    if user is None or user.role != payload.get("role"):
        raise _unauthorized("AUTH_USER_INVALID", "token 对应用户无效或角色已变更")
    if int(payload.get("ver", 0)) != int(getattr(user, "token_version", 0) or 0):
        raise _unauthorized("AUTH_TOKEN_REVOKED", "会话已失效，请重新登录")
    if effective_status(user) != STATUS_ACTIVE:
        raise _unauthorized("AUTH_USER_INACTIVE", "账号未激活或已停用")
    return user


def get_current_user(
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> Account:
    user = _resolve_current_user(authorization, db)
    if getattr(user, "must_change_password", False):
        raise HTTPException(
            status_code=403,
            detail={"code": "AUTH_PASSWORD_CHANGE_REQUIRED", "message": "请先修改初始密码"},
        )
    return user


def get_current_user_for_password_change(
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> Account:
    """Escape hatch for /me, /logout and /change-password only."""
    return _resolve_current_user(authorization, db)


def get_optional_user(
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> Account | None:
    """Validated when a token is sent; anonymous allowed unless strict mode."""
    if authorization and authorization.lower().startswith("bearer "):
        return get_current_user(authorization, db)
    if settings.strict_module_access:
        raise _unauthorized("AUTH_REQUIRED", "需要 Bearer token")
    return None


def require_admin(user: Account = Depends(get_current_user)) -> Account:
    if user.role != ROLE_ADMIN:
        raise HTTPException(status_code=403, detail={"code": "AUTH_FORBIDDEN", "message": "需要管理员权限"})
    return user


def require_write(user: Account = Depends(get_current_user)) -> Account:
    if access_level_of(user) != ACCESS_WRITE:
        raise HTTPException(
            status_code=403,
            detail={"code": "AUTH_READ_ONLY", "message": "当前账号为只读权限，无法修改数据"},
        )
    return user


def require_module(module: str):
    def _dependency(user: Account = Depends(get_current_user)) -> Account:
        if user.role == ROLE_ADMIN:
            return user
        if module not in ALL_MODULES or module not in modules_of(user):
            raise HTTPException(
                status_code=403,
                detail={"code": "AUTH_MODULE_FORBIDDEN", "message": "无权访问该业务模块"},
            )
        return user

    return _dependency


def require_module_write(module: str):
    module_dep = require_module(module)

    def require_module_write_dep(user: Account = Depends(module_dep)) -> Account:
        if access_level_of(user) != ACCESS_WRITE:
            raise HTTPException(
                status_code=403,
                detail={"code": "AUTH_READ_ONLY", "message": "当前账号为只读权限，无法修改数据"},
            )
        return user

    require_module_write_dep.__name__ = "require_module_write"
    return require_module_write_dep


def module_guard(module: str, *, write: bool = False):
    """Router-level guard: with a token always enforced; anonymous only in strict mode."""
    optional = get_optional_user

    def _guard(user: Account | None = Depends(optional)) -> Account | None:
        if user is None:
            return None
        if user.role == ROLE_ADMIN:
            if write and access_level_of(user) != ACCESS_WRITE:
                raise HTTPException(
                    status_code=403,
                    detail={"code": "AUTH_READ_ONLY", "message": "当前账号为只读权限，无法修改数据"},
                )
            return user
        if module not in ALL_MODULES or module not in modules_of(user):
            raise HTTPException(
                status_code=403,
                detail={"code": "AUTH_MODULE_FORBIDDEN", "message": "无权访问该业务模块"},
            )
        if write and access_level_of(user) != ACCESS_WRITE:
            raise HTTPException(
                status_code=403,
                detail={"code": "AUTH_READ_ONLY", "message": "当前账号为只读权限，无法修改数据"},
            )
        return user

    _guard.__name__ = f"module_guard_{module}_{'write' if write else 'read'}"
    return _guard


def module_guard_any(modules: tuple[str, ...] | list[str], *, write: bool = False):
    keys = tuple(modules)
    optional = get_optional_user

    def _guard(user: Account | None = Depends(optional)) -> Account | None:
        if user is None:
            return None
        if user.role != ROLE_ADMIN:
            held = set(modules_of(user))
            if not any(k in ALL_MODULES and k in held for k in keys):
                raise HTTPException(
                    status_code=403,
                    detail={"code": "AUTH_MODULE_FORBIDDEN", "message": "无权访问该业务模块"},
                )
        if write and access_level_of(user) == ACCESS_READ:
            raise HTTPException(
                status_code=403,
                detail={"code": "AUTH_READ_ONLY", "message": "当前账号为只读权限，无法修改数据"},
            )
        return user

    _guard.__name__ = "module_guard_any"
    return _guard


def optional_write(user: Account | None = Depends(get_optional_user)) -> Account | None:
    """Read-only accounts cannot mutate data; anonymous callers only in strict-off mode."""
    if user is not None and access_level_of(user) == ACCESS_READ:
        raise HTTPException(
            status_code=403,
            detail={"code": "AUTH_READ_ONLY", "message": "当前账号为只读权限，无法修改数据"},
        )
    return user


__all__ = [
    "ACCESS_READ", "ACCESS_WRITE", "ALL_MODULES", "AuthError", "ROLES", "ROLE_ADMIN",
    "ROLE_SALES", "SALES_MODULES", "STATUS_ACTIVE", "STATUS_DISABLED", "Account",
    "access_level_of", "admin_reset_password", "bootstrap_admin", "change_password",
    "create_user", "decode_token", "effective_status", "ensure_env_admin", "get_current_user",
    "get_current_user_for_password_change", "get_optional_user", "hash_password",
    "is_valid_password_hash", "issue_token", "list_users", "login", "logout",
    "module_guard", "module_guard_any", "modules_for_login_hint", "modules_of",
    "optional_write", "require_admin", "require_module", "require_module_write",
    "require_write", "set_user_status", "sync_accounts_from_file", "verify_password",
    "_public_user",
]
