"""WeChat mini-program login adapter for the authoritative FastAPI backend.

Flow:
  1. Mini program calls ``wx.login()`` and sends the temporary ``code``;
  2. Server exchanges it with WeChat ``code2Session`` using ``WX_APPID`` and
     ``WX_APPSECRET`` (environment variables ONLY, never committed/logged);
  3. ``openid`` is bound to a local ``Account`` in the additive
     ``wx_openid_bindings`` table; ``session_key`` stays server-side;
  4. Server issues its own HMAC bearer token via ``services.auth.issue_token``.

No solver, Validator, V351 or composite logic is duplicated here. Missing
WeChat credentials return ``503 WX_CONFIG_MISSING`` — never a forged login.
"""
from __future__ import annotations

import logging
import os
import re
import secrets
from datetime import datetime, timezone
from typing import Any

import httpx
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.api.common import envelope
from app.api.miniprogram_auth_orm import WxOpenidUser, ensure_tables
from app.db.session import get_db
from app.models.auth import Account
from app.services.auth import service as qauth

miniprogram_auth_router = APIRouter(prefix="/miniprogram/auth")


class _WechatSecretRedactingFilter(logging.Filter):
    """Keep the AppSecret out of httpx INFO logs even when debug logging is on."""

    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        if "jscode2session" in msg and "secret=" in msg:
            record.msg = re.sub(r"secret=[^&\s]+", "secret=<redacted>", msg)
            record.args = ()
        return True


logging.getLogger("httpx").addFilter(_WechatSecretRedactingFilter())


class WechatLoginIn(BaseModel):
    code: str = Field(min_length=1, max_length=128)


class WechatBinding(BaseModel):
    username: str
    display_name: str | None = None
    role: str
    bound: bool = True


def _read_local_secret(path: str) -> str:
    """Read a server-local secret file; never echo its content anywhere."""
    if not path:
        return ""
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return handle.read().strip()
    except OSError:
        return ""


def _wx_credentials() -> tuple[str, str]:
    """Credentials come from server env only; WX_APPSECRET_FILE is an optional
    local-file alternative so the secret never appears in shell history."""
    appid = os.environ.get("WX_APPID", "").strip()
    secret = os.environ.get("WX_APPSECRET", "").strip()
    if not secret:
        secret = _read_local_secret(os.environ.get("WX_APPSECRET_FILE", "").strip())
    return appid, secret


def _config_error() -> HTTPException:
    return HTTPException(
        status_code=503,
        detail={
            "code": "WX_CONFIG_MISSING",
            "message": "微信登录服务端未配置：请设置 WX_APPID 与 WX_APPSECRET（或 WX_APPSECRET_FILE，仅服务端）。",
        },
    )


def _code2session(code: str) -> dict[str, Any]:
    appid, secret = _wx_credentials()
    if not appid or not secret:
        raise _config_error()
    url = os.environ.get(
        "WX_CODE2SESSION_URL",
        "https://api.weixin.qq.com/sns/jscode2session",
    )
    # Never send AppSecret to a non-WeChat host outside test environments.
    if os.environ.get("SPF_APP_ENV", "").strip().lower() != "test" and not url.startswith("https://api.weixin.qq.com/"):
        raise HTTPException(
            status_code=503,
            detail={"code": "WX_CODE2SESSION_URL_INVALID", "message": "微信登录接口地址不合法。"},
        )
    try:
        resp = httpx.get(
            url,
            params={
                "appid": appid,
                "secret": secret,
                "js_code": code,
                "grant_type": "authorization_code",
            },
            timeout=8.0,
        )
        payload = resp.json()
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail={"code": "WX_CODE2SESSION_NETWORK", "message": f"微信登录服务不可用：{type(exc).__name__}"},
        ) from exc

    errcode = payload.get("errcode")
    if errcode not in (None, 0):
        wx_msg = str(payload.get("errmsg", "") or "")
        if errcode in (40029, 40163):
            wx_msg = "临时登录凭证 code 无效或已被使用，请重新点击微信一键登录"
        raise HTTPException(
            status_code=401,
            detail={
                "code": "WX_CODE2SESSION_FAILED",
                "message": f"微信登录失败(errcode={errcode})：{wx_msg}",
                "wx_errcode": errcode,
            },
        )
    openid = payload.get("openid")
    if not openid:
        raise HTTPException(
            status_code=401,
            detail={"code": "WX_OPENID_MISSING", "message": "微信未返回 openid，登录失败。"},
        )
    return {
        "openid": str(openid),
        "session_key": payload.get("session_key", ""),
        "unionid": payload.get("unionid"),
    }


def _find_or_create_user(db, openid: str, session_key: str, unionid: str | None) -> Account:
    """Bind OpenID to a local Account; create a write-enabled sales account on first login."""
    ensure_tables()
    row = db.execute(select(WxOpenidUser).where(WxOpenidUser.openid == openid)).scalars().first()
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    if row is not None:
        row.session_key = session_key
        row.unionid = unionid
        row.last_login_at = now
        db.commit()
        user = db.query(Account).filter(Account.username == row.username).first()
        if user is None or not user.active or qauth.effective_status(user) != qauth.STATUS_ACTIVE:
            raise HTTPException(
                status_code=403,
                detail={"code": "WX_USER_DISABLED", "message": "绑定账号已停用，请联系管理员。"},
            )
        return user

    base = "wx_" + secrets.token_hex(6)
    username = base
    suffix = 0
    while db.query(Account).filter(Account.username == username).first() is not None:
        suffix += 1
        username = f"{base}_{suffix}"
    created_username = None
    try:
        user = qauth.create_user(
            db,
            username=username,
            password=secrets.token_urlsafe(32),
            role=qauth.ROLE_SALES,
            display_name="微信用户",
            modules=sorted(qauth.SALES_MODULES),
            access_level=qauth.ACCESS_WRITE,
            must_change_password=False,
        )
        created_username = user.username
        db.add(WxOpenidUser(
            openid=openid,
            username=user.username,
            unionid=unionid,
            session_key=session_key,
            created_at=now,
            last_login_at=now,
        ))
        db.commit()
        return user
    except IntegrityError:
        # Two concurrent wx.login callbacks for the same openid: the winner's
        # binding already exists. Reuse it and clean up the orphan account.
        db.rollback()
        row = db.execute(select(WxOpenidUser).where(WxOpenidUser.openid == openid)).scalars().first()
        if row is None:
            raise
        if created_username:
            orphan = db.query(Account).filter(Account.username == created_username).first()
            if orphan is not None:
                db.delete(orphan)
                db.commit()
        row.session_key = session_key
        row.unionid = unionid
        row.last_login_at = now
        db.commit()
        user = db.query(Account).filter(Account.username == row.username).first()
        if user is None or not user.active or qauth.effective_status(user) != qauth.STATUS_ACTIVE:
            raise HTTPException(
                status_code=403,
                detail={"code": "WX_USER_DISABLED", "message": "绑定账号已停用，请联系管理员。"},
            )
        return user


@miniprogram_auth_router.post("/wechat-login")
def wechat_login(payload: WechatLoginIn, request: Request):
    session = _code2session(payload.code.strip())
    db = None
    try:
        db = next(get_db())
        user = _find_or_create_user(
            db, session["openid"], session["session_key"], session.get("unionid")
        )
        token = qauth.issue_token(user)
        data = {
            "token": token,
            "user": {
                "username": user.username,
                "display_name": user.display_name,
                "role": user.role,
            },
            "binding": WechatBinding(
                username=user.username,
                display_name=user.display_name,
                role=user.role,
                bound=True,
            ).model_dump(),
        }
        # Never return openid / session_key / unionid to the client.
        return envelope(request, data)
    finally:
        if db is not None:
            db.close()


@miniprogram_auth_router.get("/config-status")
def config_status(request: Request):
    """Boolean-only diagnostics; never exposes credential values."""
    appid, secret = _wx_credentials()
    return envelope(request, {
        "configured": bool(appid and secret),
        "appid_configured": bool(appid),
        "appsecret_configured": bool(secret),
        "hint": "" if (appid and secret) else "服务端需设置 WX_APPID 与 WX_APPSECRET（或 WX_APPSECRET_FILE）",
    })
