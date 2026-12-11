"""账号与会话：注册 / 登录 / 续签 / 退出 / 会话信息 / 改密 / 改邮箱。

双凭证：登录同时下发
  * ``zf_at``（access，默认 30 分钟）
  * ``zf_rt``（refresh，默认 7 天）
access 过期后网关会用 refresh 自动续签，用户 7 天内不必重新输密码。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy.orm import Session

from app.api.deps import client_ip, get_current_user
from app.core import errors
from app.core.config import settings
from app.core.db import get_db
from app.core.errors import AppError, ok
from app.core.gateway import clear_auth_cookies, set_access_cookie, set_refresh_cookie
from app.core.ratelimit import enforce
from app.core.security import access_max_age_seconds
from app.models.entities import User
from app.repositories import sessions as sessions_repo
from app.schemas.dto import user_dto
from app.schemas.requests import ChangeEmailIn, ChangePasswordIn, LoginIn, RegisterIn
from app.services import auth as auth_service

router = APIRouter()


def _issue_session(response: Response, access: str, refresh: str) -> None:
    set_access_cookie(response, access)
    set_refresh_cookie(response, refresh)
    # 老单 token 在升级后还留在浏览器里，登录成功时顺手清掉，避免两套凭证混用
    if settings.cookie_name not in (settings.access_cookie_name, settings.refresh_cookie_name):
        response.delete_cookie(settings.cookie_name, path="/")


@router.post("/auth/register")
def register(
    payload: RegisterIn,
    request: Request,
    db: Session = Depends(get_db),
):
    enforce(f"register:{client_ip(request)}", settings.register_rate_limit)
    return ok(auth_service.register(db, payload))


@router.post("/auth/login")
def login(
    payload: LoginIn,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    enforce(f"login:{client_ip(request)}", settings.login_rate_limit)
    user = auth_service.login(db, payload)
    access, refresh = auth_service.start_session(
        db,
        user,
        user_agent=request.headers.get("user-agent"),
        client_ip=client_ip(request),
    )
    _issue_session(response, access, refresh)
    return ok(
        {
            "user": user_dto(user),
            "access_expires_in": access_max_age_seconds(),
        }
    )


@router.post("/auth/refresh")
def refresh_session(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    """用 refresh 换一张新 access。refresh 过期 / 已吊销 / 改过密码一律 1100。

    refresh 从 Cookie ``zf_rt`` 或请求头 ``X-Refresh-Token`` 取（跨端口、file:// 打开时用后者）。
    """
    from app.core.gateway import resolve as resolve_session

    session = resolve_session(request, db)
    if session is not None:
        if session.rotated_access:
            set_access_cookie(response, session.rotated_access)
        return ok({"access_expires_in": access_max_age_seconds(), "reused": True})

    token = request.cookies.get(settings.refresh_cookie_name) or request.headers.get(
        "x-refresh-token", ""
    )
    row = sessions_repo.get_valid(db, token)
    if row is None:
        raise AppError(errors.UNAUTHORIZED, "登录已过期，请重新登录")
    user = db.get(User, row.user_id)
    if user is None or int(user.credential_version or 0) != row.credential_version:
        raise AppError(errors.CREDENTIAL_STALE, "登录状态已失效，请重新登录")
    sessions_repo.touch(db, row)
    db.commit()
    set_access_cookie(response, auth_service.refresh_access(db, user))
    return ok({"access_expires_in": access_max_age_seconds()})


@router.get("/auth/session")
def session_status(
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """当前登录还剩多久、来自哪台设备，供个人中心展示。"""
    token = request.cookies.get(settings.refresh_cookie_name) or request.headers.get(
        "x-refresh-token", ""
    )
    row = sessions_repo.get_valid(db, token) if token else None
    data = auth_service.session_info(user, row)
    data["device_count"] = len(sessions_repo.list_active(db, user.id))
    return ok(data)


@router.post("/auth/logout")
def logout(request: Request, response: Response, db: Session = Depends(get_db)):
    # 幂等：未登录也返回成功；只吊销当前设备，不动其他设备
    token = request.cookies.get(settings.refresh_cookie_name) or request.headers.get(
        "x-refresh-token", ""
    )
    auth_service.end_session(db, token)
    clear_auth_cookies(response)
    return ok({})


@router.post("/auth/logout-all")
def logout_all(
    response: Response,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """所有设备下线（改密也会触发同样的效果，这里给用户一个手动入口）。"""
    count = auth_service.end_all_sessions(db, user)
    clear_auth_cookies(response)
    return ok({"revoked": count})


@router.patch("/me/password")
def change_password(
    payload: ChangePasswordIn,
    request: Request,
    response: Response,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    auth_service.change_password(db, user, payload)
    # 改密后 credential_version+1，其他设备下次请求即 401；
    # 当前设备重新发一套双凭证，避免用户改完密码自己被踢下线。
    access, refresh = auth_service.start_session(
        db,
        user,
        user_agent=request.headers.get("user-agent"),
        client_ip=client_ip(request),
    )
    _issue_session(response, access, refresh)
    return ok({"reissued": True})


@router.patch("/me/email")
def change_email(
    payload: ChangeEmailIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return ok(auth_service.change_email(db, user, payload))