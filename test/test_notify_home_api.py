"""API-21~27、API-28~33：提醒 / 日历 / 发现 / 首页 / AI / 健康检查 / 内部接口。"""

from __future__ import annotations

from conftest import INTERNAL_HEADERS, Client, insert_notification, new_user, unique


# ---------------------------------------------------------------- 提醒
def test_notifications_empty(user):
    c, _u = user
    data = c.ok("GET", "/api/v1/notifications")
    assert data["items"] == [] and data["total"] == 0
    assert data["counts"]["unread"] == 0
    assert c.ok("GET", "/api/v1/notifications/unread-count") == {"unread": 0, "display": "0"}


def test_notifications_list_and_read(user, seeded):
    c, u = user
    n1 = insert_notification(u["id"], seeded[0], 5)
    n2 = insert_notification(u["id"], seeded[1], 8)

    data = c.ok("GET", "/api/v1/notifications")
    assert data["total"] == 2
    item = data["items"][0]
    assert set(item) >= {"id", "type", "anime_id", "anime_title", "episode_no", "is_read", "created_at"}
    assert item["type"] == "episode_update"
    assert item["anime_title"]

    assert c.ok("GET", "/api/v1/notifications/unread-count")["unread"] == 2

    # 单条已读
    read = c.ok("PATCH", f"/api/v1/notifications/{n1}/read")
    assert read["is_read"] is True and read["read_at"]
    assert c.ok("GET", "/api/v1/notifications/unread-count")["unread"] == 1

    # 未读筛选
    unread_tab = c.ok("GET", "/api/v1/notifications?tab=unread")
    assert unread_tab["total"] == 1 and unread_tab["items"][0]["id"] == n2

    # 全部已读
    allread = c.ok("POST", "/api/v1/notifications/read-all")
    assert allread["updated"] == 1
    assert c.ok("GET", "/api/v1/notifications/unread-count")["unread"] == 0
    assert c.ok("GET", "/api/v1/notifications?tab=unread")["total"] == 0


def test_notification_errors(user, seeded):
    c, _u = user
    c.err("GET", "/api/v1/notifications?tab=bogus", code=1001)
    c.err("PATCH", "/api/v1/notifications/999999/read", code=1002, http=404)


def test_notification_isolation(seeded):
    a, ua = new_user()
    b, _ub = new_user()
    nid = insert_notification(ua["id"], seeded[0], 3)
    b.err("PATCH", f"/api/v1/notifications/{nid}/read", code=1002, http=404)
    assert a.ok("GET", "/api/v1/notifications/unread-count")["unread"] == 1


# ---------------------------------------------------------------- 日历
def test_calendar(user, seeded):
    c, _u = user
    data = c.ok("GET", "/api/v1/calendar")
    assert set(data) == {"week_start", "days", "unscheduled"}
    assert len(data["days"]) == 7
    first = data["days"][0]
    assert set(first) == {"weekday", "label", "date", "items"}
    assert first["weekday"] == 1
    assert data["days"][6]["weekday"] == 7

    c.ok("GET", "/api/v1/calendar?week_start=2026-12-07")
    c.err("GET", "/api/v1/calendar?week_start=2026-13-99", code=1001)


def test_calendar_shows_watching(user, seeded):
    c, _u = user
    c.ok("POST", "/api/v1/tracks", json={"anime_id": seeded[0], "status": "watching", "watched_episodes": 2})
    data = c.ok("GET", "/api/v1/calendar")
    everywhere = [item for day in data["days"] for item in day["items"]] + data["unscheduled"]
    assert everywhere, "在看番应出现在日历（按 broadcast_weekday 归日，缺失则进 unscheduled）"
    card = everywhere[0]
    assert set(card) >= {"id", "anime_id", "anime_title", "cover_url", "current_episodes", "watched_episodes"}
    assert card["anime_title"] == "测试番·当季在播"
    # 示例番 broadcast_weekday=4（周四），应落在周四那一格
    thursday = [d for d in data["days"] if d["weekday"] == 4][0]
    assert any(i["anime_title"] == "测试番·当季在播" for i in thursday["items"])


# ---------------------------------------------------------------- 发现页 / 首页
def test_discover(client: Client, seeded):
    data = client.ok("GET", "/api/v1/discover")
    assert set(data) == {"hot", "new", "recommend", "tags"}
    assert set(data["hot"]) >= {"items", "computed_at", "total_new_tracks"}
    assert isinstance(data["hot"]["items"], list)
    assert set(data["new"]) >= {"items"}
    assert set(data["recommend"]) >= {"enabled"}
    assert data["recommend"]["enabled"] is False, "未登录时猜你喜欢应关闭"
    assert isinstance(data["tags"], list) and data["tags"]
    client.ok("GET", "/api/v1/discover?limit=3")
    client.ok("GET", "/api/v1/discover?limit=999")  # 超上限应被夹紧而不是报错


def test_home_anonymous(client: Client, seeded):
    data = client.ok("GET", "/api/v1/home")
    assert set(data) == {
        "hero",
        "continue_watching",
        "week_updates",
        "season_preview",
        "recommend",
        "data_updated_at",
    }
    assert data["hero"], "有番剧数据时首屏主推不应为空"
    assert set(data["hero"]) >= {"headline", "secondary"}
    assert data["continue_watching"]["mode"] == "login_prompt"
    assert data["week_updates"] is None, "未登录隐藏本周更新"
    assert data["recommend"]["mode"] == "hot"


def test_home_after_tracking(user, seeded):
    c, _u = user
    c.ok("POST", "/api/v1/tracks", json={"anime_id": seeded[0], "status": "watching", "watched_episodes": 2})
    data = c.ok("GET", "/api/v1/home")
    assert data["continue_watching"]["mode"] == "list"
    items = data["continue_watching"]["items"]
    assert items, "已追番应出现在继续追番"
    card = items[0]
    assert set(card) >= {"user_anime_id", "anime_id", "title", "cover", "watched_episodes", "total_episodes", "version"}
    assert card["next_episode"] == 10, "在播番下一集 = 已更新 + 1"


def test_home_continue_includes_wanted(user, seeded):
    """继续追番：在看排前、想看接在后，卡片带 track_status 供前端区分按钮语义。"""
    c, _u = user
    c.ok("POST", "/api/v1/tracks", json={"anime_id": seeded[0], "status": "watching", "watched_episodes": 2})
    c.ok("POST", "/api/v1/tracks", json={"anime_id": seeded[1], "status": "wanted"})
    data = c.ok("GET", "/api/v1/home")
    items = data["continue_watching"]["items"]
    assert [i["track_status"] for i in items][:2] == ["watching", "wanted"], "在看应排在想看之前"
    assert items[0]["anime_id"] == seeded[0]
    assert items[1]["anime_id"] == seeded[1] and items[1]["watched_episodes"] == 0


# ---------------------------------------------------------------- AI（默认关闭）
def test_ai_disabled_all_three(user, seeded):
    c, _u = user
    for path, payload in [
        ("/api/v1/ai/synopsis-summary", {"anime_id": seeded[0]}),
        ("/api/v1/ai/recommend-reason", {"anime_id": seeded[0]}),
        ("/api/v1/ai/search", {"query": "找一部奇幻番"}),
    ]:
        body = c.err("POST", path, code=2100, json=payload)
        assert body["data"] == {"enabled": False}, f"{path} 需带 enabled=false 供前端隐藏入口"


# ---------------------------------------------------------------- 健康检查
def test_health(client: Client):
    data = client.ok("GET", "/api/v1/health")
    assert data["status"] == "ok" and data["db"] == "ok" and data["time"].endswith("Z")
    # 根级别名也注册了
    resp = client.get("/health")
    assert resp.status == 200 and resp.json["code"] == 0


# ---------------------------------------------------------------- 内部接口
def test_internal_requires_token(client: Client):
    client.err("POST", "/api/v1/internal/animes/upsert", code=1100, http=401, json={"anime": {"title": "x"}})
    client.err(
        "POST",
        "/api/v1/internal/sync/run",
        code=1100,
        http=401,
        headers={"X-Internal-Token": "wrong"},
        json={},
    )


def test_internal_upsert_and_sync(client: Client, seeded):
    title = f"内部补录{unique('t')}"
    data = client.ok(
        "POST",
        "/api/v1/internal/animes/upsert",
        headers=INTERNAL_HEADERS,
        json={"anime": {"title": title, "status": "airing", "broadcast_start_date": "2026-10-01", "total_episodes": 12}, "tags": ["悬疑"]},
    )
    assert data["created"] is True and data["id"] > 0

    detail = client.ok("GET", f"/api/v1/animes/{data['id']}")
    assert detail["season"] == "2026Q4"
    assert "悬疑" in detail["tags"]

    client.err(
        "POST",
        "/api/v1/internal/animes/upsert",
        code=1001,
        headers=INTERNAL_HEADERS,
        json={"anime": {"status": "airing"}},
    )

    sync = client.ok("POST", "/api/v1/internal/sync/run", headers=INTERNAL_HEADERS, json={"job_type": "incremental"})
    assert sync["status"] == "success"
    assert sync["job_id"] > 0

    client.err(
        "POST",
        "/api/v1/internal/sync/run",
        code=1001,
        headers=INTERNAL_HEADERS,
        json={"job_type": "bogus"},
    )


# ---------------------------------------------------------------- 通用：404 / 405 / 统一格式
def test_unknown_route_uses_unified_envelope(client: Client):
    resp = client.get("/api/v1/not-a-real-endpoint")
    assert resp.status == 404
    body = resp.json
    assert body is not None and set(body) == {"code", "message", "data"}, f"404 响应不符合统一格式: {body}"
    assert body["code"] != 0


def test_method_not_allowed_uses_unified_envelope(client: Client):
    resp = client.request("DELETE", "/api/v1/health")
    assert resp.status == 405
    body = resp.json
    assert body is not None and set(body) == {"code", "message", "data"}, f"405 响应不符合统一格式: {body}"


def test_cors_preflight(client: Client):
    resp = client.request(
        "OPTIONS",
        "/api/v1/me",
        headers={
            "Origin": "http://localhost:8080",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert resp.status == 200
    assert resp.header("access-control-allow-origin") == "http://localhost:8080"
    assert resp.header("access-control-allow-credentials") == "true"


def test_cors_rejects_unknown_origin(client: Client):
    resp = client.request(
        "OPTIONS",
        "/api/v1/me",
        headers={"Origin": "http://evil.example.com", "Access-Control-Request-Method": "GET"},
    )
    assert resp.header("access-control-allow-origin") is None