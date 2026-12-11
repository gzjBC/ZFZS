"""首页与发现：API-26 发现页 / API-27 首页聚合。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.deps import get_optional_user
from app.core.db import get_db
from app.core.errors import ok
from app.models.entities import User
from app.services import discover as discover_service
from app.services import home as home_service

router = APIRouter()


@router.get("/discover")
def discover(
    limit: int = Query(default=12),
    user: User | None = Depends(get_optional_user),
    db: Session = Depends(get_db),
):
    return ok(discover_service.page(db, user.id if user else None, limit))


@router.get("/home")
def home(
    user: User | None = Depends(get_optional_user),
    db: Session = Depends(get_db),
):
    return ok(home_service.aggregate(db, user))