"""AI 能力（P1，默认关闭）：API-28 简介摘要 / API-29 推荐理由 / API-30 对话式找番。

未启用时统一返回 2100，body 带 {"enabled": false}，前端隐藏入口。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, get_optional_user
from app.core import errors
from app.core.config import settings
from app.core.db import get_db
from app.core.errors import AppError, ok
from app.core.ratelimit import enforce
from app.models.entities import User
from app.schemas.requests import AiReasonIn, AiSearchIn, AiSummaryIn, AiTasteIn
from app.services import ai_client

router = APIRouter()


def _limit(db: Session, user: User | None) -> None:
    """只要这个用户名下（或全局）有可用模型配置，就走频控，防刷别人的额度。"""
    if ai_client.is_enabled(db, user):
        enforce(f"ai:{user.id if user else 'anon'}", settings.ai_rate_limit)


@router.post("/ai/synopsis-summary")
def synopsis_summary(
    payload: AiSummaryIn,
    user: User | None = Depends(get_optional_user),
    db: Session = Depends(get_db),
):
    _limit(db, user)
    data = ai_client.synopsis_summary(
        db,
        anime_id=payload.anime_id,
        force=payload.force,
        user=user,
        user_id=user.id if user else None,
    )
    return ok(data)


@router.post("/ai/recommend-reason")
def recommend_reason(
    payload: AiReasonIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _limit(db, user)
    data = ai_client.recommend_reason(
        db, user, anime_id=payload.anime_id, seed_track_id=payload.seed_track_id
    )
    return ok(data)


@router.post("/ai/taste")
def taste_recommend(
    payload: AiTasteIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """口味画像 + 整批推荐：读取本人追番记录，归纳偏好后推荐没追过的番。"""
    _limit(db, user)
    data = ai_client.taste_recommend(
        db, user, limit=payload.limit, page=payload.page, force=payload.force
    )
    return ok(data)


@router.post("/ai/search")
def ai_search(
    payload: AiSearchIn,
    user: User | None = Depends(get_optional_user),
    db: Session = Depends(get_db),
):
    _limit(db, user)
    data = ai_client.chat_search(
        db,
        query=payload.query,
        page=payload.page,
        page_size=payload.page_size,
        user=user,
        user_id=user.id if user else None,
    )
    if data.get("code") == errors.AI_UNPARSABLE:
        # 模型输出不可解析 → 2003 + fallback=true，前端退回普通关键词搜索
        data.pop("code", None)
        raise AppError(
            errors.AI_UNPARSABLE, "AI 结果无法解析，已退回关键词搜索", data=data
        )
    data.pop("code", None)
    return ok(data)