"""双凭证会话测试：access 30 分钟 / refresh 7 天 / 网关透明续签。

覆盖：
1. 登录同时下发两个 cookie，并按配置给出 TTL；
2. access 有效时正常访问；
3. access 缺失 / 已过期时，靠 refresh 自动续签（响应里带回新 zf_at）；
4. 两种凭证都无效、被篡改、被吊销 → 1100；
5. 改密、退出、全部下线后旧凭证立即失效；
6. 升级前的 v1 单 token 仍可识别（过渡期不把人踢下线）。
"""

from __future__ import annotations

import time

from conftest import Client, new_user

from app.core import errors
from app.core.config import settings
from app.core.security import issue_access_token


def _set_cookie_headers(resp) -> list[str]:
    return [v for k, v in resp.headers if k.lower() == "set-cookie"]


def test_login_issues_both_cookies():
    client, _user = new_user()
    resp = client.request(
        "POST",
        "/api/v1/auth/login",
        json={"username": "nobody_should_fail", "password": "x"},
    )
    assert resp.json["code"] == errors.BAD_CREDENTIALS

    # 用已注册用户重新登录，检查响应头
    c2, info = new_user()
    again = c2.request(
        "POST", "/api/v1/auth/login", json={"username": info["username"], "password": info["password"]}
    )
    assert again.json["code"] == 0
    assert again.json["data"]["access_expires_in"] == settings.access_token_minutes * 60

    cookies = " | ".join(_set_cookie_headers(again))
    assert f"{settings.access_cookie_name}=" in cookies
    assert f"{settings.refresh_cookie_name}=" in cookies
    # access 是 30 分钟，refresh 是 7 天
    assert "Max-Age=1800" in cookies
    assert "Max-Age=604800" in cookies


def test_access_works_and_is_http_only():
    client, _user = new_user()
    resp = client.get("/api/v1/me")
    assert resp.json["code"] == 0
    for value in _set_cookie_headers(resp):
        if settings.access_cookie_name in value:
            assert "HttpOnly" in value


def test_expired_access_is_renewed_by_refresh():
    client, info = new_user()
    # 造一张签名有效但已过期的 access，替换掉浏览器里的那张
    client.cookies[settings.access_cookie_name] = issue_access_token(info["id"], 0, ttl_seconds=-5)
    assert settings.refresh_cookie_name in client.cookies

    resp = client.get("/api/v1/me")
    assert resp.json["code"] == 0
    renewed = [v for v in _set_cookie_headers(resp) if settings.access_cookie_name in v]
    assert renewed, "透明续签应返回新的 zf_at"
    # 新 access 已经写进客户端 cookie 罐，再请求一次不该再次续签
    resp2 = client.get("/api/v1/me")
    assert resp2.json["code"] == 0
    assert not [v for v in _set_cookie_headers(resp2) if settings.access_cookie_name in v]


def test_refresh_cookie_alone_is_enough():
    client, _user = new_user()
    client.cookies.pop(settings.access_cookie_name)
    resp = client.get("/api/v1/me")
    assert resp.json["code"] == 0
    assert [v for v in _set_cookie_headers(resp) if settings.access_cookie_name in v]


def test_no_credentials_is_unauthorized():
    client = Client()
    body = client.err("GET", "/api/v1/me", errors.UNAUTHORIZED, http=401)
    assert body["data"] is None


def test_tampered_access_is_rejected():
    client, _user = new_user()
    token = client.cookies[settings.access_cookie_name]
    head, _, sig = token.rpartition(".")
    client.cookies[settings.access_cookie_name] = head + ".deadbeef"
    client.cookies.pop(settings.refresh_cookie_name)  # 断掉续签退路
    client.err("GET", "/api/v1/me", errors.UNAUTHORIZED, http=401)


def test_refresh_endpoint_reissues_access():
    client, _user = new_user()
    client.cookies.pop(settings.access_cookie_name)
    data = client.ok("POST", "/api/v1/auth/refresh")
    assert data["access_expires_in"] == settings.access_token_minutes * 60
    assert settings.access_cookie_name in client.cookies


def test_refresh_rejects_when_logged_out():
    client, _user = new_user()
    client.ok("POST", "/api/v1/auth/logout")
    assert settings.refresh_cookie_name not in client.cookies
    client.err("POST", "/api/v1/auth/refresh", errors.UNAUTHORIZED, http=401)


def test_logout_does_not_kill_other_devices():
    phone, info = new_user()
    desktop = Client()
    desktop.ok(
        "POST", "/api/v1/auth/login", json={"username": info["username"], "password": info["password"]}
    )
    phone.ok("POST", "/api/v1/auth/logout")
    assert desktop.ok("GET", "/api/v1/me")["user"]["username"] == info["username"]


def test_change_password_revokes_other_sessions():
    other, info = new_user()
    me = Client()
    me.ok(
        "POST", "/api/v1/auth/login", json={"username": info["username"], "password": info["password"]}
    )
    me.ok(
        "PATCH",
        "/api/v1/me/password",
        json={
            "current_password": info["password"],
            "new_password": "NewPassw0rd!",
            "new_password_confirm": "NewPassw0rd!",
        },
    )
    # 当前设备被重签，仍然可用
    assert me.ok("GET", "/api/v1/me")["user"]["username"] == info["username"]
    # 另一台设备的 refresh 已被吊销，续签失败 → 需要重新登录
    other.cookies.pop(settings.access_cookie_name)
    other.err("GET", "/api/v1/me", errors.UNAUTHORIZED, http=401)


def test_logout_all_revokes_every_device():
    phone, info = new_user()
    desktop = Client()
    desktop.ok(
        "POST", "/api/v1/auth/login", json={"username": info["username"], "password": info["password"]}
    )
    phone.ok("POST", "/api/v1/auth/logout-all")
    desktop.cookies.pop(settings.access_cookie_name)
    desktop.err("GET", "/api/v1/me", errors.UNAUTHORIZED, http=401)


def test_session_endpoint_reports_ttl_and_devices():
    client, info = new_user()
    Client().ok(
        "POST", "/api/v1/auth/login", json={"username": info["username"], "password": info["password"]}
    )
    data = client.ok("GET", "/api/v1/auth/session")
    assert data["access_ttl"] == settings.access_token_minutes * 60
    assert data["refresh_ttl"] == settings.refresh_token_days * 86400
    assert 0 < data["refresh_remaining"] <= settings.refresh_token_days * 86400
    assert data["device_count"] >= 2


def test_legacy_single_token_still_accepted():
    """升级前发出去的 v1 cookie 还能用 7 天，不会把人当场踢下线。"""
    client, info = new_user()
    legacy = _legacy_token(info["id"], 0)
    fresh = Client()
    fresh.cookies[settings.cookie_name] = legacy
    assert fresh.ok("GET", "/api/v1/me")["user"]["username"] == info["username"]


def test_access_with_stale_credential_version_is_stale():
    client, info = new_user()
    client.cookies[settings.access_cookie_name] = issue_access_token(info["id"], 99)
    client.cookies.pop(settings.refresh_cookie_name)
    client.err("GET", "/api/v1/me", errors.CREDENTIAL_STALE, http=401)


def test_refresh_token_never_written_in_plain_text():
    """库里只能看到 sha256，明文 refresh 不出现在 auth_sessions 任何列。"""
    import sqlite3

    from conftest import TEST_DB

    client, info = new_user()
    raw = client.cookies[settings.refresh_cookie_name]
    conn = sqlite3.connect(str(TEST_DB))
    try:
        rows = conn.execute(
            "SELECT token_hash FROM auth_sessions WHERE user_id = ?", (info["id"],)
        ).fetchall()
    finally:
        conn.close()
    assert rows, "登录应写入 auth_sessions"
    assert all(row[0] != raw for row in rows)
    assert all(len(row[0]) == 64 for row in rows)


def _legacy_token(user_id: int, cred_version: int) -> str:
    """按 v1 格式手工签一张老 token（模拟升级前浏览器里的那份）。"""
    import base64
    import hashlib
    import hmac

    issued = int(time.time())
    payload = f"v1.{user_id}.{cred_version}.{issued}"
    digest = hmac.new(
        settings.secret_key.encode("utf-8"), payload.encode("ascii"), hashlib.sha256
    ).digest()
    sig = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return f"{payload}.{sig}"