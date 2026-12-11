"""更新提醒：生成规则、去重、已读、越权。"""

from __future__ import annotations

import pytest

from app.core.errors import AppError
from app.schemas.requests import SettingsPatchIn, TrackCreateIn
from app.services import me as me_service
from app.services import notifications as notif
from app.services import sync as sync_service
from app.services import tracks as tracks_service


def expect_code(code: int, fn) -> AppError:
    with pytest.raises(AppError) as info:
        fn()
    assert info.value.code == code
    return info.value


def watch(db, user, anime, episodes=1):
    return tracks_service.add(
        db, user, TrackCreateIn(anime_id=anime.id, status="watching", watched_episodes=episodes)
    )


def test_generates_only_for_watching_and_unseen(db, user_a, anime):
    watch(db, user_a, anime, episodes=1)  # current=3，未看到最新
    created = notif.generate_for_anime(db, anime)
    assert created == 1

    data = notif.list_items(db, user_a)
    assert data["total"] == 1
    assert data["items"][0]["episode_no"] == 3
    assert data["items"][0]["type"] == "episode_update"
    assert data["counts"]["unread"] == 1


def test_no_duplicate_and_merged_episode(db, user_a, anime):
    watch(db, user_a, anime, episodes=1)
    notif.generate_for_anime(db, anime)
    assert notif.generate_for_anime(db, anime) == 0

    # 番剧推进到第 8 集，用户仍只看 1 集 → 合并为 1 条（取最新集）
    anime.current_episodes = 8
    anime.total_episodes = 12
    db.commit()
    assert notif.generate_for_anime(db, anime) == 1
    rows = notif.list_items(db, user_a)["items"]
    assert sorted(r["episode_no"] for r in rows) == [3, 8]


def test_no_notification_when_already_caught_up(db, user_a, anime):
    watch(db, user_a, anime, episodes=3)  # 已看到最新
    assert notif.generate_for_anime(db, anime) == 0


def test_no_notification_for_wanted(db, user_a, anime):
    tracks_service.add(db, user_a, TrackCreateIn(anime_id=anime.id))
    assert notif.generate_for_anime(db, anime) == 0


def test_notify_switch_off_blocks_generation(db, user_a, anime):
    watch(db, user_a, anime, episodes=1)
    me_service.update_settings(db, user_a.id, SettingsPatchIn(notify_enabled=False))
    assert notif.generate_for_anime(db, anime) == 0


def test_read_and_read_all_are_idempotent(db, user_a, anime):
    watch(db, user_a, anime, episodes=1)
    notif.generate_for_anime(db, anime)
    row_id = notif.list_items(db, user_a)["items"][0]["id"]

    first = notif.mark_read(db, user_a, row_id)
    assert first["is_read"] is True
    second = notif.mark_read(db, user_a, row_id)
    assert second["read_at"] == first["read_at"]

    anime.current_episodes = 5
    anime.total_episodes = 12
    db.commit()
    notif.generate_for_anime(db, anime)
    assert notif.mark_all_read(db, user_a) == {"updated": 1}
    assert notif.unread(db, user_a) == {"unread": 0, "display": "0"}


def test_unread_display_over_99(db, user_a):
    from app.models.entities import Anime, Notification

    for index in range(120):
        anime = Anime(
            title=f"番剧 {index}",
            title_norm=f"番剧 {index}",
            type="tv",
            status="airing",
            is_available=1,
            current_episodes=1,
            created_at="2026-10-01T00:00:00Z",
            updated_at="2026-10-01T00:00:00Z",
        )
        db.add(anime)
        db.flush()
        db.add(
            Notification(
                user_id=user_a.id,
                anime_id=anime.id,
                episode_no=1,
                is_read=0,
                created_at="2026-12-01T00:00:00Z",
                updated_at="2026-12-01T00:00:00Z",
            )
        )
    db.commit()
    assert notif.unread(db, user_a)["display"] == "99+"


def test_cross_user_notification_is_404(db, user_a, user_b, anime):
    watch(db, user_b, anime, episodes=1)
    notif.generate_for_anime(db, anime)
    row_id = notif.list_items(db, user_b)["items"][0]["id"]

    expect_code(1002, lambda: notif.mark_read(db, user_a, row_id))
    assert notif.list_items(db, user_a)["total"] == 0


def test_apply_episode_update_marks_completed_and_notifies(db, user_a, anime):
    watch(db, user_a, anime, episodes=1)
    result = sync_service.apply_episode_update(db, anime.id, anime.total_episodes)
    assert result["changed"] is True
    assert result["notifications"] == 1

    db.refresh(anime)
    assert anime.status == "completed"
    assert anime.current_episodes == anime.total_episodes
    assert anime.last_episode_change_at is not None


def test_apply_episode_update_is_idempotent(db, anime):
    assert sync_service.apply_episode_update(db, anime.id, 3)["changed"] is False