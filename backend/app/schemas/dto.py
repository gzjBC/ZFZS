"""DTO 构造：显式字段映射，绝不直接把 ORM 对象扔给客户端（CLAUDE.md §6）。

字段名与 接口文档.md 的 AnimeDTO / TrackDTO / NotificationDTO / StatsDTO 完全一致。
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any, Iterable

from app.models.entities import Anime, Notification, User, UserTrack


def _score(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, Decimal):
        return round(float(value), 1)
    return round(float(value), 1)


_LARGE_COVER_IDS: set[int] | None = None


def scan_large_covers(folder: Path) -> set[int]:
    """扫一个目录，收集 `<数字>.jpg` 形式的 id。抽出来是为了能对临时目录做单测。"""
    ids: set[int] = set()
    if not folder.is_dir():
        return ids
    for item in folder.iterdir():
        if item.suffix.lower() == ".jpg" and item.stem.isdigit():
            ids.add(int(item.stem))
    return ids


def _large_cover_ids() -> set[int]:
    """首页 hero 要铺到 900px 宽，只有少数番位补过高清封面（static/covers/large）。

    目录扫一次缓存在进程内，避免每部番都 stat 文件系统。
    """
    global _LARGE_COVER_IDS
    if _LARGE_COVER_IDS is None:
        folder = Path(__file__).resolve().parents[2] / "static" / "covers" / "large"
        _LARGE_COVER_IDS = scan_large_covers(folder)
    return _LARGE_COVER_IDS


def cover_large_url(anime_id: int) -> str | None:
    """有高清图才给地址；没有就返回 None，让前端直接用普通封面，不再先 404 一次。"""
    return f"/static/covers/large/{anime_id}.jpg" if anime_id in _large_cover_ids() else None


def user_dto(user: User) -> dict[str, Any]:
    return {
        "id": user.id,
        "username": user.username,
        "email": user.email,
        "created_at": user.created_at,
    }


def anime_brief(anime: Anime, tags: Iterable[str] | None = None) -> dict[str, Any]:
    return {
        "id": anime.id,
        "title": anime.title,
        "title_orig": anime.title_orig,
        "cover_url": anime.cover_url,
        "cover_large": cover_large_url(anime.id),
        "format": anime.type,
        "status": anime.status,
        "total_episodes": anime.total_episodes,
        "current_episodes": anime.current_episodes,
        "broadcast_start_date": anime.broadcast_start_date,
        "broadcast_weekday": anime.broadcast_weekday,
        "broadcast_time": anime.broadcast_time,
        "score": _score(anime.score),
        "tags": list(tags or []),
    }


def track_brief(track: UserTrack | None) -> dict[str, Any] | None:
    if track is None:
        return None
    return {
        "id": track.id,
        "status": track.status,
        "watched_episodes": track.watched_episodes,
        "version": track.version,
    }


def track_dto(
    track: UserTrack,
    anime: Anime,
    tags: Iterable[str] | None = None,
) -> dict[str, Any]:
    data = track_brief(track) or {}
    data.update(
        {
            "anime": anime_brief(anime, tags),
            "added_at": track.added_at,
            "started_at": track.started_at,
            "finished_at": track.finished_at,
            "finished_quarter": track.finished_quarter,
            "dropped_at": track.dropped_at,
            "updated_at": track.updated_at,
        }
    )
    return data


def anime_dto(
    anime: Anime,
    tags: Iterable[str] | None = None,
    track: UserTrack | None = None,
    *,
    hot: int = 0,
    with_synopsis: bool = True,
) -> dict[str, Any]:
    data = {
        "id": anime.id,
        "title": anime.title,
        "title_orig": anime.title_orig,
        "cover_url": anime.cover_url,
        "cover_large": cover_large_url(anime.id),
        "format": anime.type,
        "status": anime.status,
        "broadcast_year": anime.broadcast_year,
        "broadcast_start_date": anime.broadcast_start_date,
        "season": anime.season,
        "broadcast_weekday": anime.broadcast_weekday,
        "broadcast_time": anime.broadcast_time,
        "total_episodes": anime.total_episodes,
        "current_episodes": anime.current_episodes,
        "score": _score(anime.score),
        "tags": list(tags or []),
        "is_available": bool(anime.is_available),
        "hot": int(hot or 0),
        "track": track_brief(track),
    }
    if with_synopsis:
        data["synopsis"] = anime.synopsis
    else:
        data["synopsis"] = None
    return data


def anime_detail_dto(
    anime: Anime,
    tags: Iterable[str] | None = None,
    track: UserTrack | None = None,
    track_full: dict[str, Any] | None = None,
    *,
    hot: int = 0,
    data_updated_at: str | None = None,
) -> dict[str, Any]:
    data = anime_dto(anime, tags, track, hot=hot)
    data["synopsis"] = anime.synopsis
    data["is_available"] = bool(anime.is_available)
    data["data_updated_at"] = data_updated_at
    # 详情页需要完整追番记录（含 version 与时间线）
    data["track"] = track_full
    return data


def notification_dto(notification: Notification, anime: Anime | None = None) -> dict[str, Any]:
    return {
        "id": notification.id,
        "type": "episode_update",
        "anime_id": notification.anime_id,
        "anime_title": anime.title if anime is not None else "",
        "anime_cover": anime.cover_url if anime is not None else None,
        "episode_no": notification.episode_no,
        "is_read": bool(notification.is_read),
        "created_at": notification.created_at,
        "read_at": notification.read_at,
    }


def home_track_dto(track: UserTrack, anime: Anime) -> dict[str, Any]:
    """首页「继续追番」扁平结构（接口文档 API-27 HomeTrackDTO）。"""
    next_episode = None
    if anime.status == "airing":
        next_episode = (anime.current_episodes or 0) + 1
    return {
        "user_anime_id": track.id,
        "anime_id": anime.id,
        "title": anime.title,
        "cover": anime.cover_url,
        "watched_episodes": track.watched_episodes,
        "total_episodes": anime.total_episodes,
        "version": track.version,
        "next_episode": next_episode,
        "current_episodes": anime.current_episodes,
        "status": anime.status,
        "track_status": track.status,
        "broadcast_weekday": anime.broadcast_weekday,
        "broadcast_time": anime.broadcast_time,
        "episode_updated_at": anime.last_episode_change_at,
    }
