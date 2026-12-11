"""用户设置仓储：缺行时按默认（提醒开启）补建。"""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.core.timeutil import now_iso
from app.models.entities import UserSetting


def get(db: Session, user_id: int) -> UserSetting | None:
    return db.get(UserSetting, user_id)


def get_or_create(db: Session, user_id: int) -> UserSetting:
    row = db.get(UserSetting, user_id)
    if row is not None:
        return row
    ts = now_iso()
    row = UserSetting(user_id=user_id, notify_enabled=1, created_at=ts, updated_at=ts)
    db.add(row)
    db.flush()
    return row


def set_notify(db: Session, user_id: int, enabled: bool) -> UserSetting:
    row = get_or_create(db, user_id)
    row.notify_enabled = 1 if enabled else 0
    row.updated_at = now_iso()
    db.flush()
    return row


def is_notify_enabled(db: Session, user_id: int) -> bool:
    return bool(get_or_create(db, user_id).notify_enabled)