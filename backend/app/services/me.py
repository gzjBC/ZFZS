"""个人中心：资料、统计、设置。"""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.models.entities import User
from app.repositories import settings as settings_repo
from app.repositories import tracks as tracks_repo
from app.schemas.dto import user_dto
from app.schemas.requests import SettingsPatchIn


def profile(db: Session, user: User) -> dict:
    return {"user": user_dto(user), "stats": tracks_repo.stats(db, user.id)}


def stats(db: Session, user: User) -> dict:
    return tracks_repo.stats(db, user.id)


def get_settings(db: Session, user_id: int) -> dict:
    row = settings_repo.get_or_create(db, user_id)
    db.commit()
    return {"notify_enabled": bool(row.notify_enabled)}


def update_settings(db: Session, user_id: int, payload: SettingsPatchIn) -> dict:
    row = settings_repo.get_or_create(db, user_id)
    if payload.notify_enabled is not None:
        row.notify_enabled = 1 if payload.notify_enabled else 0
    db.commit()
    return {"notify_enabled": bool(row.notify_enabled)}