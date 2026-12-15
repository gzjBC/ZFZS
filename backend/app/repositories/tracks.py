"""追番仓储：所有语句显式带 user_id（越权即查不到，由服务层转 404）。"""

from __future__ import annotations

from datetime import timedelta
from typing import Sequence

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.core.timeutil import local_today, now_iso, quarter_label, quarter_of_date
from app.models.entities import Anime, TrackLog, UserTrack
from app.repositories.animes import title_filter

STATUS_WANTED = "wanted"
STATUS_WATCHING = "watching"
STATUS_COMPLETED = "completed"
STATUS_DROPPED = "dropped"


def get(db: Session, user_id: int, track_id: int) -> UserTrack | None:
    return db.scalar(
        select(UserTrack).where(UserTrack.id == track_id, UserTrack.user_id == user_id)
    )


def get_by_anime(db: Session, user_id: int, anime_id: int) -> UserTrack | None:
    return db.scalar(
        select(UserTrack).where(UserTrack.user_id == user_id, UserTrack.anime_id == anime_id)
    )


def list_tracks(
    db: Session,
    user_id: int,
    *,
    status: str = "all",
    q: str | None = None,
    sort: str = "updated",
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[tuple[UserTrack, Anime]], int]:
    stmt = (
        select(UserTrack, Anime)
        .join(Anime, Anime.id == UserTrack.anime_id)
        .where(UserTrack.user_id == user_id)
    )
    if status == STATUS_WANTED:
        stmt = stmt.where(UserTrack.status == STATUS_WANTED)
    elif status == STATUS_WATCHING:
        stmt = stmt.where(UserTrack.status == STATUS_WATCHING)
    elif status == STATUS_DROPPED:
        stmt = stmt.where(UserTrack.status == STATUS_DROPPED)
    else:  # all = 想看 + 在看（不含看完与弃番）
        stmt = stmt.where(UserTrack.status.in_([STATUS_WANTED, STATUS_WATCHING]))

    if q:
        stmt = stmt.where(title_filter(q))

    total = int(db.scalar(select(func.count()).select_from(stmt.subquery())) or 0)

    if sort == "added":
        stmt = stmt.order_by(UserTrack.added_at.desc(), UserTrack.id.desc())
    elif sort == "broadcast":
        stmt = stmt.order_by(
            Anime.broadcast_start_date.is_(None),
            Anime.broadcast_start_date.desc(),
            UserTrack.id.desc(),
        )
    else:
        stmt = stmt.order_by(UserTrack.updated_at.desc(), UserTrack.id.desc())

    rows = db.execute(stmt.offset((page - 1) * page_size).limit(page_size)).all()
    return [(row[0], row[1]) for row in rows], total


def counts(db: Session, user_id: int) -> dict[str, int]:
    rows = db.execute(
        select(UserTrack.status, func.count(UserTrack.id))
        .where(UserTrack.user_id == user_id)
        .group_by(UserTrack.status)
    ).all()
    by_status = {str(s): int(c) for s, c in rows}
    wanted = by_status.get(STATUS_WANTED, 0)
    watching = by_status.get(STATUS_WATCHING, 0)
    return {
        "all": wanted + watching,
        "wanted": wanted,
        "watching": watching,
        "dropped": by_status.get(STATUS_DROPPED, 0),
        "completed": by_status.get(STATUS_COMPLETED, 0),
    }


def stats(db: Session, user_id: int) -> dict:
    c = counts(db, user_id)
    total = c["wanted"] + c["watching"] + c["completed"] + c["dropped"]
    denominator = c["completed"] + c["watching"] + c["wanted"]
    completion_rate = round(c["completed"] / denominator * 100, 1) if denominator else None
    quarter_rows = db.execute(
        select(UserTrack.finished_quarter, func.count(UserTrack.id))
        .where(
            UserTrack.user_id == user_id,
            UserTrack.status == STATUS_COMPLETED,
            UserTrack.finished_quarter.is_not(None),
        )
        .group_by(UserTrack.finished_quarter)
        .order_by(UserTrack.finished_quarter.desc())
    ).all()
    return {
        "total": total,
        "wanted": c["wanted"],
        "watching": c["watching"],
        "completed": c["completed"],
        "dropped": c["dropped"],
        "completion_rate": completion_rate,
        "quarters": [
            {"quarter": str(q), "label": quarter_label(str(q)), "count": int(n)}
            for q, n in quarter_rows
            if q
        ],
    }


def completed_rows(db: Session, user_id: int, year: int | None = None) -> list[tuple[UserTrack, Anime]]:
    """已看完全部记录，按 finished_at 倒序；缺完成时间的排最后。"""
    stmt = (
        select(UserTrack, Anime)
        .join(Anime, Anime.id == UserTrack.anime_id)
        .where(UserTrack.user_id == user_id, UserTrack.status == STATUS_COMPLETED)
    )
    if year:
        stmt = stmt.where(UserTrack.finished_quarter.like(f"{year}%"))
    stmt = stmt.order_by(
        UserTrack.finished_quarter.is_(None),
        UserTrack.finished_quarter.desc(),
        UserTrack.finished_at.is_(None),
        UserTrack.finished_at.desc(),
        UserTrack.id.desc(),
    )
    return [(row[0], row[1]) for row in db.execute(stmt).all()]


def home_continue_with_anime(
    db: Session, user_id: int, limit: int = 6
) -> list[tuple[UserTrack, Anime]]:
    """首页「继续追番」取数：在看排在前，想看接着排在后，共用 limit 条。"""
    stmt = (
        select(UserTrack, Anime)
        .join(Anime, Anime.id == UserTrack.anime_id)
        .where(
            UserTrack.user_id == user_id,
            UserTrack.status.in_((STATUS_WATCHING, STATUS_WANTED)),
        )
        .order_by(
            case((UserTrack.status == STATUS_WATCHING, 0), else_=1),
            UserTrack.updated_at.desc(),
            UserTrack.id.desc(),
        )
        .limit(limit)
    )
    return [(row[0], row[1]) for row in db.execute(stmt).all()]


def watching_with_anime(db: Session, user_id: int) -> list[tuple[UserTrack, Anime]]:
    stmt = (
        select(UserTrack, Anime)
        .join(Anime, Anime.id == UserTrack.anime_id)
        .where(UserTrack.user_id == user_id, UserTrack.status == STATUS_WATCHING)
        .order_by(UserTrack.updated_at.desc(), UserTrack.id.desc())
    )
    return [(row[0], row[1]) for row in db.execute(stmt).all()]


def create(
    db: Session,
    *,
    user_id: int,
    anime_id: int,
    status: str,
    watched_episodes: int,
    started_at: str | None = None,
) -> UserTrack:
    ts = now_iso()
    track = UserTrack(
        user_id=user_id,
        anime_id=anime_id,
        status=status,
        watched_episodes=watched_episodes,
        added_at=ts,
        started_at=started_at,
        version=1,
        created_at=ts,
        updated_at=ts,
    )
    db.add(track)
    db.flush()
    return track


def save(db: Session, track: UserTrack) -> None:
    track.updated_at = now_iso()
    track.version = (track.version or 1) + 1
    db.flush()


def delete(db: Session, track: UserTrack) -> None:
    db.delete(track)
    db.flush()


def log(
    db: Session,
    *,
    user_id: int,
    track_id: int,
    anime_id: int,
    action: str,
    from_status: str | None = None,
    to_status: str | None = None,
    from_episodes: int | None = None,
    to_episodes: int | None = None,
) -> None:
    db.add(
        TrackLog(
            user_id=user_id,
            track_id=track_id,
            anime_id=anime_id,
            action=action,
            from_status=from_status,
            to_status=to_status,
            from_episodes=from_episodes,
            to_episodes=to_episodes,
            created_at=now_iso(),
        )
    )
    db.flush()


def recently_updated_tracks(
    db: Session, user_id: int, days: int = 7, limit: int = 5
) -> Sequence[tuple[UserTrack, Anime]]:
    """近 N 天有集数更新、且用户没看到最新的在看番（首页 H4）。"""
    since = (local_today() - timedelta(days=days)).strftime("%Y-%m-%d")
    stmt = (
        select(UserTrack, Anime)
        .join(Anime, Anime.id == UserTrack.anime_id)
        .where(
            UserTrack.user_id == user_id,
            UserTrack.status == STATUS_WATCHING,
            Anime.last_episode_change_at.is_not(None),
            Anime.last_episode_change_at >= since,
            UserTrack.watched_episodes < Anime.current_episodes,
        )
        .order_by(Anime.last_episode_change_at.desc(), UserTrack.id.desc())
        .limit(limit)
    )
    return [(row[0], row[1]) for row in db.execute(stmt).all()]


def watched_anime_ids(db: Session, user_id: int) -> set[int]:
    rows = db.execute(select(UserTrack.anime_id).where(UserTrack.user_id == user_id)).all()
    return {int(r[0]) for r in rows}


def quarter_of_finish(iso_ts: str | None) -> str | None:
    return quarter_of_date(iso_ts)


def map_by_anime(db: Session, user_id: int, anime_ids: Sequence[int]) -> dict[int, UserTrack]:
    """批量取当前用户在一批番剧上的追番记录，用于列表内联 track 字段。"""
    ids = [int(i) for i in anime_ids]
    if not ids:
        return {}
    rows = db.scalars(
        select(UserTrack).where(UserTrack.user_id == user_id, UserTrack.anime_id.in_(ids))
    ).all()
    return {int(t.anime_id): t for t in rows}
