"""用户仓储：所有查询按 id / 唯一键，写入集中在此。"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.timeutil import now_iso
from app.models.entities import User


def get_by_id(db: Session, user_id: int) -> User | None:
    return db.get(User, user_id)


def get_by_username(db: Session, username_norm: str) -> User | None:
    return db.scalar(select(User).where(User.username_norm == username_norm))


def get_by_email(db: Session, email_norm: str) -> User | None:
    return db.scalar(select(User).where(User.email_norm == email_norm))


def create(
    db: Session,
    *,
    username: str,
    email: str,
    password_hash: str,
) -> User:
    ts = now_iso()
    user = User(
        username=username,
        username_norm=username.lower(),
        email=email,
        email_norm=email.lower(),
        password_hash=password_hash,
        credential_version=0,
        created_at=ts,
        updated_at=ts,
    )
    db.add(user)
    db.flush()
    return user


def update_password(db: Session, user: User, password_hash: str) -> None:
    user.password_hash = password_hash
    user.credential_version = (user.credential_version or 0) + 1
    user.updated_at = now_iso()
    db.flush()


def update_email(db: Session, user: User, email: str) -> None:
    user.email = email
    user.email_norm = email.lower()
    user.updated_at = now_iso()
    db.flush()


def touch_login(db: Session, user: User) -> None:
    ts = now_iso()
    user.last_login_at = ts
    user.updated_at = ts
    db.flush()