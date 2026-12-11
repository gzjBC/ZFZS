"""更新提醒：API-21 列表 / API-22 未读数 / API-23 单条已读 / API-24 全部已读。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core.db import get_db
from app.core.errors import ok
from app.models.entities import User
from app.services import notifications as notifications_service

router = APIRouter()


@router.get("/notifications")
def list_notifications(
    tab: str = Query(default="all"),
    page: int = Query(default=1),
    page_size: int = Query(default=20),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return ok(
        notifications_service.list_items(
            db, user, tab=tab, page=page, page_size=page_size
        )
    )


@router.get("/notifications/unread-count")
def unread_count(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return ok(notifications_service.unread(db, user))


@router.post("/notifications/read-all")
def read_all(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return ok(notifications_service.mark_all_read(db, user))


@router.patch("/notifications/{notification_id}/read")
def read_one(
    notification_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return ok(notifications_service.mark_read(db, user, notification_id))