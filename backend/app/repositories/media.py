"""按账号读取媒体数据，通过 SQLite 唯一键和版本号协调写入。"""

from sqlalchemy import select, update
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session

from app.core.timeutil import now_iso
from app.models.media import MediaEpisode, MediaProgress, MediaSource


def source(db: Session, user_id: int, anime_id: int) -> MediaSource | None:
    return db.scalar(
        select(MediaSource)
        .where(MediaSource.user_id == user_id, MediaSource.anime_id == anime_id)
        .execution_options(populate_existing=True)
    )


def bind_source(db: Session, user_id: int, anime_id: int, mikan_id: int, *, replace: bool = True) -> None:
    now = now_iso()
    stmt = insert(MediaSource).values(
        user_id=user_id, anime_id=anime_id, mikan_id=mikan_id, created_at=now, updated_at=now
    )
    if not replace:
        db.execute(stmt.on_conflict_do_nothing(index_elements=["user_id", "anime_id"]))
        return
    db.execute(
        stmt.on_conflict_do_update(
            index_elements=["user_id", "anime_id"],
            set_={
                "mikan_id": mikan_id,
                "releases_json": None,
                "fetched_at": None,
                "attempted_at": None,
                "updated_at": now,
            },
            where=MediaSource.mikan_id != mikan_id,
        )
    )


def cache_source(db: Session, user_id: int, anime_id: int, mikan_id: int, releases: str | None) -> None:
    now = now_iso()
    values = {"attempted_at": now, "updated_at": now}
    if releases is not None:
        values.update(releases_json=releases, fetched_at=now)
    db.execute(
        update(MediaSource)
        .where(
            MediaSource.user_id == user_id, MediaSource.anime_id == anime_id, MediaSource.mikan_id == mikan_id
        )
        .values(**values)
    )


def episodes(
    db: Session, user_id: int, anime_id: int, progress_user_id: int | None = None
) -> list[tuple[MediaEpisode, MediaProgress | None]]:
    progress_user_id = user_id if progress_user_id is None else progress_user_id
    stmt = (
        select(MediaEpisode, MediaProgress)
        .outerjoin(
            MediaProgress,
            (MediaProgress.episode_id == MediaEpisode.id) & (MediaProgress.user_id == progress_user_id),
        )
        .where(MediaEpisode.user_id == user_id, MediaEpisode.anime_id == anime_id)
        .order_by(MediaEpisode.episode_no)
    )
    return [(episode, progress) for episode, progress in db.execute(stmt)]


def episode(db: Session, user_id: int, episode_id: int) -> MediaEpisode | None:
    return db.scalar(
        select(MediaEpisode).where(MediaEpisode.user_id == user_id, MediaEpisode.id == episode_id)
    )


def assigned_files(db: Session, user_id: int) -> dict[str, MediaEpisode]:
    return {
        row.file_key: row for row in db.scalars(select(MediaEpisode).where(MediaEpisode.user_id == user_id))
    }


def attach(
    db: Session, user_id: int, anime_id: int, episode_no: int, file_key: str, size: int, mtime_ns: int
) -> int:
    slot = db.scalar(
        select(MediaEpisode).where(
            MediaEpisode.user_id == user_id,
            MediaEpisode.anime_id == anime_id,
            MediaEpisode.episode_no == episode_no,
        )
    )
    existing = db.scalar(
        select(MediaEpisode).where(MediaEpisode.user_id == user_id, MediaEpisode.file_key == file_key)
    )
    if existing is not None and existing is not slot:
        db.delete(existing)
        db.flush()

    now = now_iso()
    new_slot = slot is None
    if slot is None:
        slot = MediaEpisode(user_id=user_id, anime_id=anime_id, episode_no=episode_no, created_at=now)
        db.add(slot)
    elif (slot.file_key, slot.file_size, slot.mtime_ns) == (file_key, size, mtime_ns):
        return slot.id
    else:
        db.execute(
            update(MediaProgress)
            .where(MediaProgress.episode_id == slot.id)
            .values(position_ms=0, revision=MediaProgress.revision + 1, updated_at=now)
        )

    slot.file_key, slot.file_size, slot.mtime_ns = file_key, size, mtime_ns
    slot.updated_at = now
    db.flush()
    if new_slot:
        db.add(
            MediaProgress(
                user_id=user_id, episode_id=slot.id, position_ms=0, revision=1, created_at=now, updated_at=now
            )
        )
    return slot.id


def save_position(db: Session, user_id: int, episode_id: int, position_ms: int, revision: int) -> bool:
    now = now_iso()
    if revision == 0:
        stmt = (
            insert(MediaProgress)
            .values(
                user_id=user_id,
                episode_id=episode_id,
                position_ms=position_ms,
                revision=1,
                created_at=now,
                updated_at=now,
            )
            .on_conflict_do_nothing(index_elements=["user_id", "episode_id"])
        )
    else:
        stmt = (
            update(MediaProgress)
            .where(
                MediaProgress.user_id == user_id,
                MediaProgress.episode_id == episode_id,
                MediaProgress.revision == revision,
            )
            .values(position_ms=position_ms, revision=revision + 1, updated_at=now)
        )
    return db.execute(stmt).rowcount == 1
