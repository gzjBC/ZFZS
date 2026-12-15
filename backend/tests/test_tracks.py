"""追番状态机与集数规则：API-15 ~ API-20。"""

from __future__ import annotations

import pytest

from app.core.errors import AppError
from app.schemas.requests import TrackCreateIn, TrackPatchIn
from app.services import tracks as svc


def expect_code(code: int, fn) -> AppError:
    with pytest.raises(AppError) as info:
        fn()
    assert info.value.code == code, info.value.message
    return info.value


def add(db, user, anime, **kwargs) -> dict:
    payload = TrackCreateIn(anime_id=anime.id, **kwargs)
    return svc.add(db, user, payload)


def patch(db, user, track_id, **kwargs) -> dict:
    return svc.update(db, user, track_id, TrackPatchIn(**kwargs))


def test_add_defaults_to_wanted(db, user_a, anime):
    data = add(db, user_a, anime)
    assert data["created"] is True
    assert data["status"] == "wanted"
    assert data["watched_episodes"] == 0
    assert data["version"] == 1
    assert data["anime"]["id"] == anime.id


def test_add_is_idempotent(db, user_a, anime):
    first = add(db, user_a, anime)
    second = add(db, user_a, anime)
    assert second["created"] is False
    assert second["id"] == first["id"]
    assert add(db, user_a, anime, status="watching")["id"] == first["id"]


def test_add_watching_defaults_to_one_episode(db, user_a, anime):
    data = add(db, user_a, anime, status="watching")
    assert data["status"] == "watching"
    assert data["watched_episodes"] == 1
    assert data["started_at"] is not None


def test_add_rejects_over_total(db, user_a, anime):
    expect_code(1005, lambda: add(db, user_a, anime, status="watching", watched_episodes=99))


def test_add_missing_anime(db, user_a):
    expect_code(1002, lambda: svc.add(db, user_a, TrackCreateIn(anime_id=9999)))
    expect_code(1001, lambda: svc.add(db, user_a, TrackCreateIn(anime_id=None)))


def test_add_rejects_unavailable(db, user_a, anime):
    anime.is_available = 0
    db.commit()
    expect_code(1002, lambda: add(db, user_a, anime))


def test_progress_moves_wanted_to_watching(db, user_a, anime):
    track = add(db, user_a, anime)
    data = patch(db, user_a, track["id"], version=track["version"], watched_episodes=2)
    assert data["status"] == "watching"
    assert data["watched_episodes"] == 2
    assert data["started_at"] is not None
    assert data["version"] == track["version"] + 1


def test_progress_back_to_zero_returns_wanted(db, user_a, anime):
    track = add(db, user_a, anime, status="watching", watched_episodes=3)
    data = patch(db, user_a, track["id"], version=track["version"], watched_episodes=0)
    assert data["status"] == "wanted"
    assert data["watched_episodes"] == 0
    assert data["started_at"] is None


def test_start_watching_without_episode_sets_one(db, user_a, anime):
    track = add(db, user_a, anime)
    data = patch(db, user_a, track["id"], version=track["version"], status="watching")
    assert data["status"] == "watching"
    assert data["watched_episodes"] == 1


def test_complete_sets_all_episodes_and_quarter(db, user_a, anime):
    track = add(db, user_a, anime, status="watching", watched_episodes=2)
    data = patch(db, user_a, track["id"], version=track["version"], status="completed")
    assert data["status"] == "completed"
    assert data["watched_episodes"] == anime.total_episodes
    assert data["finished_at"] is not None
    assert data["finished_quarter"] == "2026Q4"


def test_complete_with_unknown_total_keeps_episodes(db, user_a, anime):
    anime.total_episodes = None
    db.commit()
    track = add(db, user_a, anime, status="watching", watched_episodes=5)
    data = patch(db, user_a, track["id"], version=track["version"], status="completed")
    assert data["status"] == "completed"
    assert data["watched_episodes"] == 5


def test_completed_with_smaller_episode_falls_back_to_watching(db, user_a, anime):
    track = add(db, user_a, anime, status="watching", watched_episodes=4)
    done = patch(db, user_a, track["id"], version=track["version"], status="completed")
    assert done["status"] == "completed"

    back = patch(db, user_a, track["id"], version=done["version"], watched_episodes=3)
    assert back["status"] == "watching"
    assert back["finished_at"] is None
    assert back["finished_quarter"] is None


def test_undo_complete_keeps_progress(db, user_a, anime):
    track = add(db, user_a, anime, status="watching", watched_episodes=6)
    done = patch(db, user_a, track["id"], version=track["version"], status="completed")
    undone = patch(db, user_a, track["id"], version=done["version"], status="watching")
    assert undone["status"] == "watching"
    assert undone["watched_episodes"] == anime.total_episodes
    assert undone["finished_at"] is None


def test_drop_keeps_progress_and_restore(db, user_a, anime):
    track = add(db, user_a, anime, status="watching", watched_episodes=3)
    dropped = patch(db, user_a, track["id"], version=track["version"], status="dropped")
    assert dropped["status"] == "dropped"
    assert dropped["watched_episodes"] == 3
    assert dropped["dropped_at"] is not None

    restored = patch(db, user_a, track["id"], version=dropped["version"], status="watching")
    assert restored["status"] == "watching"
    assert restored["dropped_at"] is None
    assert restored["watched_episodes"] == 3


def test_restore_from_dropped_with_zero_episodes_is_wanted(db, user_a, anime):
    track = add(db, user_a, anime)  # wanted, 0 集
    dropped = patch(db, user_a, track["id"], version=track["version"], status="dropped")
    restored = patch(db, user_a, track["id"], version=dropped["version"], status="watching")
    assert restored["status"] == "wanted"
    assert restored["watched_episodes"] == 0


def test_mark_wanted_as_completed(db, user_a, anime):
    track = add(db, user_a, anime)
    done = patch(db, user_a, track["id"], version=track["version"], status="completed")
    assert done["status"] == "completed"
    assert done["watched_episodes"] == anime.total_episodes
    assert done["started_at"] and done["finished_at"] and done["finished_quarter"]
    assert done["version"] > track["version"]


def test_illegal_transition_completed_to_dropped(db, user_a, anime):
    track = add(db, user_a, anime, status="watching", watched_episodes=2)
    done = patch(db, user_a, track["id"], version=track["version"], status="completed")
    expect_code(
        1003, lambda: patch(db, user_a, done["id"], version=done["version"], status="dropped")
    )


def test_version_conflict_returns_409(db, user_a, anime):
    track = add(db, user_a, anime)
    patch(db, user_a, track["id"], version=track["version"], watched_episodes=1)
    error = expect_code(
        1003, lambda: patch(db, user_a, track["id"], version=track["version"], watched_episodes=2)
    )
    assert error.http_status == 409


def test_episode_out_of_range(db, user_a, anime):
    track = add(db, user_a, anime, status="watching", watched_episodes=1)
    error = expect_code(
        1005, lambda: patch(db, user_a, track["id"], version=track["version"], watched_episodes=13)
    )
    assert "12" in error.message


@pytest.mark.parametrize("bad", [-1, 1.5, "abc"])
def test_episode_invalid_values(db, user_a, anime, bad):
    track = add(db, user_a, anime)
    expect_code(
        1001, lambda: patch(db, user_a, track["id"], version=track["version"], watched_episodes=bad)
    )


def test_unknown_total_has_no_upper_bound(db, user_a, anime):
    anime.total_episodes = None
    db.commit()
    track = add(db, user_a, anime, status="watching", watched_episodes=1)
    data = patch(db, user_a, track["id"], version=track["version"], watched_episodes=99)
    assert data["watched_episodes"] == 99


def test_missing_version_is_invalid(db, user_a, anime):
    track = add(db, user_a, anime)
    expect_code(1001, lambda: patch(db, user_a, track["id"], watched_episodes=1))


def test_delete_is_physical_and_logged(db, user_a, anime):
    from sqlalchemy import select

    from app.models.entities import TrackLog

    track = add(db, user_a, anime)
    assert svc.delete(db, user_a, track["id"]) == {"deleted": True}
    expect_code(1002, lambda: svc.get_one(db, user_a, track["id"]))

    actions = [row.action for row in db.scalars(select(TrackLog)).all()]
    assert "delete" in actions


def test_delete_with_wrong_version(db, user_a, anime):
    track = add(db, user_a, anime)
    expect_code(1003, lambda: svc.delete(db, user_a, track["id"], version=999))


# ---------------- 越权：A 不能碰 B 的资源（一律 404 / 1002） ----------------
def test_cross_user_access_is_404(db, user_a, user_b, anime):
    track = add(db, user_b, anime, status="watching", watched_episodes=2)

    expect_code(1002, lambda: svc.get_one(db, user_a, track["id"]))
    expect_code(
        1002,
        lambda: patch(db, user_a, track["id"], version=track["version"], watched_episodes=3),
    )
    expect_code(1002, lambda: svc.delete(db, user_a, track["id"]))

    # B 的记录不受影响
    assert svc.get_one(db, user_b, track["id"])["watched_episodes"] == 2


def test_list_counts_are_per_user(db, user_a, user_b, anime):
    add(db, user_a, anime)
    add(db, user_b, anime, status="watching", watched_episodes=1)

    data_a = svc.list_tracks(db, user_a)
    assert data_a["total"] == 1
    assert data_a["counts"] == {"all": 1, "wanted": 1, "watching": 0, "dropped": 0}
    assert len(data_a["items"]) == 1
