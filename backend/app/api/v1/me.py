"""个人中心：API-04 资料 / API-09 统计 / API-07-08 设置。"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core.db import get_db
from app.core.errors import ok
from app.models.entities import User
from app.schemas.requests import AiConfigIn, AiConfigTestIn, SettingsPatchIn
from app.services import ai_config as ai_config_service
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


# ---------------------------------------------------------------- 自带模型 Key
@router.get("/me/ai-config")
def get_ai_config(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """返回可选服务商预设 + 当前配置（Key 只回脱敏串）。"""
    return ok(ai_config_service.overview(db, user))


@router.put("/me/ai-config")
def put_ai_config(
    payload: AiConfigIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return ok(
        ai_config_service.save(
            db,
            user,
            provider=payload.provider,
            base_url=payload.base_url,
            model=payload.model,
            api_key=payload.api_key,
            clear_key=payload.clear_key,
        )
    )


@router.post("/me/ai-config/test")
def test_ai_config(
    payload: AiConfigTestIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """用「当前输入 + 已存 Key」发一次真实请求，验证能不能通。"""
    return ok(
        ai_config_service.test(
            db,
            user,
            provider=payload.provider,
            base_url=payload.base_url,
            model=payload.model,
            api_key=payload.api_key,
        )
    )