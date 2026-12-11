"""账号与会话业务：注册 / 登录 / 改密 / 改邮箱。

校验顺序严格按 接口文档 API-01：去空格 → 判空 → 判格式 → 判一致 → 判唯一。
"""

from __future__ import annotations

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core import errors
from app.core.errors import AppError
from app.core.security import (
    check_email_format,
    check_password_format,
    check_username_format,
    hash_password,
    verify_password,
)
from app.models.entities import User
from app.repositories import settings as settings_repo
from app.repositories import users as users_repo
from app.schemas.requests import ChangeEmailIn, ChangePasswordIn, LoginIn, RegisterIn
from app.schemas.dto import user_dto

# 用于「账号不存在」时也消耗一次 bcrypt，避免通过响应耗时判断账号是否存在
_DUMMY_HASH = "$2b$12$C6UzMDM.H6dfI/f/IKcEe.WF1V5bqH0ZQ1l5x1p7oQ0k8G0m4s0k2"


def register(db: Session, payload: RegisterIn) -> dict:
    username = (payload.username or "").strip()
    email = (payload.email or "").strip()
    password = payload.password or ""
    confirm = payload.password_confirm

    # 1) 判空
    if not username:
        raise errors.invalid("请输入用户名")
    if not email:
        raise errors.invalid("请输入邮箱")
    if not password:
        raise errors.invalid("请输入密码")

    # 2) 判格式
    msg = check_username_format(username)
    if msg:
        raise errors.invalid(msg)
    msg = check_email_format(email)
    if msg:
        raise errors.invalid(msg)
    msg = check_password_format(password)
    if msg:
        raise errors.invalid(msg)

    # 3) 判一致
    if confirm is not None and confirm != password:
        raise errors.invalid("两次输入的密码不一致")

    # 4) 判唯一
    if users_repo.get_by_username(db, username.lower()) is not None:
        raise AppError(errors.USERNAME_TAKEN, "用户名已存在")
    if users_repo.get_by_email(db, email.lower()) is not None:
        raise AppError(errors.EMAIL_TAKEN, "邮箱已被注册")

    try:
        user = users_repo.create(
            db, username=username, email=email, password_hash=hash_password(password)
        )
        settings_repo.get_or_create(db, user.id)  # 默认 notify_enabled=1
        db.commit()
    except IntegrityError as exc:  # 并发注册兜底
        db.rollback()
        raise AppError(errors.USERNAME_TAKEN, "用户名或邮箱已被注册") from exc

    return {"user_id": user.id, "username": user.username}


def login(db: Session, payload: LoginIn) -> User:
    username = (payload.username or "").strip()
    password = payload.password or ""
    if not username or not password:
        raise errors.invalid("请输入用户名和密码")

    user = users_repo.get_by_username(db, username.lower())
    if user is None:
        verify_password(password, _DUMMY_HASH)  # 耗时对齐
        raise AppError(errors.BAD_CREDENTIALS, "用户名或密码错误")
    if not verify_password(password, user.password_hash):
        raise AppError(errors.BAD_CREDENTIALS, "用户名或密码错误")

    users_repo.touch_login(db, user)
    db.commit()
    return user


def change_password(db: Session, user: User, payload: ChangePasswordIn) -> None:
    current = payload.current_password or ""
    new = payload.new_password or ""
    confirm = payload.new_password_confirm

    if not current:
        raise errors.invalid("请输入当前密码")
    if not verify_password(current, user.password_hash):
        raise AppError(errors.CURRENT_PASSWORD_WRONG, "当前密码不正确")
    msg = check_password_format(new)
    if msg:
        raise errors.invalid(msg)
    if new == current:
        raise AppError(errors.SAME_PASSWORD, "新密码不能与当前密码相同")
    if confirm is not None and confirm != new:
        raise errors.invalid("两次输入的新密码不一致")

    users_repo.update_password(db, user, hash_password(new))
    db.commit()


def change_email(db: Session, user: User, payload: ChangeEmailIn) -> dict:
    current = payload.current_password or ""
    email = (payload.email or "").strip()

    if not current:
        raise errors.invalid("请输入当前密码")
    if not verify_password(current, user.password_hash):
        raise AppError(errors.CURRENT_PASSWORD_WRONG, "当前密码不正确")
    msg = check_email_format(email)
    if msg:
        raise errors.invalid(msg)

    if email.lower() == (user.email_norm or ""):
        return {"email": user.email}  # 与当前邮箱相同视为成功

    occupied = users_repo.get_by_email(db, email.lower())
    if occupied is not None and occupied.id != user.id:
        raise AppError(errors.EMAIL_TAKEN, "邮箱已被注册")

    users_repo.update_email(db, user, email)
    db.commit()
    return {"email": email}


def me_payload(db: Session, user: User, stats: dict) -> dict:
    return {"user": user_dto(user), "stats": stats}