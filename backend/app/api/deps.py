"""路由公共依赖：当前用户解析（user_id 只能从服务端凭证得出）。"""

from __future__ import annotations

from fastapi import Depends, Request
from sqlalchemy.orm import Session

from app.core import errors
from app.core.config import settings
from app.core.db import get_db
from app.core.errors import AppError
from app.core.security import decode_token
from app.models.entities import User
from app.repositories import users as users_repo


def _resolve_user(request: Request, db: Session) -> User | None:
    token = request.cookies.get(settings.cookie_name)
    if not token:
        return None
    decoded = decode_token(token)
    if decoded is None:
        return None
    user_id, cred_version = decoded
    user = users_repo.get_by_id(db, user_id)
    if user is None:
        return None
    if int(user.credential_version or 0) != cred_version:
        raise AppError(errors.CREDENTIAL_STALE, "登录状态已失效，请重新登录")
    state = request.scope.setdefault("state", {})
    state["user_id"] = user.id
    return user


def get_current_user(
    request: Request, db: Session = Depends(get_db)
) -> User:
    user = _resolve_user(request, db)
    if user is None:
        raise AppError(errors.UNAUTHORIZED, "请先登录")
    return user


def get_optional_user(
    request: Request, db: Session = Depends(get_db)
) -> User | None:
    try:
        return _resolve_user(request, db)
    except AppError:
        return None


def client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"