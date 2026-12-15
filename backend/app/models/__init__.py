"""模型包。"""

from app.models.entities import (
    ALL_MODELS,
    AiGeneration,
    Anime,
    AnimeExternalId,
    AnimeTag,
    Base,
    Notification,
    SyncJob,
    Tag,
    TrackLog,
    User,
    UserSetting,
    UserTrack,
    WeeklyHotSnapshot,
)
from app.models.online import OnlineBinding, OnlineProgress, OnlineRule

__all__ = [
    "ALL_MODELS",
    "AiGeneration",
    "Anime",
    "AnimeExternalId",
    "AnimeTag",
    "Base",
    "Notification",
    "OnlineBinding",
    "OnlineProgress",
    "OnlineRule",
    "SyncJob",
    "Tag",
    "TrackLog",
    "User",
    "UserSetting",
    "UserTrack",
    "WeeklyHotSnapshot",
]