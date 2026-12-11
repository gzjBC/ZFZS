"""统一鉴权网关：所有「需要登录」的接口只从这里拿当前用户。

为什么单独一层：
- 以前每个接口只认一个 7 天 cookie，过期就得重新输账号密码；
- 现在统一在这里做「access 过期 → 用 refresh 透明续签」，业务接口完全无感。

凭证来源（按顺序尝试）：
1. Cookie ``zf_at`` / ``zf_rt``（同源托管时的主路径，HttpOnly 最安全）
2. ``Authorization: Bearer <access>``（前端跨端口 / file:// 打开时用）
3. 兼容老的 ``zf_token``（单 token，7 天，升级前的 cookie 自然过渡后失效）

refresh 不轮换、按 7 天绝对过期：轮换在并发请求下容易互相作废（两个请求同时过期，
后到的那次会拿着已作废的 token 失败）。吊销靠「退出登录」和「改密」，够用且不会误伤。
"""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import Request, Response
from sqlalchemy.orm import Session as OrmSession

from app.core import errors
from app.core.config import settings
from app.core.errors import AppError
from app.core.security import (
    access_max_age_seconds,
    decode_access_token,
    issue_access_token,
    refresh_max_age_seconds,
)
from app.models.entities import User
from app.repositories import sessions as sessions_repo
from app.repositories import users as users_repo


@dataclass
class Session:
    """一次已鉴权的请求上下文；rotated_access 非空时需要写回 Cookie。"""

    user: User
    rotated_access: str | None = None


def _bearer(request: Request) -> str:
    raw = request.headers.get("authorization") or ""
    if raw.lower().startswith("bearer "):
        return raw[7:].strip()
    return ""


def _read_access(request: Request) -> str:
    return (
        request.cookies.get(settings.access_cookie_name)
        or _bearer(request)
        or request.cookies.get(settings.cookie_name)  # 老单 token 兼容
        or ""
    )


def _read_refresh(request: Request) -> str:
    return (
        request.cookies.get(settings.refresh_cookie_name)
        or request.headers.get("x-refresh-token")
        or ""
    )


def _load_user(db: OrmSession, user_id: int, cred_version: int) -> User | None:
    user = users_repo.get_by_id(db, user_id)
    if user is None:
        return None
    if int(user.credential_version or 0) != cred_version:
        # 改过密码：旧凭证一律作废，明确告知前端去重新登录
        raise AppError(errors.CREDENTIAL_STALE, "登录状态已失效，请重新登录")
    return user


def resolve(request: Request, db: OrmSession) -> Session | None:
    """返回会话或 None；凭证过期但 refresh 有效时自动续签 access。"""
    access = _read_access(request)
    decoded = decode_access_token(access)
    if decoded is not None:
        user = _load_user(db, *decoded)
        return Session(user=user) if user else None

    refresh = _read_refresh(request)
    if not refresh:
        return None
    row = sessions_repo.get_valid(db, refresh)
    if row is None:
        return None
    user = _load_user(db, row.user_id, row.credential_version)
    if user is None:
        return None
    sessions_repo.touch(db, row)
    db.commit()
    return Session(user=user, rotated_access=issue_access_token(user.id, int(user.credential_version or 0)))


def apply(response: Response, session: Session) -> None:
    """把网关续签出来的新 access 写回浏览器（业务代码不用管）。"""
    if not session.rotated_access:
        return
    response.set_cookie(
        key=settings.access_cookie_name,
        value=session.rotated_access,
        max_age=access_max_age_seconds(),
        httponly=True,
        samesite=settings.cookie_samesite,
        secure=settings.cookie_secure,
        path="/",
    )


# ---------------- 写 Cookie 的公共动作（登录 / 续签 / 退出共用） ----------------
def set_access_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        key=settings.access_cookie_name,
        value=token,
        max_age=access_max_age_seconds(),
        httponly=True,
        samesite=settings.cookie_samesite,
        secure=settings.cookie_secure,
        path="/",
    )


def set_refresh_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        key=settings.refresh_cookie_name,
        value=token,
        max_age=refresh_max_age_seconds(),
        httponly=True,
        samesite=settings.cookie_samesite,
        secure=settings.cookie_secure,
        path="/",
    )


def clear_auth_cookies(response: Response) -> None:
    for name in (settings.access_cookie_name, settings.refresh_cookie_name, settings.cookie_name):
        response.set_cookie(
            key=name,
            value="",
            max_age=0,
            httponly=True,
            samesite=settings.cookie_samesite,
            secure=settings.cookie_secure,
            path="/",
        )