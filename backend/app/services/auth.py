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
    issue_access_token,
    verify_password,
)
from app.models.entities import User
from app.repositories import sessions as sessions_repo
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
    # 改密即全下线：credential_version+1 让旧 access 失效，再显式吊销所有 refresh
    sessions_repo.revoke_all_for_user(db, user.id)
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


# ---------------- 会话（双凭证） ----------------
def start_session(
    db: Session,
    user: User,
    *,
    user_agent: str | None = None,
    client_ip: str | None = None,
) -> tuple[str, str]:
    """登录成功后登记会话，返回 (access, refresh) 两个明文凭证。"""
    version = int(user.credential_version or 0)
    _row, refresh = sessions_repo.create(
        db,
        user_id=user.id,
        credential_version=version,
        user_agent=user_agent,
        client_ip=client_ip,
    )
    db.commit()
    return issue_access_token(user.id, version), refresh


def refresh_access(db: Session, user: User) -> str:
    """给仍然有效的 refresh 换一张新的 access（refresh 本身不轮换）。"""
    return issue_access_token(user.id, int(user.credential_version or 0))


def end_session(db: Session, refresh_token: str | None) -> bool:
    """退出登录：只吊销当前设备的 refresh，其他设备不受影响。"""
    if not refresh_token:
        return False
    row = sessions_repo.get_valid(db, refresh_token)
    if row is None:
        return False
    sessions_repo.revoke(db, row)
    db.commit()
    return True


def end_all_sessions(db: Session, user: User) -> int:
    count = sessions_repo.revoke_all_for_user(db, user.id)
    db.commit()
    return count


def session_info(user: User, row) -> dict:
    """给前端看的会话概况：还剩多久、在哪台设备上。"""
    from app.core.security import access_max_age_seconds, refresh_max_age_seconds
    from app.core.timeutil import parse_iso, utc_now

    remaining = 0
    if row is not None:
        expires = parse_iso(row.expires_at)
        if expires is not None:
            remaining = max(0, int((expires - utc_now()).total_seconds()))
    return {
        "user": user_dto(user),
        "access_ttl": access_max_age_seconds(),
        "refresh_ttl": refresh_max_age_seconds(),
        "refresh_remaining": remaining,
        "issued_at": row.issued_at if row is not None else None,
        "user_agent": row.user_agent if row is not None else None,
        "device_count": None,  # 由调用方填
    }