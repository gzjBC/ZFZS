"""个人中心：API-04 资料 / API-09 统计 / API-07-08 设置。"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core.db import get_db
from app.core.errors import ok
from app.models.entities import User
from app.schemas.requests import SettingsPatchIn
from app.services import me as me_service

router = APIRouter()


@router.get("/me")
def get_me(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return ok(me_service.profile(db, user))


@router.get("/me/stats")
def get_stats(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return ok(me_service.stats(db, user))


@router.get("/me/settings")
def get_settings(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return ok(me_service.get_settings(db, user.id))


@router.patch("/me/settings")
def patch_settings(
    payload: SettingsPatchIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return ok(me_service.update_settings(db, user.id, payload))