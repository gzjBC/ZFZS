"""同步链路贯通性：抓取 → 集数推进 → 提醒生成 → 首页/详情可见。

这里 monkeypatch 掉抓取函数直接送一批数据进来（不依赖真实网络），验证
「数据源接上之后整条链路能不能自动跑通」——这正是原实现断掉的地方：
``run_sync`` 只 upsert 不推进集数，``apply_episode_update`` 无人调用，提醒永远为空。

真实适配器的解析与错误映射见 ``test_bangumi_provider_api.py``。
"""

from __future__ import annotations

from conftest import Client, _upsert_with_tags, new_user, unique

from app.services import maintenance
from app.services import sync as sync_service


def _make_airing(external_id: str, *, current: int = 9, total: int = 12) -> int:
    return _upsert_with_tags(
        {
            "title": f"同步番·{external_id}",
            "status": "airing",
            "type": "tv",
            "broadcast_start_date": "2026-10-08",
            "total_episodes": total,
            "current_episodes": current,
            "score": 8.2,
        },
        ["奇幻"],
        external_id,
    )


def _run_sync() -> dict:
    """内部接口只用令牌，不能复用登录用户的 Client（会污染/清空 Cookie）。"""
    internal = Client()
    resp = internal.request(
        "POST",
        "/api/v1/internal/sync/run",
        headers={"X-Internal-Token": "test-internal-token"},
        json={"job_type": "incremental"},
    )
    return resp.json["data"]


def _db_episode_state(anime_id: int) -> tuple[int, str | None]:
    import sqlite3

    import conftest

    conn = sqlite3.connect(str(conftest.TEST_DB))
    try:
        row = conn.execute(
            "SELECT current_episodes, last_episode_change_at FROM animes WHERE id = ?", (anime_id,)
        ).fetchone()
    finally:
        conn.close()
    return int(row[0]), row[1]


def test_sync_advances_episodes_and_creates_notification(user, monkeypatch):
    c, _u = user
    aid = _make_airing("ext-901", current=9)
    track = c.ok("POST", "/api/v1/tracks", json={"anime_id": aid, "status": "watching", "watched_episodes": 2})

    monkeypatch.setattr(
        sync_service,
        "_fetch_from_provider",
        lambda db, provider, job_type: [{"external_ids": {"bangumi": "ext-901"}, "current_episodes": 11}],
    )
    data = _run_sync()
    assert data["status"] == "success", data

    eps, changed_at = _db_episode_state(aid)
    assert eps == 11, "集数必须被推进"
    assert changed_at, "必须写 last_episode_change_at（首页本周更新依赖它）"

    notes = c.ok("GET", "/api/v1/notifications")
    assert notes["total"] == 1, notes
    assert notes["items"][0]["episode_no"] == 11, "跨多集合并为一条，取最新集"
    assert notes["items"][0]["anime_id"] == aid

    # 追番进度不被同步改动
    again = c.ok("GET", f"/api/v1/tracks/{track['id']}")
    assert again["watched_episodes"] == 2


def test_daily_maintenance_keeps_unread_and_recent_read_and_runs_sync(user, seeded, monkeypatch):
    import sqlite3
    from datetime import timedelta

    from conftest import TEST_DB, insert_notification

    from app.core.timeutil import to_iso, utc_now

    c, u = user
    old_read = insert_notification(u["id"], seeded[0], 1)
    old_unread = insert_notification(u["id"], seeded[0], 2)
    recent_read = insert_notification(u["id"], seeded[0], 3)
    c.ok("PATCH", f"/api/v1/notifications/{recent_read}/read")
    cutoff = to_iso(utc_now() - timedelta(days=100))
    with sqlite3.connect(TEST_DB) as conn:
        conn.execute("UPDATE notifications SET is_read=1, read_at=? WHERE id=?", (cutoff, old_read))
        conn.execute("UPDATE notifications SET created_at=? WHERE id=?", (cutoff, old_unread))

    aid = _make_airing("maint-episode", current=3)
    c.ok("POST", "/api/v1/tracks", json={"anime_id": aid, "status": "watching", "watched_episodes": 1})
    calls = []

    def fetch(_db, _provider, job_type, *, statuses):
        calls.append((job_type, statuses))
        return [{"external_ids": {"bangumi": "maint-episode"}, "current_episodes": 4}] if statuses == ("airing",) else []

    monkeypatch.setattr(maintenance, "is_available", lambda: True)
    monkeypatch.setattr("db.daily_update.run_daily_update", lambda **_: {})
    monkeypatch.setattr(sync_service, "_fetch_from_provider", fetch)
    maintenance.run_maintenance(daily=True, airing=True)
    maintenance.run_maintenance(daily=True, airing=True)
    assert calls == [("incremental", ("airing",)), ("full", ("upcoming", "stalled", "completed"))] * 2
    items = c.ok("GET", "/api/v1/notifications")["items"]
    assert {n["id"] for n in items if n["anime_id"] == seeded[0]} == {old_unread, recent_read}
    assert [n["episode_no"] for n in items if n["anime_id"] == aid] == [4]


def test_sync_does_not_duplicate_anime(user, monkeypatch):
    c, _u = user
    _make_airing("ext-902", current=5)
    before = c.ok("GET", "/api/v1/animes?page_size=100")["total"]

    monkeypatch.setattr(
        sync_service,
        "_fetch_from_provider",
        lambda db, provider, job_type: [
            {"external_ids": {"bangumi": "ext-902"}, "current_episodes": 6, "title": "改了名的同步番"}
        ],
    )
    data = _run_sync()
    assert data["status"] == "success"

    after = c.ok("GET", "/api/v1/animes?page_size=100")["total"]
    assert after == before, "靠 external_ids 命中已有番剧，不能重复入库"


def test_sync_is_idempotent_for_same_episode(user, monkeypatch):
    c, _u = user
    aid = _make_airing("ext-903", current=3)
    c.ok("POST", "/api/v1/tracks", json={"anime_id": aid, "status": "watching", "watched_episodes": 1})

    payload = {"external_ids": {"bangumi": "ext-903"}, "current_episodes": 4}
    monkeypatch.setattr(sync_service, "_fetch_from_provider", lambda db, provider, job_type: [payload])
    _run_sync()
    _run_sync()

    notes = c.ok("GET", "/api/v1/notifications")
    assert notes["total"] == 1, f"同一集重复同步不应重复提醒：{notes}"


def test_sync_creates_new_anime(user, monkeypatch):
    c, _u = user
    monkeypatch.setattr(
        sync_service,
        "_fetch_from_provider",
        lambda db, provider, job_type: [
            {
                "external_ids": {"bangumi": "ext-904"},
                "title": "同步番·全新上架",
                "status": "airing",
                "type": "tv",
                "broadcast_start_date": "2026-10-09",
                "total_episodes": 12,
                "current_episodes": 1,
            }
        ],
    )
    data = _run_sync()
    assert data["status"] == "success"
    assert data["updated"] >= 1, "新建番剧应计入 updated"

    found = c.ok("GET", "/api/v1/animes?q=同步番·全新上架")
    assert found["total"] == 1, found
    item = found["items"][0]
    assert item["current_episodes"] == 1
    assert item["status"] == "airing"


def test_sync_respects_notify_switch(user, monkeypatch):
    c, _u = user
    aid = _make_airing("ext-905", current=2)
    c.ok("POST", "/api/v1/tracks", json={"anime_id": aid, "status": "watching", "watched_episodes": 0})
    c.ok("PATCH", "/api/v1/me/settings", json={"notify_enabled": False})

    monkeypatch.setattr(
        sync_service,
        "_fetch_from_provider",
        lambda db, provider, job_type: [{"external_ids": {"bangumi": "ext-905"}, "current_episodes": 3}],
    )
    _run_sync()

    notes = c.ok("GET", "/api/v1/notifications")
    assert notes["total"] == 0, "关闭提醒的用户不应收到提醒"


def test_sync_failure_is_recorded(user, monkeypatch):
    monkeypatch.setattr(sync_service, "_fetch_from_provider", _boom)
    internal = Client()
    resp = internal.request(
        "POST",
        "/api/v1/internal/sync/run",
        headers={"X-Internal-Token": "test-internal-token"},
        json={"job_type": "full"},
    )
    assert resp.json["code"] == 0, "任务失败不应把 5xx 抛给调用方"
    assert resp.json["data"]["status"] == "failed"


def _boom(db, provider, job_type):
    raise RuntimeError("upstream 502")


def _db_cover(anime_id: int) -> str | None:
    import sqlite3

    import conftest

    conn = sqlite3.connect(str(conftest.TEST_DB))
    try:
        return conn.execute("SELECT cover_url FROM animes WHERE id = ?", (anime_id,)).fetchone()[0]
    finally:
        conn.close()


def _set_db_cover(anime_id: int, value: str) -> None:
    import sqlite3

    import conftest

    conn = sqlite3.connect(str(conftest.TEST_DB))
    try:
        conn.execute("UPDATE animes SET cover_url = ? WHERE id = ?", (value, anime_id))
        conn.commit()
    finally:
        conn.close()


def _make_third_party(anime_id: int) -> None:
    """把补录出来的记录改成 third_party。

    ``_upsert_with_tags`` 走内部补录接口（source=manual），而第三方同步按规则
    不覆盖 manual 记录——不改成 third_party 的话，这两个用例根本走不到
    「同步是否覆盖封面」的分支，断言会假通过。
    """
    import sqlite3

    import conftest

    conn = sqlite3.connect(str(conftest.TEST_DB))
    try:
        conn.execute("UPDATE animes SET source = 'third_party' WHERE id = ?", (anime_id,))
        conn.commit()
    finally:
        conn.close()


def test_sync_keeps_local_cover_when_file_exists(user, monkeypatch, tmp_path):
    """上游每次都返回 lain.bgm.tv 的外网地址；本地已有缓存图时必须保留 /static 路径。

    否则每轮同步都会把封面打回外网，前端（国内直连图床超时）又变回一片黑卡片。
    """
    aid = _make_airing("ext-915", current=2)
    _make_third_party(aid)
    _set_db_cover(aid, f"/static/covers/{aid}.jpg")

    monkeypatch.setattr(sync_service, "_COVER_DIR", tmp_path)
    (tmp_path / f"{aid}.jpg").write_bytes(b"\xff\xd8" + b"0" * 64)

    monkeypatch.setattr(
        sync_service,
        "_fetch_from_provider",
        lambda db, provider, job_type: [
            {
                "external_ids": {"bangumi": "ext-915"},
                "current_episodes": 3,
                "cover_url": "https://lain.bgm.tv/pic/cover/l/aa/bb/123.jpg",
            }
        ],
    )
    _run_sync()

    assert _db_cover(aid) == f"/static/covers/{aid}.jpg", "本地有封面时不能被外网地址覆盖"


def test_sync_accepts_remote_cover_when_no_local_file(user, monkeypatch, tmp_path):
    """本地没图时仍要接受上游地址（新番才有图可下），修完不能把这条正常路径堵死。"""
    aid = _make_airing("ext-916", current=2)
    _make_third_party(aid)
    monkeypatch.setattr(sync_service, "_COVER_DIR", tmp_path)  # 空目录，模拟没缓存

    monkeypatch.setattr(
        sync_service,
        "_fetch_from_provider",
        lambda db, provider, job_type: [
            {
                "external_ids": {"bangumi": "ext-916"},
                "cover_url": "https://lain.bgm.tv/pic/cover/l/aa/bb/456.jpg",
            }
        ],
    )
    _run_sync()

    assert _db_cover(aid) == "https://lain.bgm.tv/pic/cover/l/aa/bb/456.jpg"
