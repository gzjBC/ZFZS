"""Bangumi 适配器：解析、已播集数计算、错误映射、端到端同步。

全部离线（httpx.MockTransport），不需要真实网络——本机 Winsock 也发不出去。
样本字段依据 Bangumi API v0 文档构造，属于接口契约夹具，不是业务数据。
"""

from __future__ import annotations

import sqlite3
from datetime import date

import httpx
import pytest

import conftest
from conftest import Client, _upsert_with_tags, new_user

from app.core.config import settings
from app.providers import bangumi
from app.providers.base import ProviderError, ProviderUnavailable

SUBJECT_SAMPLE = {
    "id": 400602,
    "type": 2,
    "name": "Sousou no Frieren",
    "name_cn": "葬送的芙莉莲",
    "summary": "魔王讨伐之后，精灵魔法使的旅程。",
    "date": "2023-09-29",
    "platform": "TV",
    "images": {"large": "https://lain.bgm.tv/pic/cover/l/xx.jpg", "common": "https://c.jpg"},
    "eps": 28,
    "total_episodes": 28,
    "rating": {"score": 8.9, "rank": 30},
    "tags": [{"name": "奇幻", "count": 900}, {"name": "冒险", "count": 700}],
}

EPISODES_SAMPLE = {
    "data": [
        {"id": 1, "ep": 1, "airdate": "2023-09-29"},
        {"id": 2, "ep": 2, "airdate": "2023-10-06"},
        {"id": 3, "ep": 3, "airdate": "2099-01-01"},  # 未来 → 不算已播
        {"id": 4, "ep": 4, "airdate": ""},  # 未定档 → 不算
        {"id": 5, "ep": 5},  # 没有日期字段
    ],
    "total": 28,
}


@pytest.fixture()
def bangumi_on(monkeypatch):
    monkeypatch.setattr(settings, "bangumi_enabled", True)
    monkeypatch.setattr(settings, "bangumi_token", "bgm-test-token")
    yield


def _transport(
    subject=SUBJECT_SAMPLE,
    episodes=EPISODES_SAMPLE,
    status=200,
    raise_exc=None,
    search_items: list[dict] | None = None,
    search_status: int = 200,
):
    """默认按路径里的 subject id 回显，避免多部番剧抢同一个 external_id（唯一约束冲突）。

    非数字 id（如测试夹具里的 ``ext-1``）返回空对象，适配器会跳过——正好覆盖「解析失败不炸」。
    """

    def handler(request: httpx.Request) -> httpx.Response:
        if raise_exc is not None:
            raise raise_exc
        if request.method == "POST" and request.url.path.endswith("/search/subjects"):
            if search_status != 200:
                return httpx.Response(search_status, json={"message": "search error"})
            items = search_items or []
            return httpx.Response(200, json={"data": items, "total": len(items)})
        if status != 200:
            return httpx.Response(status, json={"message": "error"})

        path_parts = [p for p in request.url.path.split("/") if p]
        # 真实端点是 /v0/episodes?subject_id=...（不是 /v0/subjects/{id}/episodes）
        if path_parts[:2] == ["v0", "episodes"]:
            sid = request.url.params.get("subject_id", "")
            if not sid.isdigit():
                return httpx.Response(200, json={"data": [], "total": 0})
            return httpx.Response(200, json=episodes)
        sid = path_parts[2] if len(path_parts) >= 3 and path_parts[0] == "v0" else ""
        if not sid.isdigit():
            return httpx.Response(200, json={})
        payload = dict(subject)
        payload["id"] = int(sid)
        return httpx.Response(200, json=payload)

    return httpx.MockTransport(handler)


def _patch_client(monkeypatch, transport) -> None:
    """让适配器内部 `_client(...)` 一律返回挂着 mock transport 的客户端。"""
    real_client = bangumi._client
    monkeypatch.setattr(bangumi, "_client", lambda _t=None: real_client(transport))


def _run_internal_sync(job_type: str = "incremental") -> dict:
    internal = Client()
    resp = internal.request(
        "POST",
        "/api/v1/internal/sync/run",
        headers={"X-Internal-Token": "test-internal-token"},
        json={"job_type": job_type},
    )
    assert resp.json["code"] == 0, resp.json
    return resp.json["data"]


# ------------------------------------------------------------------ 纯函数
def test_aired_count_ignores_future_and_unknown():
    assert bangumi.aired_count(EPISODES_SAMPLE, today=date(2026, 12, 10)) == 2


def test_parse_subject_maps_fields():
    row = bangumi.parse_subject(SUBJECT_SAMPLE, aired=2, today=date(2026, 12, 10))
    assert row["external_ids"] == {"bangumi": "400602"}
    assert row["title"] == "葬送的芙莉莲", "name_cn 优先"
    assert row["title_orig"] == "Sousou no Frieren"
    assert row["type"] == "tv"
    assert row["score"] == 8.9
    assert row["total_episodes"] == 28
    assert row["current_episodes"] == 2
    assert row["broadcast_start_date"] == "2023-09-29"
    assert row["tags"] == ["奇幻", "冒险"]


def test_fetch_episodes_uses_v0_episodes_endpoint():
    """回归：真实端点是 /v0/episodes?subject_id=...。

    写成 /v0/subjects/{id}/episodes 上游会 404（真实联调踩到过），离线 Mock 按路径造假测不出来。
    """
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, json={"data": [{"ep": 1, "airdate": "2023-09-29"}], "total": 1})

    with bangumi._client(httpx.MockTransport(handler)) as client:
        payload = bangumi.fetch_episodes(client, "400602")

    assert seen, "应该发出请求"
    assert seen[0].startswith("https://api.bgm.tv/v0/episodes")
    assert "subject_id=400602" in seen[0]
    assert "type=0" in seen[0], "只取本篇，排除 SP / OP / ED"
    assert len(payload["data"]) == 1


def test_fetch_episodes_paginates_until_total():
    """分页：total 大于一页时继续翻，直到取满。"""
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        offset = int(request.url.params.get("offset", "0"))
        calls.append(offset)
        if offset == 0:
            return httpx.Response(
                200, json={"data": [{"ep": i, "airdate": "2023-09-29"} for i in range(100)], "total": 103}
            )
        return httpx.Response(200, json={"data": [{"ep": i, "airdate": ""} for i in range(103, 106)], "total": 103})

    with bangumi._client(httpx.MockTransport(handler)) as client:
        payload = bangumi.fetch_episodes(client, "1")

    assert calls == [0, 100], f"应按 100 条一页翻，实际 {calls}"
    assert len(payload["data"]) == 103


def test_parse_subject_prefers_eps_over_total_episodes():
    """真实联调：400602 的 total_episodes=36（把 SP 算进去了），本篇 eps=28。

    分母必须用 eps，否则分母比 aired_count（只数本篇）大，状态永远判不成 completed。
    """
    row = bangumi.parse_subject({"id": 400602, "name": "Frieren", "eps": 28, "total_episodes": 36})
    assert row["total_episodes"] == 28


def test_parse_subject_falls_back_when_eps_is_zero():
    row = bangumi.parse_subject({"id": 1, "name": "X", "eps": 0, "total_episodes": 12})
    assert row["total_episodes"] == 12, "eps=0 表示集数未定，不能当分母，应回退 total_episodes"


def test_parse_subject_drops_none_fields():
    row = bangumi.parse_subject({"id": 1, "name": "Only Name"}, aired=None)
    assert row["title"] == "Only Name"
    assert "score" not in row, "空值不能写进去，否则会覆盖库里的已有值"
    assert "current_episodes" not in row


def test_parse_subject_requires_id_and_title():
    assert bangumi.parse_subject({"name": "无 ID"}) is None
    assert bangumi.parse_subject({"id": 9}) is None


def test_parse_subject_infers_status():
    today = date(2026, 12, 10)
    upcoming = bangumi.parse_subject({"id": 2, "name": "X", "date": "2027-01-09"}, aired=0, today=today)
    assert upcoming["status"] == "upcoming"
    done = bangumi.parse_subject(
        {"id": 3, "name": "Y", "date": "2020-01-01", "total_episodes": 12}, aired=12, today=today
    )
    assert done["status"] == "completed"


# ------------------------------------------------------------------ 抓取与错误
def test_fetch_unavailable_without_token(monkeypatch):
    monkeypatch.setattr(settings, "bangumi_enabled", False)
    with pytest.raises(ProviderUnavailable):
        bangumi.fetch_updates(None)


def test_fetch_updates_parses_targets(user, bangumi_on):
    c, _u = user
    _upsert_with_tags(
        {"title": "芙莉莲", "status": "airing", "type": "tv", "total_episodes": 28, "current_episodes": 0},
        ["奇幻"],
        "400602",
    )
    rows = bangumi.fetch_updates(_db(), transport=_transport(), today=date(2026, 12, 10))
    hit = [r for r in rows if r["external_ids"]["bangumi"] == "400602"]
    assert hit, f"应拉回 400602，实际 {[r['external_ids'] for r in rows]}"
    assert hit[0]["current_episodes"] == 2
    assert hit[0]["title"] == "葬送的芙莉莲"


def test_fetch_auth_error_maps_to_provider_error(user, bangumi_on):
    _upsert_with_tags(
        {"title": "鉴权失败番", "status": "airing", "type": "tv", "total_episodes": 12}, ["奇幻"], "400700"
    )
    with pytest.raises(ProviderError) as exc:
        bangumi.fetch_updates(_db(), transport=_transport(status=401))
    assert "鉴权" in str(exc.value)


def test_fetch_timeout_maps_to_provider_error(user, bangumi_on):
    _upsert_with_tags(
        {"title": "超时番", "status": "airing", "type": "tv", "total_episodes": 12}, ["奇幻"], "400701"
    )
    with pytest.raises(ProviderError):
        bangumi.fetch_updates(_db(), transport=_transport(raise_exc=httpx.ReadTimeout("timeout")))


# ------------------------------------------------------------------ 端到端：接口 → provider → 集数 → 提醒
def test_sync_end_to_end_through_provider(user, bangumi_on, monkeypatch):
    c, _u = user
    aid = _upsert_with_tags(
        {"title": "芙莉莲", "status": "airing", "type": "tv", "total_episodes": 28, "current_episodes": 0},
        ["奇幻"],
        "400602",
    )
    c.ok("POST", "/api/v1/tracks", json={"anime_id": aid, "status": "watching", "watched_episodes": 0})

    transport = _transport(
        episodes={
            "data": [
                {"ep": 1, "airdate": "2023-09-29"},
                {"ep": 2, "airdate": "2023-10-06"},
                {"ep": 3, "airdate": "2023-10-13"},
            ],
            "total": 28,
        }
    )
    _patch_client(monkeypatch, transport)

    internal = Client()
    resp = internal.request(
        "POST",
        "/api/v1/internal/sync/run",
        headers={"X-Internal-Token": "test-internal-token"},
        json={"job_type": "incremental"},
    )
    assert resp.json["data"]["status"] == "success", resp.json

    eps, changed_at = _db_state(aid)
    assert eps == 3, "集数应由 episodes 的已播条数推进"
    assert changed_at

    notes = c.ok("GET", "/api/v1/notifications")
    assert notes["total"] == 1 and notes["items"][0]["episode_no"] == 3


def test_sync_does_not_override_manual_title(user, bangumi_on, monkeypatch):
    """人工补录的记录（source=manual）不能被第三方同步改标题。"""
    c, _u = user
    aid = _upsert_with_tags(
        {"title": "人工改过的名字", "status": "airing", "type": "tv", "total_episodes": 28, "current_episodes": 0},
        ["奇幻"],
        "400602",
    )
    _patch_client(monkeypatch, _transport())

    internal = Client()
    assert internal.request(
        "POST", "/api/v1/internal/sync/run",
        headers={"X-Internal-Token": "test-internal-token"}, json={},
    ).json["data"]["status"] == "success"

    detail = c.ok("GET", f"/api/v1/animes/{aid}")
    assert detail["title"] == "人工改过的名字", "同步不得覆盖人工录入的标题"
    assert detail["current_episodes"] == 2, "但集数仍应推进"


def test_sync_updates_third_party_record(user, bangumi_on, monkeypatch):
    """source=third_party 的记录应该被同步更新（原来这条规则反了，同步什么都写不进去）。"""
    c, _u = user
    aid = _upsert_with_tags(
        {"title": "旧标题", "status": "airing", "type": "tv", "total_episodes": 28, "current_episodes": 0},
        ["奇幻"],
        "400602",
    )
    _set_source(aid, "third_party")

    _patch_client(monkeypatch, _transport())

    internal = Client()
    assert internal.request(
        "POST", "/api/v1/internal/sync/run",
        headers={"X-Internal-Token": "test-internal-token"}, json={},
    ).json["data"]["status"] == "success"

    detail = c.ok("GET", f"/api/v1/animes/{aid}")
    assert detail["title"] == "葬送的芙莉莲", "第三方记录应被上游数据更新"
    assert detail["score"] == 8.9


# ------------------------------------------------------------------ full 模式：按关键词补搜新番
SEARCH_ITEMS = [
    {
        "id": 900001,
        "name": "New A",
        "name_cn": "补搜番A",
        "date": "2026-10-01",
        "platform": "TV",
        "eps": 12,
        "rating": {"score": 7.4},
    },
    {
        "id": 900002,
        "name": "New B",
        "name_cn": "补搜番B",
        "date": "2026-10-02",
        "platform": "TV",
        "eps": 12,
    },
]


def test_full_mode_requires_keywords_config(user, bangumi_on, monkeypatch):
    """没配关键词时 full 等同 incremental：只更新已有番剧，不去搜。"""
    c, _u = user
    monkeypatch.setattr(settings, "bangumi_full_keywords", "")
    _patch_client(monkeypatch, _transport(search_items=SEARCH_ITEMS))

    data = _run_internal_sync("full")
    assert data["status"] == "success"
    assert c.ok("GET", "/api/v1/animes?q=补搜番")["total"] == 0, "未配关键词时不应补搜入库"


def test_full_mode_searches_and_dedupes(user, bangumi_on, monkeypatch):
    """两个关键词返回同一批番 → 按 external_ids 去重，不能重复入库。"""
    c, _u = user
    monkeypatch.setattr(settings, "bangumi_full_keywords", "芙莉莲, 无职转生")
    _patch_client(monkeypatch, _transport(search_items=SEARCH_ITEMS))

    data = _run_internal_sync("full")
    assert data["status"] == "success", data
    assert data["updated"] >= 2, "补搜到的新番应新建入库"

    for title in ("补搜番A", "补搜番B"):
        found = c.ok("GET", f"/api/v1/animes?q={title}")
        assert found["total"] == 1, f"{title} 应恰好 1 条（两个关键词返回同一批，已去重）：{found}"

    item = c.ok("GET", "/api/v1/animes?q=补搜番A")["items"][0]
    assert item["status"] == "airing"
    assert item["total_episodes"] == 12
    assert item["score"] == 7.4
    assert _get_source(item["id"]) == "third_party", "同步新建的记录必须打 third_party，否则后续同步改不动它"


def test_full_mode_search_failure_does_not_fail_job(user, bangumi_on, monkeypatch):
    """搜索接口 500 只跳过补搜，不能让整轮同步失败（否则限流时任务永远红）。"""
    c, _u = user
    monkeypatch.setattr(settings, "bangumi_full_keywords", "随便一个词")
    _patch_client(monkeypatch, _transport(search_status=500, search_items=SEARCH_ITEMS))

    data = _run_internal_sync("full")
    assert data["status"] == "success", data
    assert c.ok("GET", "/api/v1/animes?q=补搜番")["total"] == 0, "搜索失败时不应有补搜数据落库"


def test_full_mode_keywords_parsing(monkeypatch):
    monkeypatch.setattr(settings, "bangumi_full_keywords", " 甲 ,乙，甲, ,丙 ")
    from app.services.sync import _full_keywords

    assert _full_keywords() == ["甲", "乙", "丙"], "中文逗号、空格与重复项都要清理"


# ------------------------------------------------------------------ 工具
def _db():
    from app.core.db import SessionLocal

    return SessionLocal()


def test_targets_skips_placeholder_external_ids(user, bangumi_on):
    """种子库里的 demo-* 占位符必须提前剔除。

    真机踩过：库里剩一条 demo-0026，上游对它返回 400，整轮同步直接失败。
    """
    _upsert_with_tags(
        {"title": "占位番", "status": "airing", "type": "tv", "total_episodes": 12}, ["奇幻"], "demo-0099"
    )
    _upsert_with_tags(
        {"title": "真实番", "status": "airing", "type": "tv", "total_episodes": 12}, ["奇幻"], "400602"
    )

    targets = bangumi._targets(_db(), 30)
    exts = [ext for _aid, ext in targets]
    assert "400602" in exts
    assert all(ext.isdigit() for ext in exts), f"占位符应被过滤掉：{exts}"


def test_fetch_updates_partial_failure_does_not_abort(user, bangumi_on):
    """单部 404 只跳过它，其他番剧的更新要照常返回。"""
    _upsert_with_tags(
        {"title": "坏 id 番", "status": "airing", "type": "tv", "total_episodes": 12}, ["奇幻"], "400700"
    )
    _upsert_with_tags(
        {"title": "芙莉莲", "status": "airing", "type": "tv", "total_episodes": 28, "current_episodes": 0},
        ["奇幻"],
        "400602",
    )

    inner = _transport()

    def handler(request: httpx.Request) -> httpx.Response:
        if "/v0/subjects/400700" in str(request.url):
            return httpx.Response(404, json={"message": "not found"})
        return inner.handle_request(request)

    rows = bangumi.fetch_updates(_db(), transport=httpx.MockTransport(handler))
    exts = [r["external_ids"]["bangumi"] for r in rows]
    assert "400602" in exts, f"好的番剧不该被坏 id 连累：{exts}"
    assert "400700" not in exts


def _db_state(anime_id: int) -> tuple[int, str | None]:
    conn = sqlite3.connect(str(conftest.TEST_DB))
    try:
        row = conn.execute(
            "SELECT current_episodes, last_episode_change_at FROM animes WHERE id = ?", (anime_id,)
        ).fetchone()
    finally:
        conn.close()
    return int(row[0]), row[1]


def _get_source(anime_id: int) -> str | None:
    conn = sqlite3.connect(str(conftest.TEST_DB))
    try:
        row = conn.execute("SELECT source FROM animes WHERE id = ?", (anime_id,)).fetchone()
    finally:
        conn.close()
    return row[0] if row else None


def _set_source(anime_id: int, source: str) -> None:
    conn = sqlite3.connect(str(conftest.TEST_DB))
    try:
        conn.execute("UPDATE animes SET source = ? WHERE id = ?", (source, anime_id))
        conn.commit()
    finally:
        conn.close()