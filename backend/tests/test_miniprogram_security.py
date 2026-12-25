"""W1 security suite: strict auth, WeChat adapter, permission matrix, ownership.

All data is synthetic and every test uses an isolated SQLite database via the
``app_env`` fixture. Real WeChat credentials are never required or read here;
``code2Session`` is mocked explicitly and the real-device path is BLOCKED.
"""
from __future__ import annotations

import pytest

from app.core.config import settings
from app.db.session import get_db
from app.services.auth import service as qauth


def _token(client, username: str, password: str) -> str:
    resp = client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": password},
    )
    assert resp.status_code == 200, resp.text[:300]
    return resp.json()["data"]["token"]


def _make_user(client, username: str, *, role: str = qauth.ROLE_SALES,
               access_level: str = qauth.ACCESS_WRITE) -> str:
    password = "TestPass!23456"
    db = next(get_db())
    try:
        qauth.create_user(
            db, username=username, password=password, role=role,
            access_level=access_level, must_change_password=False,
        )
    finally:
        db.close()
    return _token(client, username, password)


def test_strict_default_denies_anonymous_writes(app_env, monkeypatch):
    monkeypatch.setattr(settings, "strict_module_access", True, raising=False)
    payload = {"case_key": "MP-STRICT-001", "snapshot": {"per_bin": []}}
    resp = app_env.post("/api/v1/loading/simple-packing/v351/plans", json=payload)
    assert resp.status_code == 401, resp.text[:300]
    assert resp.json()["error"]["code"] == "AUTH_REQUIRED"

    # Public template read remains available.
    tpl = app_env.get("/api/v1/miniprogram/templates")
    assert tpl.status_code == 200, tpl.text[:300]
    assert tpl.json()["data"]["templates"][0]["template_id"] == "general_packing_import_v1"


def test_template_download_integrity(app_env):
    resp = app_env.get("/api/v1/miniprogram/templates/general_packing_import_v1/download")
    assert resp.status_code == 200, resp.text[:300]
    assert resp.headers["X-Template-Sha256"] == (
        "751290f285f4c6bfa8e845a3b121c625a5e2299e523b3274e6972d8204094b0d"
    )
    assert resp.content[:2] == b"PK"


def test_wechat_login_mock_binding_and_no_secret_leak(app_env, monkeypatch):
    from app.api import miniprogram_auth as adapter

    status = app_env.get("/api/v1/miniprogram/auth/config-status")
    assert status.status_code == 200
    assert status.json()["data"]["configured"] is False

    monkeypatch.delenv("WX_APPID", raising=False)
    monkeypatch.delenv("WX_APPSECRET", raising=False)
    missing = app_env.post("/api/v1/miniprogram/auth/wechat-login", json={"code": "mock-code"})
    assert missing.status_code == 503
    assert missing.json()["error"]["code"] == "WX_CONFIG_MISSING"

    calls = {"n": 0}

    def _mock_code2session(code: str):
        calls["n"] += 1
        return {"openid": "synthetic-openid-mp-001", "session_key": "synthetic-session-key",
                "unionid": "synthetic-unionid"}

    monkeypatch.setattr(adapter, "_code2session", _mock_code2session)
    first = app_env.post("/api/v1/miniprogram/auth/wechat-login", json={"code": "mock-code-1"})
    assert first.status_code == 200, first.text[:300]
    d1 = first.json()["data"]
    assert d1["token"] and d1["binding"]["bound"] is True
    for sensitive in ("synthetic-openid-mp-001", "synthetic-session-key", "synthetic-unionid"):
        assert sensitive not in first.text

    second = app_env.post("/api/v1/miniprogram/auth/wechat-login", json={"code": "mock-code-2"})
    assert second.status_code == 200
    assert second.json()["data"]["user"]["username"] == d1["user"]["username"]

    me = app_env.get("/api/v1/auth/me", headers={"Authorization": "Bearer " + d1["token"]})
    assert me.status_code == 200, me.text[:300]


def test_permission_matrix_and_resource_ownership(app_env, monkeypatch):
    monkeypatch.setattr(settings, "strict_module_access", True, raising=False)
    admin = _make_user(app_env, "mp_admin", role=qauth.ROLE_ADMIN)
    readonly = _make_user(app_env, "mp_readonly", access_level=qauth.ACCESS_READ)
    alice = _make_user(app_env, "mp_alice")
    bob = _make_user(app_env, "mp_bob")

    # Synthetic fixture explicitly declares legacy anchor policy (authoritative
    # anchor policy itself is untouched).
    payload = {"case_key": "MP-OWNER-001", "snapshot": {"per_bin": []},
               "anchor_policy": "legacy"}
    r_ro = app_env.post("/api/v1/loading/simple-packing/v351/plans",
                        json=payload, headers={"Authorization": "Bearer " + readonly})
    assert r_ro.status_code == 403, r_ro.text[:300]
    assert r_ro.json()["error"]["code"] == "AUTH_READ_ONLY"

    r_alice = app_env.post("/api/v1/loading/simple-packing/v351/plans",
                           json=payload, headers={"Authorization": "Bearer " + alice})
    assert r_alice.status_code == 200, r_alice.text[:300]
    plan_id = r_alice.json()["data"]["id"]

    r_bob = app_env.get(f"/api/v1/loading/simple-packing/v351/plans/{plan_id}",
                        headers={"Authorization": "Bearer " + bob})
    assert r_bob.status_code == 403, r_bob.text[:300]
    assert r_bob.json()["error"]["code"] == "RESOURCE_FORBIDDEN"

    r_bob_hist = app_env.get("/api/v1/loading/simple-packing/v351/history?case_key=MP-OWNER-001",
                             headers={"Authorization": "Bearer " + bob})
    assert r_bob_hist.status_code == 403

    r_admin = app_env.get(f"/api/v1/loading/simple-packing/v351/plans/{plan_id}",
                          headers={"Authorization": "Bearer " + admin})
    assert r_admin.status_code == 200, r_admin.text[:300]

    r_owner = app_env.get(f"/api/v1/loading/simple-packing/v351/plans/{plan_id}",
                          headers={"Authorization": "Bearer " + alice})
    assert r_owner.status_code == 200


def test_disabled_user_token_rejected(app_env, monkeypatch):
    monkeypatch.setattr(settings, "strict_module_access", True, raising=False)
    tok = _make_user(app_env, "mp_disabled")
    db = next(get_db())
    try:
        user = db.query(qauth.Account).filter(qauth.Account.username == "mp_disabled").first()
        qauth.set_user_status(db, user.id, qauth.STATUS_DISABLED)
    finally:
        db.close()
    resp = app_env.get("/api/v1/auth/me", headers={"Authorization": "Bearer " + tok})
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] in {"AUTH_USER_INVALID", "AUTH_USER_INACTIVE"}


def test_wechat_credentials_from_local_secret_file_and_code2session(app_env, tmp_path, monkeypatch):
    """Real code2Session request shape with a server-local secret file; zero leakage."""
    from app.api import miniprogram_auth as adapter

    secret_value = "synthetic-local-secret-ONLY-IN-TEST"
    secret_file = tmp_path / "wx_appsecret.txt"
    secret_file.write_text(secret_value + "\n", encoding="utf-8")
    monkeypatch.setenv("WX_APPID", "wxacb2904f91ed560f")
    monkeypatch.delenv("WX_APPSECRET", raising=False)
    monkeypatch.setenv("WX_APPSECRET_FILE", str(secret_file))
    monkeypatch.delenv("WX_CODE2SESSION_URL", raising=False)

    status = app_env.get("/api/v1/miniprogram/auth/config-status")
    assert status.status_code == 200
    assert status.json()["data"]["configured"] is True
    assert status.json()["data"]["appsecret_configured"] is True
    assert secret_value not in status.text

    class _FakeResponse:
        def json(self):
            return {"openid": "synthetic-openid-file-001", "session_key": "synthetic-sk", "unionid": None}

    captured = {}

    def _fake_get(url, *, params, timeout):
        captured["url"] = url
        captured["params"] = params
        return _FakeResponse()

    monkeypatch.setattr(adapter.httpx, "get", _fake_get)
    resp = app_env.post("/api/v1/miniprogram/auth/wechat-login", json={"code": "synthetic-code-abc"})
    assert resp.status_code == 200, resp.text[:300]
    assert captured["url"] == "https://api.weixin.qq.com/sns/jscode2session"
    assert captured["params"]["appid"] == "wxacb2904f91ed560f"
    assert captured["params"]["secret"] == secret_value
    assert captured["params"]["js_code"] == "synthetic-code-abc"
    assert captured["params"]["grant_type"] == "authorization_code"
    for sensitive in (secret_value, "synthetic-openid-file-001", "synthetic-sk"):
        assert sensitive not in resp.text

    token = resp.json()["data"]["token"]
    me = app_env.get("/api/v1/auth/me", headers={"Authorization": "Bearer " + token})
    assert me.status_code == 200, me.text[:300]


def test_code2session_rejects_used_code_and_non_wechat_url(app_env, monkeypatch):
    """Used one-time code gets an actionable message; secret never leaves WeChat host."""
    from app.api import miniprogram_auth as adapter

    monkeypatch.setenv("WX_APPID", "wxacb2904f91ed560f")
    monkeypatch.setenv("WX_APPSECRET", "synthetic-env-secret")
    monkeypatch.delenv("WX_APPSECRET_FILE", raising=False)
    monkeypatch.delenv("WX_CODE2SESSION_URL", raising=False)
    monkeypatch.setenv("SPF_APP_ENV", "prod")

    class _FakeResponse:
        def json(self):
            return {"errcode": 40163, "errmsg": "code been used"}

    monkeypatch.setattr(adapter.httpx, "get", lambda *a, **kw: _FakeResponse())
    resp = app_env.post("/api/v1/miniprogram/auth/wechat-login", json={"code": "used-code"})
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "WX_CODE2SESSION_FAILED"
    assert "已被使用" in resp.json()["error"]["message"]
    assert "synthetic-env-secret" not in resp.text

    monkeypatch.setenv("WX_CODE2SESSION_URL", "https://evil.example.com/steal")
    bad = app_env.post("/api/v1/miniprogram/auth/wechat-login", json={"code": "x"})
    assert bad.status_code == 503
    assert bad.json()["error"]["code"] == "WX_CODE2SESSION_URL_INVALID"


def test_concurrent_wechat_login_same_openid(app_env, monkeypatch):
    """Two simultaneous callbacks for one openid must both succeed with one binding."""
    from concurrent.futures import ThreadPoolExecutor
    from app.api import miniprogram_auth as adapter

    monkeypatch.setattr(adapter, "_code2session", lambda _code: {
        "openid": "synthetic-openid-concurrent-001", "session_key": "sk", "unionid": None,
    })
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(app_env.post, "/api/v1/miniprogram/auth/wechat-login",
                        json={"code": f"synthetic-code-{i}"})
            for i in range(2)
        ]
        results = [f.result() for f in futures]
    assert all(r.status_code == 200 for r in results), [r.text[:300] for r in results]
    assert results[0].json()["data"]["user"]["username"] == results[1].json()["data"]["user"]["username"]


def test_httpx_log_redacts_wx_secret(caplog):
    """AppSecret never appears in httpx INFO logs."""
    import logging
    logger = logging.getLogger("httpx")
    with caplog.at_level(logging.INFO, logger="httpx"):
        logger.info("HTTP Request: GET https://api.weixin.qq.com/sns/jscode2session?appid=wx1&secret=TOPSECRET123&js_code=x")
    assert "TOPSECRET123" not in caplog.text
    assert "secret=<redacted>" in caplog.text


