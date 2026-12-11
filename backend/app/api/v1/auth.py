"""账号与会话：API-01 注册 / API-02 登录 / API-03 退出 / API-05 改密 / API-06 改邮箱。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy.orm import Session

from app.api.deps import client_ip, get_current_user
from app.core.config import settings
from app.core.db import get_db
from app.core.errors import ok
from app.core.ratelimit import enforce
from app.core.security import cookie_max_age_seconds, issue_token
from app.models.entities import User
from app.schemas.dto import user_dto
from app.schemas.requests import ChangeEmailIn, ChangePasswordIn, LoginIn, RegisterIn
from app.services import auth as auth_service

router = APIRouter()


def _set_auth_cookie(response: Response, user: User) -> None:
    response.set_cookie(
        key=settings.cookie_name,
        value=issue_token(user.id, int(user.credential_version or 0)),
        max_age=cookie_max_age_seconds(),
        httponly=True,
        samesite=settings.cookie_samesite,
        secure=settings.cookie_secure,
        path="/",
    )


def _clear_auth_cookie(response: Response) -> None:
    response.set_cookie(
        key=settings.cookie_name,
        value="",
        max_age=0,
        httponly=True,
        samesite=settings.cookie_samesite,
        secure=settings.cookie_secure,
        path="/",
    )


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
    _set_auth_cookie(response, user)
    return ok({"user": user_dto(user)})


@router.post("/auth/logout")
def logout(response: Response):
    # 幂等：未登录也返回成功；不吊销其他设备
    _clear_auth_cookie(response)
    return ok({})


@router.patch("/me/password")
def change_password(
    payload: ChangePasswordIn,
    response: Response,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    auth_service.change_password(db, user, payload)
    # 改密后 credential_version+1，给当前设备重签 Cookie，其他设备下次请求 401
    _set_auth_cookie(response, user)
    return ok({"reissued": True})


@router.patch("/me/email")
def change_email(
    payload: ChangeEmailIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return ok(auth_service.change_email(db, user, payload))