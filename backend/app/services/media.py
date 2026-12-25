"""个人媒体库的入库、来源缓存和按集续播。"""

from __future__ import annotations

import json
import os
from datetime import timedelta
from pathlib import Path, PurePosixPath
from time import monotonic
from xml.etree.ElementTree import ParseError

import httpx
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core import errors
from app.core.config import settings
from app.core.timeutil import parse_iso, utc_now
from app.models.entities import Anime
from app.models.media import MediaEpisode
from app.providers import mikan, mikan_search
from app.repositories import animes
from app.repositories import media as repo
from app.services import media_files
from app.services.episode_numbers import identify
from app.services.title_match import normalize, similarity


def require_access(user_id: int) -> None:
    if not settings.media_root:
        raise errors.not_found("媒体库不可用")
    if settings.media_view_scope == "all":
        if not settings.media_owner_user_id:
            raise errors.not_found("媒体库不可用")
        return
    if user_id != settings.media_owner_user_id:
        raise errors.not_found("媒体库不可用")


def library_owner_id(user_id: int) -> int:
    """媒体库归属：开放时所有账号共用 owner 的目录和剧集；续播进度仍按查看者保存。"""
    if settings.media_view_scope == "all" and settings.media_owner_user_id:
        return settings.media_owner_user_id
    return user_id


def _anime(db: Session, anime_id: int) -> Anime:
    anime = animes.get(db, anime_id)
    if anime is None:
        raise errors.not_found("番剧不存在")
    return anime


def _root() -> Path:
    root = media_files.library_root()
    if root is None:
        raise errors.invalid("媒体目录不可用，请检查服务配置")
    return root


def _bound_video(root: Path, row: MediaEpisode) -> tuple[Path, os.stat_result] | None:
    located = media_files.resolve_file(root, row.file_key)
    if located is None:
        return None
    path, info = located
    if path.suffix.lower() == ".mp4" and (info.st_size, info.st_mtime_ns) == (row.file_size, row.mtime_ns):
        return located
    return None


def library(db: Session, user_id: int, anime_id: int, progress_user_id: int | None = None) -> dict:
    _anime(db, anime_id)
    root = media_files.library_root()
    progress_user_id = user_id if progress_user_id is None else progress_user_id
    source = repo.source(db, user_id, anime_id)
    items = []
    for row, progress in repo.episodes(db, user_id, anime_id, progress_user_id):
        available = root is not None and _bound_video(root, row) is not None
        items.append(
            {
                "id": row.id,
                "episode_no": row.episode_no,
                "file_name": row.file_key,
                "available": available,
                "subtitle": bool(
                    available and media_files.resolve_file(root, media_files.subtitle_key(row.file_key))
                ),
                "position_ms": progress.position_ms if progress else 0,
                "revision": progress.revision if progress else 0,
            }
        )
    return {
        "mikan_id": source.mikan_id if source else None,
        "directory_ready": root is not None,
        "episodes": items,
    }


def bind_source(db: Session, user_id: int, anime_id: int, value: str) -> dict:
    _anime(db, anime_id)
    try:
        mikan_id = mikan.source_id(value)
    except ValueError as exc:
        raise errors.invalid("请输入蜜柑计划的番剧页、公开 RSS 或番剧编号") from exc
    repo.bind_source(db, user_id, anime_id, mikan_id)
    db.commit()
    return {"mikan_id": mikan_id, "page_url": mikan.page_url(mikan_id)}


def discover_source(db: Session, user_id: int, anime_id: int) -> dict:
    anime = _anime(db, anime_id)
    source = repo.source(db, user_id, anime_id)
    titles = list(dict.fromkeys(name for name in (anime.title_orig, anime.title) if name))
    result = {
        "candidates": [],
        "search_url": mikan.search_url(anime.title),
        "mikan_id": None,
        "page_url": None,
    }
    if source is not None:
        return {
            **result,
            "status": "bound",
            "mikan_id": source.mikan_id,
            "page_url": mikan.page_url(source.mikan_id),
        }

    bangumi_id = animes.bangumi_id(db, anime_id)
    air_month = (anime.broadcast_start_date or "")[:7].replace("-", "")
    db.commit()
    deadline = monotonic() + 25
    try:
        rows = mikan_search.search(titles)
    except httpx.HTTPError:
        return {**result, "status": "unavailable"}
    if not rows:
        return {**result, "status": "not_found"}

    names = {normalize(name) for name in titles} - {""}
    exact = [row for row in rows if normalize(row.title) in names]
    ordered = sorted(rows, key=lambda row: max(similarity(name, row.title) for name in titles), reverse=True)
    verified = mikan_search.verify_candidates(ordered, deadline - monotonic())
    linked = [row for row in verified if bangumi_id and row.bangumi_id == bangumi_id]
    selected = linked[0] if len(linked) == 1 else None
    if not linked and len(exact) == 1 and air_month:
        fallback = next((row for row in verified if row.mikan_id == exact[0].mikan_id), None)
        if fallback and not fallback.bangumi_id and fallback.cover_month == air_month:
            try:
                if normalize(mikan_search.feed_title(fallback.mikan_id)) in names:
                    selected = fallback
            except httpx.HTTPError:
                pass

    if selected:
        repo.bind_source(db, user_id, anime_id, selected.mikan_id, replace=False)
        db.commit()
        source = repo.source(db, user_id, anime_id)
        if source is not None:
            return {
                **result,
                "status": "matched" if source.mikan_id == selected.mikan_id else "bound",
                "mikan_id": source.mikan_id,
                "page_url": mikan.page_url(source.mikan_id),
            }

    return {
        **result,
        "status": "choose",
        "candidates": [
            {"mikan_id": row.mikan_id, "title": row.title, "page_url": mikan.page_url(row.mikan_id)}
            for row in ordered
        ],
    }


def resources(db: Session, user_id: int, anime_id: int) -> dict:
    anime = _anime(db, anime_id)
    source = repo.source(db, user_id, anime_id)
    if source is None:
        return {"status": "unbound", "items": [], "page_url": None, "fetched_at": None}
    attempted = parse_iso(source.attempted_at)
    fresh_for = settings.mikan_cache_seconds if source.fetched_at == source.attempted_at else 60
    if not attempted or utc_now() - attempted >= timedelta(seconds=fresh_for):
        mikan_id = source.mikan_id
        db.commit()
        try:
            data = json.dumps(mikan.fetch_releases(mikan_id), ensure_ascii=False)
        except (httpx.HTTPError, ValueError, ParseError):
            data = None
        repo.cache_source(db, user_id, anime_id, mikan_id, data)
        db.commit()
        source = repo.source(db, user_id, anime_id)

    status = "unavailable"
    if source.fetched_at:
        status = "ready" if source.fetched_at == source.attempted_at else "stale"
    items = json.loads(source.releases_json or "[]")
    for item in items:
        # 旧缓存也使用当前合集规则，包括蜜柑暂时不可用的情况。
        if not item["collection"] and identify(item["title"])[1]:
            item.update(episode_no=None, collection=True)
    return {
        "status": status,
        "items": items,
        "page_url": mikan.page_url(source.mikan_id),
        "rss_url": mikan.feed_url(source.mikan_id),
        "search_url": mikan.search_url(anime.title),
        "fetched_at": source.fetched_at,
    }


def candidates(db: Session, user_id: int, anime_id: int, page: int, page_size: int) -> dict:
    anime = _anime(db, anime_id)
    names = {normalize(anime.title), normalize(anime.title_orig)} - {""}
    root = _root()
    assigned = repo.assigned_files(db, user_id)
    start = (page - 1) * page_size
    items = []
    total = 0
    for key, info in media_files.scan(root):
        total += 1
        if not start <= total - 1 < start + page_size:
            continue
        path = PurePosixPath(key)
        episode_no, collection = identify(path.stem)
        matches_title = any(
            name == normalize(part) or (len(name) >= 3 and name in normalize(part))
            for name in names
            for part in (*path.parts[:-1], path.stem)
        )
        if anime.total_episodes and episode_no and episode_no > anime.total_episodes:
            episode_no = None
        current = assigned.get(key)
        items.append(
            {
                "file_name": key,
                "size_bytes": info.st_size,
                "collection": collection,
                "suggested_anime": anime.title if matches_title else None,
                "suggested_episode": episode_no if matches_title else None,
                "assigned_anime_id": current.anime_id if current else None,
                "assigned_episode": current.episode_no if current else None,
                "candidate_token": media_files.candidate_token(root, user_id, anime_id, key, info),
            }
        )
    return {"items": items, "page": page, "page_size": page_size, "total": total}


def attach(db: Session, user_id: int, anime_id: int, episode_no: int, token: str) -> dict:
    anime = _anime(db, anime_id)
    if anime.total_episodes and episode_no > anime.total_episodes:
        raise errors.invalid(f"该番最多可录入到第 {anime.total_episodes} 集")
    candidate = media_files.checked_candidate(_root(), user_id, anime_id, token)
    if candidate is None:
        raise errors.AppError(errors.CONFLICT, "文件已变化或不可用，请重新扫描", http_status=409)
    key, info = candidate
    try:
        episode_id = repo.attach(db, user_id, anime_id, episode_no, key, info.st_size, info.st_mtime_ns)
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise errors.AppError(errors.CONFLICT, "关联状态已更新，请重新扫描", http_status=409) from exc
    return {"id": episode_id, "episode_no": episode_no}


def _episode(db: Session, user_id: int, episode_id: int) -> MediaEpisode:
    row = repo.episode(db, user_id, episode_id)
    if row is None:
        raise errors.not_found("剧集不存在")
    return row


def locate(
    db: Session, user_id: int, episode_id: int, *, subtitle: bool = False
) -> tuple[Path, os.stat_result]:
    row = _episode(db, user_id, episode_id)
    root = _root()
    video = _bound_video(root, row)
    if video is None:
        raise errors.not_found("视频文件已移动或变化，请重新扫描并关联")
    if not subtitle:
        return video
    located = media_files.resolve_file(root, media_files.subtitle_key(row.file_key))
    if located is None:
        raise errors.not_found("字幕文件不存在")
    return located


def save_progress(
    db: Session,
    user_id: int,
    episode_id: int,
    position: int,
    revision: int,
    progress_user_id: int | None = None,
) -> dict:
    _episode(db, user_id, episode_id)
    progress_user_id = user_id if progress_user_id is None else progress_user_id
    if not repo.save_position(db, progress_user_id, episode_id, position, revision):
        raise errors.AppError(errors.CONFLICT, "续播位置已更新，请重新打开剧集", http_status=409)
    db.commit()
    return {"position_ms": position, "revision": revision + 1}
