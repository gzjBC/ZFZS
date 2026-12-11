"""个人媒体库的来源、剧集与续播记录。"""

from sqlalchemy import ForeignKey, Integer, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.entities import Base


class MediaSource(Base):
    __tablename__ = "media_sources"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    anime_id: Mapped[int] = mapped_column(ForeignKey("animes.id", ondelete="CASCADE"))
    mikan_id: Mapped[int]
    releases_json: Mapped[str | None] = mapped_column(Text)
    fetched_at: Mapped[str | None] = mapped_column(Text)
    attempted_at: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[str] = mapped_column(Text)


class MediaEpisode(Base):
    __tablename__ = "media_episodes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    anime_id: Mapped[int] = mapped_column(ForeignKey("animes.id", ondelete="CASCADE"))
    episode_no: Mapped[int]
    file_key: Mapped[str] = mapped_column(Text)
    file_size: Mapped[int]
    mtime_ns: Mapped[int]
    created_at: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[str] = mapped_column(Text)


class MediaProgress(Base):
    __tablename__ = "media_progress"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    episode_id: Mapped[int] = mapped_column(ForeignKey("media_episodes.id", ondelete="CASCADE"))
    position_ms: Mapped[int]
    revision: Mapped[int]
    created_at: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[str] = mapped_column(Text)
