"""番剧库：API-10 新番页 / API-11 季度列表 / API-12 全部番剧 / API-13 详情 / API-14 筛选项。

注意固定路径必须注册在 /animes/{anime_id} 之前。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.deps import get_optional_user
from app.core.db import get_db
from app.core.errors import ok
from app.models.entities import User
from app.services import catalog

router = APIRouter()


@router.get("/animes/seasons")
def list_seasons(db: Session = Depends(get_db)):
    return ok(catalog.seasons(db))


@router.get("/animes/season")
def season_page(
    season: str | None = Query(default=None),
    page: int = Query(default=1),
    page_size: int = Query(default=20),
    user: User | None = Depends(get_optional_user),
    db: Session = Depends(get_db),
):
    return ok(
        catalog.season_page(
            db,
            season=season,
            page=page,
            page_size=page_size,
            user_id=user.id if user else None,
        )
    )


@router.get("/animes/filters")
def filters(db: Session = Depends(get_db)):
    return ok(catalog.filters(db))


@router.get("/animes")
def list_animes(
    q: str | None = Query(default=None),
    type: str | None = Query(default=None),  # 标签名多选，逗号分隔
    tag: str | None = Query(default=None),
    year: int | None = Query(default=None),
    status: str | None = Query(default=None),
    format: str | None = Query(default=None),  # 作品形态多选：tv,movie,ova
    sort: str | None = Query(default=None),
    page: int = Query(default=1),
    page_size: int = Query(default=20),
    user: User | None = Depends(get_optional_user),
    db: Session = Depends(get_db),
):
    return ok(
        catalog.list_animes(
            db,
            q=q,
            type_=type,
            tag=tag,
            year=year,
            status=status,
            formats=format,
            sort=sort,
            page=page,
            page_size=page_size,
            user_id=user.id if user else None,
        )
    )


@router.get("/animes/{anime_id}")
def anime_detail(
    anime_id: int,
    user: User | None = Depends(get_optional_user),
    db: Session = Depends(get_db),
):
    return ok(catalog.detail(db, anime_id, user_id=user.id if user else None))