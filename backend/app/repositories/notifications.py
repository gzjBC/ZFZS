"""提醒仓储：全部按 user_id 过滤；生成时按 (user_id, anime_id, episode_no) 去重。"""

from __future__ import annotations

from typing import Iterable

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.core.timeutil import now_iso
from app.models.entities import Anime, Notification


def list_items(
    db: Session,
    user_id: int,
    *,
    tab: str = "all",
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[tuple[Notification, Anime | None]], int]:
    base = select(Notification).where(Notification.user_id == user_id)
    if tab == "unread":
        base = base.where(Notification.is_read == 0)
    total = int(db.scalar(select(func.count()).select_from(base.subquery())) or 0)
    page_rows = list(
        db.scalars(
            base.order_by(Notification.created_at.desc(), Notification.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).all()
    )
    if not page_rows:
        return [], total
    anime_ids = {n.anime_id for n in page_rows}
    animes = {a.id: a for a in db.scalars(select(Anime).where(Anime.id.in_(anime_ids))).all()}
    return [(n, animes.get(n.anime_id)) for n in page_rows], total


def unread_count(db: Session, user_id: int) -> int:
    return int(
        db.scalar(
            select(func.count(Notification.id)).where(
                Notification.user_id == user_id, Notification.is_read == 0
            )
        )
        or 0
    )


def get(db: Session, user_id: int, notification_id: int) -> Notification | None:
    return db.scalar(
        select(Notification).where(
            Notification.id == notification_id, Notification.user_id == user_id
        )
    )


def mark_read(db: Session, notification: Notification) -> None:
    if notification.is_read:
        return
    ts = now_iso()
    notification.is_read = 1
    notification.read_at = ts
    notification.updated_at = ts
    db.flush()


def mark_all_read(db: Session, user_id: int) -> int:
    ts = now_iso()
    rows = list(
        db.scalars(
            select(Notification).where(
                Notification.user_id == user_id, Notification.is_read == 0
            )
        ).all()
    )
    for row in rows:
        row.is_read = 1
        row.read_at = ts
        row.updated_at = ts
    db.flush()
    return len(rows)


def existing_episodes(db: Session, user_id: int, anime_id: int) -> set[int]:
    rows = db.execute(
        select(Notification.episode_no).where(
            Notification.user_id == user_id, Notification.anime_id == anime_id
        )
    ).all()
    return {int(r[0]) for r in rows}


def delete_unread_for_anime(db: Session, user_id: int, anime_id: int) -> None:
    db.execute(delete(Notification).where(
        Notification.user_id == user_id, Notification.anime_id == anime_id, Notification.is_read == 0
    ))


def delete_read_before(db: Session, cutoff: str) -> int:
    result = db.execute(delete(Notification).where(Notification.is_read == 1, Notification.read_at < cutoff))
    return result.rowcount


def bulk_create(db: Session, rows: Iterable[dict]) -> int:
    ts = now_iso()
    created = 0
    for row in rows:
        db.add(
            Notification(
                user_id=row["user_id"],
                anime_id=row["anime_id"],
                episode_no=row["episode_no"],
                is_read=0,
                read_at=None,
                created_at=ts,
                updated_at=ts,
            )
        )
        created += 1
    db.flush()
    return created
