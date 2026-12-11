"""API-01~09：注册 / 登录 / 退出 / 资料 / 统计 / 设置 / 改密 / 改邮箱。

断言口径对齐《接口文档》v1.1 与《开发注意事项清单》账号组。
"""

from __future__ import annotations

from conftest import Client, new_user, unique


# ---------------------------------------------------------------- 注册
def test_register_success_returns_user_id(client: Client):
    name = unique("reg")
    data = client.ok(
        "POST",
        "/api/v1/auth/register",
        json={"username": name, "password": "Passw0rd!", "password_confirm": "Passw0rd!", "email": f"{name}@mail.com"},
    )
    assert data["user_id"] > 0
    assert data["username"] == name
    assert "zf_token" not in client.cookies  # 注册不自动登录


def test_register_duplicate_username(client: Client, user):
    _c, u = user
    body = client.err(
        "POST",
        "/api/v1/auth/register",
        code=1102,
        json={"username": u["username"], "password": "Passw0rd!", "password_confirm": "Passw0rd!", "email": f"{unique('e')}@mail.com"},
    )
    assert "用户名" in body["message"]


def test_register_duplicate_email(client: Client, user):
    _c, u = user
    client.err(
        "POST",
        "/api/v1/auth/register",
        code=1103,
        json={"username": unique("x"), "password": "Passw0rd!", "password_confirm": "Passw0rd!", "email": u["email"]},
    )


def test_register_validations(client: Client):
    cases = [
        ({"username": "", "password": "Passw0rd!", "password_confirm": "Passw0rd!", "email": "a@b.com"}, "用户名"),
        ({"username": "ab", "password": "Passw0rd!", "password_confirm": "Passw0rd!", "email": "a@b.com"}, "用户名"),
        ({"username": unique("v"), "password": "", "password_confirm": "", "email": "a@b.com"}, "密码"),
        ({"username": unique("v"), "password": "123", "password_confirm": "123", "email": "a@b.com"}, "密码"),
        ({"username": unique("v"), "password": "Passw0rd!", "password_confirm": "Other1!", "email": "a@b.com"}, "不一致"),
        ({"username": unique("v"), "password": "Passw0rd!", "password_confirm": "Passw0rd!", "email": "bad"}, "邮箱"),
        ({"username": unique("v"), "password": "Passw0rd!", "password_confirm": "Passw0rd!", "email": ""}, "邮箱"),
    ]
    for payload, keyword in cases:
        body = client.err("POST", "/api/v1/auth/register", code=1001, json=payload)
        assert keyword in body["message"], f"{payload} -> {body['message']}"


def test_register_trims_whitespace(client: Client):
    name = unique("ws")
    data = client.ok(
        "POST",
        "/api/v1/auth/register",
        json={"username": f"  {name}  ", "password": "Passw0rd!", "password_confirm": "Passw0rd!", "email": f"{name}@mail.com"},
    )
    assert data["username"] == name


# ---------------------------------------------------------------- 登录 / 退出
def test_login_sets_cookie_and_returns_user(client: Client, user):
    _c, u = user
    fresh = Client()
    data = fresh.ok("POST", "/api/v1/auth/login", json={"username": u["username"], "password": u["password"]})
    assert data["user"]["username"] == u["username"]
    # 双凭证：30 分钟的 access + 7 天的 refresh
    assert "zf_at" in fresh.cookies and "zf_rt" in fresh.cookies
    assert fresh.cookies["zf_at"].startswith("v2.at.")
    assert data["access_expires_in"] == 1800


def test_login_wrong_password_and_unknown_user_same_code(client: Client, user):
    _c, u = user
    body1 = client.err("POST", "/api/v1/auth/login", code=1101, json={"username": u["username"], "password": "Wrong123!"})
    body2 = client.err("POST", "/api/v1/auth/login", code=1101, json={"username": unique("nouser"), "password": "Passw0rd!"})
    assert body1["message"] == body2["message"], "账号不存在与密码错误必须同一文案，避免枚举账号"


def test_logout_idempotent(client: Client, user):
    c, _u = user
    c.ok("POST", "/api/v1/auth/logout")
    assert "zf_at" not in c.cookies and "zf_rt" not in c.cookies
    c.ok("POST", "/api/v1/auth/logout")  # 未登录再退也成功


# ---------------------------------------------------------------- 鉴权
def test_unauthenticated_gets_401_and_1100(client: Client):
    for method, path in [
        ("GET", "/api/v1/me"),
        ("GET", "/api/v1/me/stats"),
        ("GET", "/api/v1/me/settings"),
        ("PATCH", "/api/v1/me/settings"),
        ("GET", "/api/v1/tracks"),
        ("GET", "/api/v1/tracks/completed"),
        ("GET", "/api/v1/notifications"),
        ("GET", "/api/v1/notifications/unread-count"),
        ("GET", "/api/v1/calendar"),
    ]:
        client.err(method, path, code=1100, http=401, json={} if method == "PATCH" else None)


def test_invalid_cookie_gets_401(client: Client):
    client.cookies["zf_token"] = "v1.1.0.0000000000.deadbeef"
    client.err("GET", "/api/v1/me", code=1100, http=401)


def test_tampered_token_rejected(client: Client, user):
    c, _u = user
    token = c.cookies["zf_at"]
    parts = token.split(".")
    parts[-1] = "0" * len(parts[-1])
    c.cookies["zf_at"] = ".".join(parts)
    c.cookies.pop("zf_rt", None)  # 断掉续签退路，确认篡改本身被拒
    c.err("GET", "/api/v1/me", code=1100, http=401)


# ---------------------------------------------------------------- 资料 / 统计 / 设置
def test_get_me(user):
    c, u = user
    data = c.ok("GET", "/api/v1/me")
    assert set(data) == {"user", "stats"}, f"API-04 返回结构: {sorted(data)}"
    assert data["user"]["username"] == u["username"]
    assert data["user"]["email"] == u["email"]
    assert set(data["user"]) >= {"id", "username", "email", "created_at"}
    assert data["stats"]["total"] == 0
    assert "password" not in str(data), "不得回传密码相关字段"


def test_stats_zero_state(user):
    c, _u = user
    data = c.ok("GET", "/api/v1/me/stats")
    assert data["total"] == 0
    assert data["completion_rate"] is None, "分母为 0 时完成率应为 null"


def test_settings_get_and_patch(user):
    c, _u = user
    data = c.ok("GET", "/api/v1/me/settings")
    assert data["notify_enabled"] is True, "默认开启站内提醒"

    off = c.ok("PATCH", "/api/v1/me/settings", json={"notify_enabled": False})
    assert off["notify_enabled"] is False
    assert c.ok("GET", "/api/v1/me/settings")["notify_enabled"] is False

    on = c.ok("PATCH", "/api/v1/me/settings", json={"notify_enabled": True})
    assert on["notify_enabled"] is True

    # 空 patch 不报错、不改值
    same = c.ok("PATCH", "/api/v1/me/settings", json={})
    assert same["notify_enabled"] is True


# ---------------------------------------------------------------- 改密 / 改邮箱
def test_change_password_flow(user):
    c, u = user
    c.err(
        "PATCH",
        "/api/v1/me/password",
        code=1106,
        json={"current_password": "Wrong123!", "new_password": "NewPass1!", "new_password_confirm": "NewPass1!"},
    )
    c.err(
        "PATCH",
        "/api/v1/me/password",
        code=1001,
        json={"current_password": u["password"], "new_password": "NewPass1!", "new_password_confirm": "Other1!"},
    )
    c.err(
        "PATCH",
        "/api/v1/me/password",
        code=1001,
        json={"current_password": u["password"], "new_password": "123", "new_password_confirm": "123"},
    )

    c.err(
        "PATCH",
        "/api/v1/me/password",
        code=1107,
        json={"current_password": u["password"], "new_password": u["password"], "new_password_confirm": u["password"]},
    )

    data = c.ok(
        "PATCH",
        "/api/v1/me/password",
        json={"current_password": u["password"], "new_password": "NewPass1!", "new_password_confirm": "NewPass1!"},
    )
    assert data["reissued"] is True
    # 当前设备已重签 Cookie，仍可访问
    c.ok("GET", "/api/v1/me")
    # 新密码可登录，旧密码不行
    fresh = Client()
    fresh.ok("POST", "/api/v1/auth/login", json={"username": u["username"], "password": "NewPass1!"})
    fresh.err("POST", "/api/v1/auth/login", code=1101, json={"username": u["username"], "password": u["password"]})


def test_old_session_invalidated_after_password_change(user):
    c, u = user
    other_device = Client()
    other_device.cookies.update(c.cookies)  # 模拟另一台设备持有旧 token
    c.ok(
        "PATCH",
        "/api/v1/me/password",
        json={"current_password": u["password"], "new_password": "NewPass1!", "new_password_confirm": "NewPass1!"},
    )
    other_device.err("GET", "/api/v1/me", code=1105, http=401)


def test_change_email(user):
    c, u = user
    c.err(
        "PATCH",
        "/api/v1/me/email",
        code=1106,
        json={"current_password": "Wrong123!", "email": f"{unique('n')}@mail.com"},
    )
    new_email = f"{unique('new')}@mail.com"
    data = c.ok("PATCH", "/api/v1/me/email", json={"current_password": u["password"], "email": new_email})
    assert data["email"] == new_email
    assert c.ok("GET", "/api/v1/me")["user"]["email"] == new_email
    # 改成同一个邮箱视为成功
    again = c.ok("PATCH", "/api/v1/me/email", json={"current_password": u["password"], "email": new_email})
    assert again["email"] == new_email


def test_change_email_taken(client: Client, user):
    c, u = user
    _c2, u2 = new_user()  # 独立 client，避免复用后身份被替换
    # 接口文档：改邮箱撞号返回 1103（1107 是「新密码与原密码相同」）
    c.err(
        "PATCH",
        "/api/v1/me/email",
        code=1103,
        json={"current_password": u["password"], "email": u2["email"]},
    )