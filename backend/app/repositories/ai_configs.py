"""用户 AI 配置仓储：每人一行，Key 存密文。"""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.core import crypto
from app.core.timeutil import now_iso
from app.models.entities import UserAiConfig


def get(db: Session, user_id: int) -> UserAiConfig | None:
    return db.get(UserAiConfig, user_id)


def save(
    db: Session,
    user_id: int,
    *,
    provider: str,
    base_url: str,
    model: str,
    api_key: str | None,
) -> UserAiConfig:
    """api_key 传 None 表示「保持原样」；传空串表示「清空」。"""
    row = db.get(UserAiConfig, user_id)
    ts = now_iso()
    if row is None:
        row = UserAiConfig(
            user_id=user_id,
            provider=provider,
            base_url=base_url,
            model=model,
            api_key_enc="",
            created_at=ts,
            updated_at=ts,
        )
        db.add(row)
    row.provider = provider
    row.base_url = base_url
    row.model = model
    if api_key is not None:
        row.api_key_enc = crypto.encrypt(api_key) if api_key else ""
    row.updated_at = ts
    db.flush()
    return row


def delete(db: Session, user_id: int) -> bool:
    row = db.get(UserAiConfig, user_id)
    if row is None:
        return False
    db.delete(row)
    db.flush()
    return True