"""会话仓储：refresh token 的登记、查找、轮换与吊销。

只存 sha256，明文不落库；所有写操作自己 flush、由 service 统一 commit。
"""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.security import hash_refresh_token, new_refresh_token
from app.core.timeutil import now_iso, parse_iso, utc_now
from app.models.entities import AuthSession


def create(
    db: Session,
    *,
    user_id: int,
    credential_version: int,
    user_agent: str | None = None,
    client_ip: str | None = None,
) -> tuple[AuthSession, str]:
    """登记一次登录，返回 (记录, 明文 refresh token)。"""
    token = new_refresh_token()
    now = utc_now()
    row = AuthSession(
        user_id=user_id,
        token_hash=hash_refresh_token(token),
        credential_version=credential_version,
        user_agent=(user_agent or "")[:400] or None,
        client_ip=(client_ip or "")[:64] or None,
        issued_at=now_iso(),
        expires_at=_iso(now + timedelta(seconds=settings.refresh_token_seconds)),
    )
    db.add(row)
    db.flush()
    return row, token


def _iso(dt) -> str:
    from app.core.timeutil import to_iso

    return to_iso(dt)


def get_valid(db: Session, token: str) -> AuthSession | None:
    """按明文 token 找到未吊销、未过期的会话；过期的不返回。"""
    if not token:
        return None
    row = db.scalar(
        select(AuthSession).where(AuthSession.token_hash == hash_refresh_token(token))
    )
    if row is None or row.revoked_at:
        return None
    expires = parse_iso(row.expires_at)
    if expires is not None and expires <= utc_now():
        return None
    return row


def touch(db: Session, row: AuthSession) -> None:
    row.last_used_at = now_iso()
    db.flush()


def revoke(db: Session, row: AuthSession) -> None:
    if row.revoked_at:
        return
    row.revoked_at = now_iso()
    db.flush()


def revoke_by_id(db: Session, session_id: int) -> None:
    db.execute(
        update(AuthSession)
        .where(AuthSession.id == session_id, AuthSession.revoked_at.is_(None))
        .values(revoked_at=now_iso())
    )
    db.flush()


def revoke_all_for_user(db: Session, user_id: int) -> int:
    """改密 / 强制下线时调用，返回受影响行数。"""
    result = db.execute(
        update(AuthSession)
        .where(AuthSession.user_id == user_id, AuthSession.revoked_at.is_(None))
        .values(revoked_at=now_iso())
    )
    db.flush()
    return result.rowcount or 0


def delete_expired(db: Session, before_iso: str) -> int:
    result = db.execute(delete(AuthSession).where(AuthSession.expires_at < before_iso))
    db.flush()
    return result.rowcount or 0


def list_active(db: Session, user_id: int) -> list[AuthSession]:
    return list(
        db.scalars(
            select(AuthSession)
            .where(AuthSession.user_id == user_id, AuthSession.revoked_at.is_(None))
            .order_by(AuthSession.id.desc())
        )
    )