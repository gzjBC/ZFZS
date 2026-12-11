"""本周追番日历：API-25。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core.db import get_db
from app.core.errors import ok
from app.models.entities import User
from app.services import calendar as calendar_service

router = APIRouter()


@router.get("/calendar")
def week_calendar(
    week_start: str | None = Query(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return ok(calendar_service.week(db, user, week_start))