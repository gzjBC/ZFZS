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

__all__ = [
    "ALL_MODELS",
    "AiGeneration",
    "Anime",
    "AnimeExternalId",
    "AnimeTag",
    "Base",
    "Notification",
    "SyncJob",
    "Tag",
    "TrackLog",
    "User",
    "UserSetting",
    "UserTrack",
    "WeeklyHotSnapshot",
]