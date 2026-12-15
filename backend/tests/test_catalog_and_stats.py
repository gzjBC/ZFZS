"""番剧库、统计、日历、发现、首页聚合的口径校验。"""

from __future__ import annotations

import pytest
from sqlalchemy import select, text

from app.core.errors import AppError
from app.models.entities import AnimeTag, Notification, Tag
from app.schemas.requests import TrackCreateIn, TrackPatchIn
from app.services import calendar as calendar_service
from app.services import catalog
from app.services import discover as discover_service
from app.services import home as home_service
from app.services import me as me_service
from app.services import tracks as tracks_service
from tests.conftest import make_anime


def expect_code(code: int, fn) -> AppError:
    with pytest.raises(AppError) as info:
        fn()
    assert info.value.code == code
    return info.value


def tag(db, anime, name):
    row = db.scalar(select(Tag).where(Tag.name == name))
    if row is None:
        row = Tag(name=name, created_at="2026-10-01T00:00:00Z")
        db.add(row)
        db.flush()
    db.add(AnimeTag(anime_id=anime.id, tag_id=row.id, created_at="2026-10-01T00:00:00Z"))
    db.commit()
    return row


# ---------------- 统计（API-09） ----------------
def test_stats_excludes_dropped_from_completion_rate(db, user_a, anime):
    other = make_anime(db, title="另一部", title_norm="另一部", total_episodes=6, current_episodes=6)
    third = make_anime(db, title="第三部", title_norm="第三部", total_episodes=4, current_episodes=4)

    tracks_service.add(db, user_a, TrackCreateIn(anime_id=anime.id))  # wanted
    t2 = tracks_service.add(
        db, user_a, TrackCreateIn(anime_id=other.id, status="watching", watched_episodes=2)
    )
    t3 = tracks_service.add(
        db, user_a, TrackCreateIn(anime_id=third.id, status="watching", watched_episodes=3)
    )
    tracks_service.update(db, user_a, t2["id"], TrackPatchIn(version=t2["version"], status="completed"))
    dropped = tracks_service.update(
        db, user_a, t3["id"], TrackPatchIn(version=t3["version"], status="dropped")
    )

    stats = me_service.stats(db, user_a)
    assert stats["total"] == 3
    assert stats["wanted"] == 1
    assert stats["completed"] == 1
    assert stats["dropped"] == 1
    # 1 / (1 + 1 + 0) = 50.0，分母不含弃番
    assert stats["completion_rate"] == 50.0
    assert [q["quarter"] for q in stats["quarters"]] == ["2026Q4"]
    assert dropped["status"] == "dropped"


def test_stats_completion_rate_null_when_denominator_zero(db, user_a):
    stats = me_service.stats(db, user_a)  # 零追番 → 分母 0
    assert stats["total"] == 0
    assert stats["completion_rate"] is None


# ---------------- 番剧库（API-10 ~ API-14） ----------------
def test_season_hides_stalled_only_for_current_season(db):
    make_anime(db, title="停更番", title_norm="停更番", status="stalled")
    data = catalog.season_page(db, season="2026Q4")
    assert all(item["status"] != "stalled" for item in data["items"])

    data_history = catalog.season_page(db, season="2026Q3")
    assert data_history["total"] == 0  # 无该季番剧

    make_anime(
        db,
        title="老番",
        title_norm="老番",
        status="stalled",
        season="2026Q3",
        broadcast_start_date="2026-08-01",
    )
    data_history = catalog.season_page(db, season="2026Q3")
    assert [item["status"] for item in data_history["items"]] == ["stalled"]


def test_season_invalid_format(db):
    expect_code(1001, lambda: catalog.season_page(db, season="2026-4"))


def test_seasons_sorted_desc_with_label(db):
    make_anime(db, season="2026Q4")
    make_anime(db, title="Q3番", title_norm="q3番", season="2026Q3", broadcast_start_date="2026-08-01")
    data = catalog.seasons(db)
    assert [x["season"] for x in data["items"]] == ["2026Q4", "2026Q3"]
    assert data["items"][0]["label"] == "2026 年 10-12 月"


def test_anime_list_filters_and_tag_intersection(db):
    a = make_anime(db, title="奇幻机甲", title_norm="奇幻机甲 steel")
    b = make_anime(db, title="轻松日常", title_norm="轻松日常 daily")
    tag(db, a, "奇幻")
    tag(db, a, "机甲")
    tag(db, b, "日常")

    by_query = catalog.list_animes(db, q="奇幻")
    assert by_query["total"] == 1

    both = catalog.list_animes(db, type_="奇幻,机甲")
    assert both["total"] == 1

    none = catalog.list_animes(db, type_="奇幻", tag="日常")
    assert none["total"] == 0


def test_anime_filters_counts_tags_sorted(db):
    a = make_anime(db, title="甲", title_norm="甲")
    b = make_anime(db, title="乙", title_norm="乙")
    c = make_anime(db, title="丙", title_norm="丙")
    for anime in (a, b):
        tag(db, anime, "冒险")
        tag(db, anime, "热门")
    for anime in (a, b, c):
        tag(db, anime, "奇幻")
    tag(db, a, "日常")
    data = catalog.filters(db)
    assert [(item["name"], item["count"]) for item in data["tags"]] == [("奇幻", 3), ("冒险", 2)]
    assert {"value": "airing", "label": "放送中", "count": 3} in data["statuses"]
    assert data["years"][0]["value"] == 2026


def test_anime_detail_not_found(db):
    expect_code(1002, lambda: catalog.detail(db, 999999))
    data = catalog.detail(db, make_anime(db, title="详情番", title_norm="详情番").id)
    assert data["synopsis"] is not None
    assert data["track"] is None
    assert "data_updated_at" in data


def test_anime_detail_embeds_track_for_owner(db, user_a, anime):
    t = tracks_service.add(db, user_a, TrackCreateIn(anime_id=anime.id))
    data = catalog.detail(db, anime.id, user_id=user_a.id)
    assert data["track"]["id"] == t["id"]
    assert data["track"]["version"] == t["version"]


# ---------------- 已看完分组（API-17） ----------------
def test_completed_groups_and_time_unknown(db, user_a):
    from datetime import datetime, timezone

    from app.models.entities import UserTrack

    a1 = make_anime(db, title="完结一", title_norm="完结一", total_episodes=3)
    a2 = make_anime(db, title="完结二", title_norm="完结二", total_episodes=3)
    for item in (a1, a2):
        created = tracks_service.add(
            db, user_a, TrackCreateIn(anime_id=item.id, status="watching", watched_episodes=3)
        )
        tracks_service.update(
            db, user_a, created["id"], TrackPatchIn(version=created["version"], status="completed")
        )

    # 人为造一条缺完成时间的记录：库里有 CHECK 拦截，测试用 PRAGMA 临时放行以覆盖兜底分支
    lonely = make_anime(db, title="未知时间", title_norm="未知时间")
    db.commit()
    db.execute(text("PRAGMA ignore_check_constraints = ON"))
    db.add(
        UserTrack(
            user_id=user_a.id,
            anime_id=lonely.id,
            status="completed",
            watched_episodes=1,
            added_at="2026-01-01T00:00:00Z",
            finished_at=None,
            finished_quarter=None,
            version=1,
            created_at="2026-01-01T00:00:00Z",
            updated_at="2026-01-01T00:00:00Z",
        )
    )
    db.commit()
    db.execute(text("PRAGMA ignore_check_constraints = OFF"))

    data = tracks_service.completed(db, user_a)
    assert data["total"] == 3
    assert data["groups"][0]["quarter"] == "2026Q4"
    assert data["groups"][0]["label"] == "2026 年 10-12 月"
    assert data["groups"][0]["count"] == 2
    assert data["time_unknown"]["count"] == 1
    assert data["time_unknown"]["label"] == "时间未知"


def test_completed_without_unknown_returns_empty_bucket(db, user_a, anime):
    created = tracks_service.add(
        db, user_a, TrackCreateIn(anime_id=anime.id, status="watching", watched_episodes=2)
    )
    tracks_service.update(
        db, user_a, created["id"], TrackPatchIn(version=created["version"], status="completed")
    )
    data = tracks_service.completed(db, user_a)
    assert data["time_unknown"]["count"] == 0
    assert data["time_unknown"]["items"] == []


# ---------------- 日历（API-25） ----------------
def test_calendar_groups_by_weekday(db, user_a, anime):
    tracks_service.add(
        db, user_a, TrackCreateIn(anime_id=anime.id, status="watching", watched_episodes=1)
    )
    make_anime(
        db,
        title="无排期",
        title_norm="无排期",
        broadcast_weekday=None,
        total_episodes=12,
    )
    data = calendar_service.week(db, user_a, "2026-12-08")
    assert data["week_start"] == "2026-12-07"  # 归一到周一
    assert data["days"][0]["weekday"] == 1
    assert data["days"][0]["date"] == "2026-12-07"
    assert len(data["days"][0]["items"]) == 1
    assert data["days"][0]["items"][0]["anime_title"] == anime.title


def test_calendar_rejects_bad_date(db, user_a):
    expect_code(1001, lambda: calendar_service.week(db, user_a, "2026/12/08"))


# ---------------- 发现 / 首页 ----------------
def test_discover_blocks(db, user_a, anime):
    data = discover_service.page(db, None, 12)
    assert set(data.keys()) == {"hot", "new", "recommend", "tags"}
    assert data["recommend"]["enabled"] is False
    assert data["hot"]["items"]

    logged = discover_service.page(db, user_a.id, 12)
    assert logged["recommend"]["enabled"] is False


def test_home_anonymous_vs_logged_in(db, user_a, anime):
    anon = home_service.aggregate(db, None)
    assert anon["continue_watching"] == {"mode": "login_prompt"}
    assert anon["week_updates"] is None
    assert anon["hero"] is not None
    assert anon["season_preview"] is not None

    empty = home_service.aggregate(db, user_a)
    assert empty["continue_watching"]["mode"] == "empty"

    tracks_service.add(
        db, user_a, TrackCreateIn(anime_id=anime.id, status="watching", watched_episodes=1)
    )
    filled = home_service.aggregate(db, user_a)
    assert filled["continue_watching"]["mode"] == "list"
    assert filled["continue_watching"]["items"][0]["next_episode"] == anime.current_episodes + 1


def test_home_week_updates(db, user_a, anime):
    tracks_service.add(
        db, user_a, TrackCreateIn(anime_id=anime.id, status="watching", watched_episodes=1)
    )
    from app.core.timeutil import now_iso

    anime.last_episode_change_at = now_iso()
    anime.current_episodes = 5
    db.commit()

    data = home_service.aggregate(db, user_a)
    assert data["week_updates"] is not None
    assert data["week_updates"]["items"][0]["new_episodes"] == 4


def test_home_does_not_leak_other_users(db, user_a, user_b, anime):
    tracks_service.add(
        db, user_b, TrackCreateIn(anime_id=anime.id, status="watching", watched_episodes=1)
    )
    data = home_service.aggregate(db, user_a)
    assert data["continue_watching"]["mode"] == "empty"


def test_read_notification_is_kept_when_track_is_deleted(db, user_a, anime):
    tracks_service.add(
        db, user_a, TrackCreateIn(anime_id=anime.id, status="watching", watched_episodes=1)
    )
    anime.current_episodes = 4
    db.commit()
    from app.services import notifications as notif

    notif.generate_for_anime(db, anime)
    notification = db.scalar(select(Notification).where(Notification.user_id == user_a.id))
    notif.mark_read(db, user_a, notification.id)
    track = tracks_service.list_tracks(db, user_a)["items"][0]
    tracks_service.delete(db, user_a, track["id"])

    rows = db.scalars(select(Notification).where(Notification.user_id == user_a.id)).all()
    assert [row.id for row in rows] == [notification.id]
