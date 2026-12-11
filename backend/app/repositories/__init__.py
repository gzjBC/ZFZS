"""仓储层：只做数据访问，不含业务规则。"""

from app.repositories import ai, animes, notifications, settings, snapshots, tracks, users

__all__ = ["ai", "animes", "notifications", "settings", "snapshots", "tracks", "users"]