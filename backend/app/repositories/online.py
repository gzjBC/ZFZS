"""在线看番数据访问：规则、绑定、分集缓存与进度。"""

from __future__ import annotations

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session

from app.core.timeutil import now_iso
from app.models.online import OnlineBinding, OnlineProgress, OnlineRule


def rules(db: Session, user_id: int, page: int, page_size: int) -> tuple[list[OnlineRule], int]:
    total = db.scalar(select(func.count()).select_from(OnlineRule).where(OnlineRule.user_id == user_id)) or 0
    rows = list(
        db.scalars(
            select(OnlineRule)
            .where(OnlineRule.user_id == user_id)
            .order_by(OnlineRule.updated_at.desc(), OnlineRule.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    )
    return rows, int(total)


def count_rules(db: Session, user_id: int) -> int:
    stmt = select(func.count()).select_from(OnlineRule).where(OnlineRule.user_id == user_id)
    return int(db.scalar(stmt) or 0)


def rule(db: Session, user_id: int, rule_id: int) -> OnlineRule | None:
    return db.scalar(
        select(OnlineRule)
        .where(OnlineRule.user_id == user_id, OnlineRule.id == rule_id)
        .execution_options(populate_existing=True)
    )


def rule_by_name(db: Session, user_id: int, name: str) -> OnlineRule | None:
    return db.scalar(
        select(OnlineRule)
        .where(OnlineRule.user_id == user_id, OnlineRule.name == name)
        .execution_options(populate_existing=True)
    )


def upsert_rule(
    db: Session, user_id: int, name: str, version: str, domain: str, config_json: str
) -> None:
    now = now_iso()
    stmt = insert(OnlineRule).values(
        user_id=user_id,
        name=name,
        version=version,
        domain=domain,
        config_json=config_json,
        enabled=1,
        created_at=now,
        updated_at=now,
    )
    db.execute(
        stmt.on_conflict_do_update(
            index_elements=["user_id", "name"],
            set_={
                "version": version,
                "domain": domain,
                "config_json": config_json,
                "updated_at": now,
            },
        )
    )


def set_enabled(db: Session, user_id: int, rule_id: int, enabled: bool) -> bool:
    result = db.execute(
        update(OnlineRule)
        .where(OnlineRule.user_id == user_id, OnlineRule.id == rule_id)
        .values(enabled=1 if enabled else 0, updated_at=now_iso())
    )
    return result.rowcount == 1


def set_last_test(db: Session, user_id: int, rule_id: int, ok: bool, message: str) -> bool:
    result = db.execute(
        update(OnlineRule)
        .where(OnlineRule.user_id == user_id, OnlineRule.id == rule_id)
        .values(
            last_test_ok=1 if ok else 0,
            last_test_at=now_iso(),
            last_test_message=message[:300],
            updated_at=now_iso(),
        )
    )
    return result.rowcount == 1


def delete_rule(db: Session, user_id: int, rule_id: int) -> bool:
    result = db.execute(delete(OnlineRule).where(OnlineRule.user_id == user_id, OnlineRule.id == rule_id))
    return result.rowcount == 1


def binding(db: Session, user_id: int, anime_id: int) -> OnlineBinding | None:
    return db.scalar(
        select(OnlineBinding)
        .where(OnlineBinding.user_id == user_id, OnlineBinding.anime_id == anime_id)
        .execution_options(populate_existing=True)
    )


def upsert_binding(
    db: Session,
    user_id: int,
    anime_id: int,
    rule_id: int,
    entry_url: str,
    entry_title: str,
    chapters_json: str | None,
    fetched_at: str | None,
) -> None:
    now = now_iso()
    stmt = insert(OnlineBinding).values(
        user_id=user_id,
        anime_id=anime_id,
        rule_id=rule_id,
        entry_url=entry_url,
        entry_title=entry_title,
        road_index=0,
        chapters_json=chapters_json,
        fetched_at=fetched_at,
        created_at=now,
        updated_at=now,
    )
    db.execute(
        stmt.on_conflict_do_update(
            index_elements=["user_id", "anime_id"],
            set_={
                "rule_id": rule_id,
                "entry_url": entry_url,
                "entry_title": entry_title,
                "road_index": 0,
                "chapters_json": chapters_json,
                "fetched_at": fetched_at,
                "updated_at": now,
            },
        )
    )


def set_chapters(
    db: Session, user_id: int, anime_id: int, chapters_json: str | None, fetched_at: str | None
) -> None:
    db.execute(
        update(OnlineBinding)
        .where(OnlineBinding.user_id == user_id, OnlineBinding.anime_id == anime_id)
        .values(chapters_json=chapters_json, fetched_at=fetched_at, updated_at=now_iso())
    )


def set_road_index(db: Session, user_id: int, anime_id: int, road_index: int) -> None:
    db.execute(
        update(OnlineBinding)
        .where(OnlineBinding.user_id == user_id, OnlineBinding.anime_id == anime_id)
        .values(road_index=road_index, updated_at=now_iso())
    )


def delete_binding(db: Session, user_id: int, anime_id: int) -> bool:
    result = db.execute(
        delete(OnlineBinding).where(OnlineBinding.user_id == user_id, OnlineBinding.anime_id == anime_id)
    )
    return result.rowcount == 1


def progress_rows(db: Session, user_id: int, rule_id: int, anime_id: int) -> list[OnlineProgress]:
    return list(
        db.scalars(
            select(OnlineProgress).where(
                OnlineProgress.user_id == user_id,
                OnlineProgress.rule_id == rule_id,
                OnlineProgress.anime_id == anime_id,
            )
        )
    )


def progress(
    db: Session, user_id: int, rule_id: int, anime_id: int, episode_key: str
) -> OnlineProgress | None:
    return db.scalar(
        select(OnlineProgress).where(
            OnlineProgress.user_id == user_id,
            OnlineProgress.rule_id == rule_id,
            OnlineProgress.anime_id == anime_id,
            OnlineProgress.episode_key == episode_key,
        )
    )


def save_progress(
    db: Session,
    user_id: int,
    rule_id: int,
    anime_id: int,
    episode_key: str,
    episode_label: str,
    position_ms: int,
    duration_ms: int | None,
    revision: int,
) -> bool:
    now = now_iso()
    if revision == 0:
        stmt = (
            insert(OnlineProgress)
            .values(
                user_id=user_id,
                rule_id=rule_id,
                anime_id=anime_id,
                episode_key=episode_key,
                episode_label=episode_label,
                position_ms=position_ms,
                duration_ms=duration_ms,
                revision=1,
                created_at=now,
                updated_at=now,
            )
            .on_conflict_do_nothing(index_elements=["user_id", "rule_id", "anime_id", "episode_key"])
        )
    else:
        stmt = (
            update(OnlineProgress)
            .where(
                OnlineProgress.user_id == user_id,
                OnlineProgress.rule_id == rule_id,
                OnlineProgress.anime_id == anime_id,
                OnlineProgress.episode_key == episode_key,
                OnlineProgress.revision == revision,
            )
            .values(
                position_ms=position_ms,
                duration_ms=duration_ms,
                revision=revision + 1,
                updated_at=now,
            )
        )
    return db.execute(stmt).rowcount == 1


def delete_progress_for(db: Session, user_id: int, rule_id: int, anime_id: int) -> None:
    db.execute(
        delete(OnlineProgress).where(
            OnlineProgress.user_id == user_id,
            OnlineProgress.rule_id == rule_id,
            OnlineProgress.anime_id == anime_id,
        )
    )
