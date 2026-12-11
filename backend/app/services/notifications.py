"""更新提醒业务。

生成条件（REQ-ANI-03 F1）：
- 追番状态为「在看」
- ``watched_episodes < animes.current_episodes``
- 用户提醒开关开启
- 同 (user_id, anime_id, episode_no) 不重复；一次更新跨多集时合并为一条（取最新集）
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import errors
from app.core.errors import AppError
from app.models.entities import Anime, User
from app.models.entities import UserTrack
from app.repositories import notifications as notifications_repo
from app.repositories import settings as settings_repo
from app.schemas.dto import notification_dto


def list_items(
    db: Session, user: User, *, tab: str = "all", page: int = 1, page_size: int = 20
) -> dict:
    tab = (tab or "all").strip() or "all"
    if tab not in {"all", "unread"}:
        raise errors.invalid("tab 只能是 all 或 unread")
    try:
        page = max(1, int(page or 1))
        page_size = min(max(1, int(page_size or 20)), 100)
    except (TypeError, ValueError) as exc:
        raise errors.invalid("分页参数不合法") from exc

    rows, total = notifications_repo.list_items(
        db, user.id, tab=tab, page=page, page_size=page_size
    )
    return {
        "items": [notification_dto(n, anime) for n, anime in rows],
        "counts": {"unread": notifications_repo.unread_count(db, user.id)},
        "page": page,
        "page_size": page_size,
        "total": total,
    }


def unread(db: Session, user: User) -> dict:
    count = notifications_repo.unread_count(db, user.id)
    return {"unread": count, "display": "99+" if count > 99 else str(count)}


def mark_read(db: Session, user: User, notification_id: int) -> dict:
    row = notifications_repo.get(db, user.id, notification_id)
    if row is None:
        raise errors.not_found("提醒不存在")
    notifications_repo.mark_read(db, row)
    db.commit()
    return {"id": row.id, "is_read": True, "read_at": row.read_at}


def mark_all_read(db: Session, user: User) -> dict:
    updated = notifications_repo.mark_all_read(db, user.id)
    db.commit()
    return {"updated": updated}


def generate_for_anime(
    db: Session, anime: Anime, *, current_episodes: int | None = None, commit: bool = True
) -> int:
    """番剧集数更新后批量生成提醒（同步任务与内部补录共用）。"""
    latest = anime.current_episodes if current_episodes is None else current_episodes
    if not latest or latest <= 0:
        return 0

    tracks = db.scalars(
        select(UserTrack).where(
            UserTrack.anime_id == anime.id, UserTrack.status == "watching"
        )
    ).all()

    rows: list[dict] = []
    for track in tracks:
        if track.watched_episodes >= latest:
            continue
        if not settings_repo.is_notify_enabled(db, track.user_id):
            continue
        existing = notifications_repo.existing_episodes(db, track.user_id, anime.id)
        if latest in existing:
            continue
        rows.append({"user_id": track.user_id, "anime_id": anime.id, "episode_no": latest})

    if not rows:
        return 0
    created = notifications_repo.bulk_create(db, rows)
    if commit:
        db.commit()
    return created
