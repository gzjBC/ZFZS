"""路由公共依赖：当前用户解析（user_id 只能从服务端凭证得出）。

所有需要登录的接口都走 ``get_current_user``，它内部统一委托给
``app.core.gateway``：access 过期时用 refresh 透明续签，业务层无感。
"""

from __future__ import annotations

from fastapi import Depends, Request, Response
from sqlalchemy.orm import Session

from app.core import errors
from app.core.errors import AppError
from app.core.gateway import apply as apply_session
from app.core.gateway import resolve as resolve_session
from app.core.db import get_db
from app.models.entities import User


def _resolve(request: Request, db: Session, response: Response | None = None) -> User | None:
    session = resolve_session(request, db)
    if session is None:
        return None
    if response is not None:
        apply_session(response, session)
    state = request.scope.setdefault("state", {})
    state["user_id"] = session.user.id
    return session.user


def get_current_user(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> User:
    user = _resolve(request, db, response)
    if user is None:
        raise AppError(errors.UNAUTHORIZED, "请先登录")
    return user


def get_optional_user(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> User | None:
    try:
        return _resolve(request, db, response)
    except AppError:
        return None


def client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"