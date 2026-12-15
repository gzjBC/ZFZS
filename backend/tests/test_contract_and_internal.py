"""接口契约（路由齐全 + 顺序正确）与内部接口、AI 关闭态。"""

from __future__ import annotations

import pytest

from app.core.errors import AppError
from app.schemas.requests import AiSummaryIn, AnimeUpsertIn, SyncRunIn
from app.services import ai_client, catalog
from app.services import sync as sync_service

EXPECTED = {
    ("POST", "/api/v1/auth/register"),
    ("POST", "/api/v1/auth/login"),
    ("POST", "/api/v1/auth/logout"),
    ("GET", "/api/v1/me"),
    ("GET", "/api/v1/me/stats"),
    ("GET", "/api/v1/me/settings"),
    ("PATCH", "/api/v1/me/settings"),
    ("PATCH", "/api/v1/me/password"),
    ("PATCH", "/api/v1/me/email"),
    ("GET", "/api/v1/animes/seasons"),
    ("GET", "/api/v1/animes/season"),
    ("GET", "/api/v1/animes/filters"),
    ("GET", "/api/v1/animes"),
    ("GET", "/api/v1/animes/{anime_id}"),
    ("POST", "/api/v1/tracks"),
    ("GET", "/api/v1/tracks"),
    ("GET", "/api/v1/tracks/completed"),
    ("GET", "/api/v1/tracks/{track_id}"),
    ("PATCH", "/api/v1/tracks/{track_id}"),
    ("DELETE", "/api/v1/tracks/{track_id}"),
    ("GET", "/api/v1/notifications"),
    ("GET", "/api/v1/notifications/unread-count"),
    ("PATCH", "/api/v1/notifications/{notification_id}/read"),
    ("POST", "/api/v1/notifications/read-all"),
    ("GET", "/api/v1/calendar"),
    ("GET", "/api/v1/discover"),
    ("GET", "/api/v1/home"),
    ("POST", "/api/v1/ai/synopsis-summary"),
    ("POST", "/api/v1/ai/recommend-reason"),
    ("POST", "/api/v1/ai/search"),
    ("POST", "/api/v1/ai/taste"),
    ("GET", "/api/v1/health"),
    ("POST", "/api/v1/internal/animes/upsert"),
    ("POST", "/api/v1/internal/sync/run"),
    ("GET", "/api/v1/media/animes/{anime_id}"),
    ("PUT", "/api/v1/media/animes/{anime_id}/source"),
    ("POST", "/api/v1/media/animes/{anime_id}/source/discover"),
    ("GET", "/api/v1/media/animes/{anime_id}/resources"),
    ("GET", "/api/v1/media/animes/{anime_id}/candidates"),
    ("PUT", "/api/v1/media/animes/{anime_id}/episodes/{episode_no}"),
    ("GET", "/api/v1/media/episodes/{episode_id}/video"),
    ("GET", "/api/v1/media/episodes/{episode_id}/subtitle"),
    ("PUT", "/api/v1/media/episodes/{episode_id}/progress"),
    # 双凭证与用户模型配置（v1.4 / v1.3 已实现，补登记）
    ("POST", "/api/v1/auth/refresh"),
    ("GET", "/api/v1/auth/session"),
    ("POST", "/api/v1/auth/logout-all"),
    ("GET", "/api/v1/me/ai-config"),
    ("PUT", "/api/v1/me/ai-config"),
    ("POST", "/api/v1/me/ai-config/test"),
    # 在线看番 M7（REQ-MEDIA-02）
    ("GET", "/api/v1/online/rules"),
    ("GET", "/api/v1/online/rules/{rule_id}"),
    ("POST", "/api/v1/online/rules/import"),
    ("PATCH", "/api/v1/online/rules/{rule_id}"),
    ("DELETE", "/api/v1/online/rules/{rule_id}"),
    ("POST", "/api/v1/online/rules/{rule_id}/test"),
    ("POST", "/api/v1/online/rules/{rule_id}/search"),
    ("PUT", "/api/v1/online/animes/{anime_id}/binding"),
    ("DELETE", "/api/v1/online/animes/{anime_id}/binding"),
    ("GET", "/api/v1/online/animes/{anime_id}"),
    ("POST", "/api/v1/online/animes/{anime_id}/episodes/{episode_key}/resolve"),
    ("PUT", "/api/v1/online/animes/{anime_id}/episodes/{episode_key}/progress"),
    ("GET", "/api/v1/online/play/{token}"),
}


def collect_routes():
    """FastAPI 0.137 起 include_router 是延迟展开的，app.routes 只留占位符，
    因此统一从 OpenAPI schema 读取真实注册结果。"""
    from app.main import app

    schema = app.openapi()
    found: set[tuple[str, str]] = set()
    for path, ops in schema.get("paths", {}).items():
        for method in ops:
            found.add((method.upper(), path))
    return found, list(schema.get("paths", {}).keys())


def test_expected_endpoints_registered():
    found, _paths = collect_routes()
    missing = EXPECTED - found
    assert not missing, f"缺少接口: {sorted(missing)}"


def test_no_unexpected_business_route():
    found, _paths = collect_routes()
    extra = {item for item in found if item[1].startswith("/api/v1") and item not in EXPECTED}
    assert not extra, f"多出的接口: {sorted(extra)}"


def test_fixed_paths_registered_before_param_paths():
    """顺序错了会导致 /animes/seasons 被 /animes/{anime_id} 吃掉。"""
    _found, paths = collect_routes()
    assert paths.index("/api/v1/animes/seasons") < paths.index("/api/v1/animes/{anime_id}")
    assert paths.index("/api/v1/animes/season") < paths.index("/api/v1/animes/{anime_id}")
    assert paths.index("/api/v1/animes/filters") < paths.index("/api/v1/animes/{anime_id}")
    assert paths.index("/api/v1/tracks/completed") < paths.index("/api/v1/tracks/{track_id}")
    assert paths.index("/api/v1/notifications/unread-count") < paths.index(
        "/api/v1/notifications/{notification_id}/read"
    )


def test_unified_response_shape():
    from app.core.errors import fail, ok

    assert ok({"a": 1}) == {"code": 0, "message": "ok", "data": {"a": 1}}
    assert ok() == {"code": 0, "message": "ok", "data": {}}
    body = fail(1003)
    assert set(body) == {"code", "message", "data"}


def test_error_http_status_mapping():
    from app.core.errors import AppError

    assert AppError(1002).http_status == 404
    assert AppError(1100).http_status == 401
    assert AppError(1105).http_status == 401
    assert AppError(1004).http_status == 429
    assert AppError(1001).http_status == 200
    assert AppError(1003, http_status=409).http_status == 409


# ---------------- AI（默认关闭） ----------------
def test_ai_disabled_returns_2100(db):
    with pytest.raises(AppError) as info:
        ai_client.synopsis_summary(db, anime_id=1)
    assert info.value.code == 2100
    assert info.value.data == {"enabled": False}

    with pytest.raises(AppError) as info2:
        ai_client.chat_search(db, query="找一部日常番")
    assert info2.value.code == 2100


def test_ai_summary_requires_anime_id(db):
    # 未启用时优先报 2100（与接口文档一致：先判开关）
    with pytest.raises(AppError) as info:
        ai_client.synopsis_summary(db, anime_id=None)
    assert info.value.code == 2100
    assert AiSummaryIn(anime_id=None).anime_id is None


# ---------------- 内部接口：补录与同步 ----------------


def test_internal_upsert_creates_and_updates(db):
    created = sync_service.upsert_anime(
        db,
        anime_data={
            "title": "补录番",
            "title_orig": "Manual Anime",
            "status": "airing",
            "broadcast_start_date": "2026-10-08",
            "total_episodes": 12,
            "current_episodes": 2,
        },
        tags=["奇幻", "冒险"],
        external_ids={"bangumi": "10001"},
    )
    assert created["created"] is True

    detail = catalog.detail(db, created["id"])
    assert detail["season"] == "2026Q4"
    assert detail["broadcast_year"] == 2026
    assert sorted(detail["tags"]) == sorted(["奇幻", "冒险"])

    again = sync_service.upsert_anime(
        db,
        anime_data={"id": created["id"], "title": "补录番 改", "current_episodes": 5},
        tags=["奇幻"],
    )
    assert again["created"] is False
    assert catalog.detail(db, created["id"])["title"] == "补录番 改"


def test_internal_upsert_matches_by_external_id(db):
    first = sync_service.upsert_anime(
        db,
        anime_data={"title": "外部番", "status": "airing"},
        external_ids={"bangumi": "20002"},
    )
    second = sync_service.upsert_anime(
        db,
        anime_data={"title": "外部番 2", "status": "airing"},
        external_ids={"bangumi": "20002"},
    )
    assert second["id"] == first["id"]
    assert second["created"] is False


def test_internal_upsert_requires_title(db):
    with pytest.raises(AppError) as info:
        sync_service.upsert_anime(db, anime_data={"status": "airing"})
    assert info.value.code == 1001


def test_sync_run_records_job(db):
    result = sync_service.run_sync(db, job_type="incremental", provider="bangumi")
    assert result["status"] == "success"
    assert result["job_id"] > 0
    assert result["fetched"] == 0  # 未启用 Bangumi（无 token）时按「没有数据」处理，不算失败


def test_sync_run_rejects_bad_job_type(db):
    with pytest.raises(AppError) as info:
        sync_service.run_sync(db, job_type="unknown")
    assert info.value.code == 1001
    assert SyncRunIn().job_type == "incremental"


def test_upsert_manual_can_override_third_party_record(db, anime):
    """人工补录（manual=True）就是修数据用的，第三方记录也应能被改。"""
    anime.source = "third_party"
    db.commit()
    sync_service.upsert_anime(db, anime_data={"id": anime.id, "title": "人工修正后的标题"})
    assert catalog.detail(db, anime.id)["title"] == "人工修正后的标题"
    assert AnimeUpsertIn().anime == {}


def test_sync_does_not_override_manual_record(db, anime):
    """同步（manual=False）只能改 third_party，绝不能冲掉人工录入的字段。"""
    anime.source = "manual"
    db.commit()
    sync_service.upsert_anime(db, anime_data={"id": anime.id, "title": "上游标题"}, manual=False)
    assert catalog.detail(db, anime.id)["title"] != "上游标题"
