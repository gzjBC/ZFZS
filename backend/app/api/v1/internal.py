"""内部接口：API-32 人工补录番剧 / API-33 手动触发同步。

鉴权：请求头 X-Internal-Token（仅本机脚本使用）。
"""

from __future__ import annotations

import hmac

from fastapi import APIRouter, Depends, Header
from sqlalchemy.orm import Session

from app.core import errors
from app.core.config import settings
from app.core.db import get_db
from app.core.errors import AppError, ok
from app.schemas.requests import AnimeUpsertIn, SyncRunIn
from app.services import sync as sync_service

router = APIRouter()


def verify_internal(x_internal_token: str | None = Header(default=None)) -> None:
    if not settings.internal_token:
        raise AppError(errors.UNAUTHORIZED, "内部接口未启用")
    if not x_internal_token or not hmac.compare_digest(
        x_internal_token, settings.internal_token
    ):
        raise AppError(errors.UNAUTHORIZED, "内部令牌无效")


@router.post("/internal/animes/upsert", dependencies=[Depends(verify_internal)])
def upsert_anime(payload: AnimeUpsertIn, db: Session = Depends(get_db)):
    return ok(
        sync_service.upsert_anime(
            db,
            anime_data=payload.anime,
            tags=payload.tags,
            external_ids=payload.external_ids,
        )
    )


@router.post("/internal/sync/run", dependencies=[Depends(verify_internal)])
def run_sync(payload: SyncRunIn, db: Session = Depends(get_db)):
    return ok(
        sync_service.run_sync(
            db, job_type=payload.job_type, provider=payload.provider
        )
    )