"""边界与横切：限流、分页夹紧、排序枚举、零追番首页、请求头、响应头。"""

from __future__ import annotations

from conftest import Client, new_user, unique

from app.core.config import settings


def _client_from_ip(ip: str) -> Client:
    c = Client()
    c.ip = ip
    return c


# ---------------------------------------------------------------- 限流 429 + 1004
def test_register_rate_limit(monkeypatch):
    monkeypatch.setattr(settings, "register_rate_limit", 2)
    c = _client_from_ip("10.99.0.1")
    payload = {
        "username": unique("rl"),
        "password": "Passw0rd!",
        "password_confirm": "Passw0rd!",
        "email": f"{unique('rl')}@mail.com",
    }
    c.ok("POST", "/api/v1/auth/register", json=payload)
    payload2 = dict(payload, username=unique("rl"), email=f"{unique('rl')}@mail.com")
    c.ok("POST", "/api/v1/auth/register", json=payload2)
    third = dict(payload, username=unique("rl"), email=f"{unique('rl')}@mail.com")
    c.err("POST", "/api/v1/auth/register", code=1004, http=429, json=third)


def test_login_rate_limit(monkeypatch):
    monkeypatch.setattr(settings, "login_rate_limit", 2)
    c = _client_from_ip("10.99.0.2")
    for _ in range(2):
        c.err("POST", "/api/v1/auth/login", code=1101, json={"username": "nobody", "password": "Passw0rd!"})
    c.err(
        "POST",
        "/api/v1/auth/login",
        code=1004,
        http=429,
        json={"username": "nobody", "password": "Passw0rd!"},
    )


# ---------------------------------------------------------------- 分页 / 排序 / 筛选
def test_pagination_clamped(client: Client, seeded):
    data = client.ok("GET", "/api/v1/animes?page=0&page_size=999")
    assert data["page"] == 1, "page < 1 应被夹到 1"
    assert data["page_size"] <= 100, "page_size 上限 100"

    empty = client.ok("GET", "/api/v1/animes?page=9999&page_size=20")
    assert empty["items"] == [] and empty["total"] >= 5


def test_anime_sort_options(client: Client, seeded):
    for sort in ("broadcast_desc", "hot", "score"):
        data = client.ok("GET", f"/api/v1/animes?sort={sort}")
        assert data["total"] >= 1, f"sort={sort} 应可用"
    scores = [item["score"] for item in client.ok("GET", "/api/v1/animes?sort=score&page_size=50")["items"]]
    filtered = [s for s in scores if s is not None]
    assert filtered == sorted(filtered, reverse=True), "sort=score 应按评分倒序"


def test_anime_tag_param_and_multi(client: Client, seeded):
    single = client.ok("GET", "/api/v1/animes?tag=奇幻")
    assert single["total"] >= 1
    multi = client.ok("GET", "/api/v1/animes?type=奇幻,冒险")
    assert multi["total"] >= 1
    for item in multi["items"]:
        assert "奇幻" in item["tags"] or "冒险" in item["tags"]


# ---------------------------------------------------------------- 首页零追番
def test_home_logged_in_zero_tracks(user, seeded):
    c, _u = user
    data = c.ok("GET", "/api/v1/home")
    assert data["continue_watching"]["mode"] == "empty", "已登录零追番应为 empty（AC-SYS-01-19）"
    assert "items" not in data["continue_watching"] or not data["continue_watching"]["items"]
    assert data["week_updates"] is None


# ---------------------------------------------------------------- 中间件 / 响应头
def test_request_id_header(client: Client):
    resp = client.get("/api/v1/health")
    assert resp.header("x-request-id"), "每个响应都应带 x-request-id 便于排查"
    assert resp.header("content-type", ).startswith("application/json")


def test_health_is_fast(client: Client):
    import time

    start = time.perf_counter()
    client.get("/api/v1/health")
    assert (time.perf_counter() - start) < 1.0, "健康检查必须快速返回（前端 boot 依赖）"


def test_error_body_shape_stable(client: Client):
    """所有错误分支都必须是 {code,message,data} 三字段。"""
    samples = [
        client.get("/api/v1/me"),  # 401
        client.get("/api/v1/animes/999999"),  # 404 业务
        client.get("/api/v1/nope"),  # 404 路由
        client.request("DELETE", "/api/v1/health"),  # 405
    ]
    for resp in samples:
        body = resp.json
        assert set(body) == {"code", "message", "data"}, f"HTTP {resp.status} -> {body}"
        assert isinstance(body["message"], str) and body["message"]


# ---------------------------------------------------------------- 未登录也能读的接口
def test_public_endpoints_accessible(client: Client, seeded):
    for path in (
        "/api/v1/health",
        "/api/v1/animes",
        "/api/v1/animes/seasons",
        "/api/v1/animes/season",
        "/api/v1/animes/filters",
        f"/api/v1/animes/{seeded[0]}",
        "/api/v1/discover",
        "/api/v1/home",
    ):
        resp = client.get(path)
        assert resp.status == 200 and resp.json["code"] == 0, f"{path} 应允许未登录访问"


# ---------------------------------------------------------------- 删除追番清除该番的未读提醒
def test_delete_track_only_removes_unread_notifications_for_that_anime(user, seeded):
    from conftest import insert_notification

    c, u = user
    t = c.ok("POST", "/api/v1/tracks", json={"anime_id": seeded[0], "status": "watching", "watched_episodes": 2})
    unread_id = insert_notification(u["id"], seeded[0], 9)
    read_id = insert_notification(u["id"], seeded[0], 8)
    other_id = insert_notification(u["id"], seeded[1], 12)
    c.ok("PATCH", f"/api/v1/notifications/{read_id}/read")

    c.ok("DELETE", f"/api/v1/tracks/{t['id']}?version={t['version']}")
    remaining = c.ok("GET", "/api/v1/notifications")["items"]
    assert {item["id"] for item in remaining} == {read_id, other_id}
    c.err("PATCH", f"/api/v1/notifications/{unread_id}/read", code=1002, http=404)


# ---------------------------------------------------------------- 本周更新（依赖集数推进）
def test_home_week_updates_when_episode_changed(user, seeded):
    """week_updates 依赖 animes.last_episode_change_at；第三方集数推进未接入，
    这里直接改库构造前置数据，验证聚合逻辑本身是否达标。"""
    import sqlite3
    from datetime import datetime, timezone

    import conftest

    c, _u = user
    c.ok("POST", "/api/v1/tracks", json={"anime_id": seeded[0], "status": "watching", "watched_episodes": 2})

    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    conn = sqlite3.connect(str(conftest.TEST_DB))
    try:
        conn.execute(
            "UPDATE animes SET last_episode_change_at = ?, current_episodes = 9 WHERE id = ?",
            (ts, seeded[0]),
        )
        conn.commit()
    finally:
        conn.close()

    data = c.ok("GET", "/api/v1/home")
    block = data["week_updates"]
    assert block is not None, "近 7 天有更新且未看到最新，week_updates 不应为 null"
    assert block["items"], block
    assert any(item.get("anime_id") == seeded[0] for item in block["items"])
