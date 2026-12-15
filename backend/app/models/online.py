"""在线看番（M7）：实例级规则、用户绑定与按集续播。"""

from __future__ import annotations

from sqlalchemy import ForeignKey, Integer, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.entities import Base


class OnlineRule(Base):
    __tablename__ = "online_rules"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(Text)
    version: Mapped[str] = mapped_column(Text)
    domain: Mapped[str] = mapped_column(Text)
    config_json: Mapped[str] = mapped_column(Text)
    enabled: Mapped[int] = mapped_column(Integer, default=1)
    last_test_ok: Mapped[int | None] = mapped_column(Integer)
    last_test_at: Mapped[str | None] = mapped_column(Text)
    last_test_message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[str] = mapped_column(Text)


class OnlineBinding(Base):
    __tablename__ = "online_bindings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    anime_id: Mapped[int] = mapped_column(ForeignKey("animes.id", ondelete="CASCADE"))
    rule_id: Mapped[int] = mapped_column(ForeignKey("online_rules.id", ondelete="CASCADE"))
    entry_url: Mapped[str] = mapped_column(Text)
    entry_title: Mapped[str] = mapped_column(Text)
    road_index: Mapped[int] = mapped_column(Integer, default=0)
    chapters_json: Mapped[str | None] = mapped_column(Text)
    fetched_at: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[str] = mapped_column(Text)


class OnlineProgress(Base):
    __tablename__ = "online_progress"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    rule_id: Mapped[int] = mapped_column(ForeignKey("online_rules.id", ondelete="CASCADE"))
    anime_id: Mapped[int] = mapped_column(ForeignKey("animes.id", ondelete="CASCADE"))
    episode_key: Mapped[str] = mapped_column(Text)
    episode_label: Mapped[str] = mapped_column(Text)
    position_ms: Mapped[int] = mapped_column(Integer, default=0)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    revision: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[str] = mapped_column(Text)
