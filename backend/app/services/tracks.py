"""追番业务：加入 / 列表 / 已看完 / 单条 / 更新（唯一写入口）/ 永久删除。

状态机与集数规则严格对齐 接口文档 API-15 ~ API-20 与 REQ-ANI-02 F3/F4/F5。
"""

from __future__ import annotations

import re
from typing import Any

from sqlalchemy.orm import Session

from app.core import errors
from app.core.errors import AppError
from app.core.timeutil import now_iso, quarter_label, quarter_of_date
from app.models.entities import User, UserTrack
from app.repositories import animes as animes_repo
from app.repositories import notifications as notifications_repo
from app.repositories import tracks as tracks_repo
from app.schemas.dto import track_dto
from app.schemas.requests import TrackCreateIn, TrackPatchIn

STATUSES = {"wanted", "watching", "completed", "dropped"}
LIST_STATUSES = {"all", "wanted", "watching", "dropped"}

# 合法状态迁移（同态重复调用按幂等处理，不在此表内也会放行）
LEGAL_TRANSITIONS: dict[str, set[str]] = {
    # wanted → completed：剧场版/短篇常被"先加追番、再看"地补记，允许一步到位
    "wanted": {"watching", "completed", "dropped"},
    "watching": {"wanted", "completed", "dropped"},
    "completed": {"watching"},
    "dropped": {"wanted", "watching"},
}

_INT_RE = re.compile(r"^\d+$")


def _parse_int(raw: Any, label: str) -> int:
    if raw is None or (isinstance(raw, str) and raw.strip() == ""):
        raise errors.invalid(f"缺少{label}")
    if isinstance(raw, bool):
        raise errors.invalid(f"{label}不合法")
    if isinstance(raw, int):
        return raw
    if isinstance(raw, float):
        if raw != int(raw):
            raise errors.invalid(f"{label}不合法")
        return int(raw)
    if isinstance(raw, str):
        text = raw.strip()
        if not re.fullmatch(r"-?\d+", text):
            raise errors.invalid(f"{label}不合法")
        return int(text)
    raise errors.invalid(f"{label}不合法")


def _parse_episodes(raw: Any) -> int | None:
    """解析目标集数：必须是 0 或正整数；小数/非数字/负数给 1001「请输入正确的集数」。"""
    if raw is None or (isinstance(raw, str) and raw.strip() == ""):
        return None
    if isinstance(raw, bool):
        raise errors.invalid("请输入正确的集数")
    if isinstance(raw, int):
        value = raw
    elif isinstance(raw, float):
        if raw != int(raw):
            raise errors.invalid("请输入正确的集数")
        value = int(raw)
    elif isinstance(raw, str):
        text = raw.strip()
        if not _INT_RE.match(text):
            raise errors.invalid("请输入正确的集数")
        value = int(text)
    else:
        raise errors.invalid("请输入正确的集数")
    if value < 0:
        raise errors.invalid("请输入正确的集数")
    return value


def _require(db: Session, user: User, track_id: int) -> UserTrack:
    track = tracks_repo.get(db, user.id, track_id)
    if track is None:
        raise errors.not_found("追番记录不存在")
    return track


def _tags_of(db: Session, anime_id: int) -> list[str]:
    return animes_repo.tags_map(db, [anime_id]).get(anime_id, [])


def add(db: Session, user: User, payload: TrackCreateIn) -> dict:
    if payload.anime_id is None:
        raise errors.invalid("请选择番剧")
    anime_id = _parse_int(payload.anime_id, "番剧 ID")

    anime = animes_repo.get(db, anime_id)
    if anime is None or not anime.is_available:
        raise errors.not_found("番剧不存在或已下架")

    status = (payload.status or "wanted").strip() or "wanted"
    if status not in {"wanted", "watching"}:
        raise errors.invalid("加入追番的状态只能是 wanted 或 watching")

    target = _parse_episodes(payload.watched_episodes)
    if status == "wanted":
        if target not in (None, 0):
            raise errors.invalid("想看的记录集数必须为 0")
        target = 0
    else:  # watching
        if target is None or target < 1:
            target = 1

    if anime.total_episodes and target > anime.total_episodes:
        raise AppError(
            errors.EPISODE_OUT_OF_RANGE, f"最多只能记录到第 {anime.total_episodes} 集"
        )

    tags = _tags_of(db, anime_id)
    existing = tracks_repo.get_by_anime(db, user.id, anime_id)
    if existing is not None:  # 幂等：不新建、不报错
        return {**track_dto(existing, anime, tags), "created": False}

    now = now_iso()
    track = tracks_repo.create(
        db,
        user_id=user.id,
        anime_id=anime_id,
        status=status,
        watched_episodes=target,
        started_at=now if status == "watching" else None,
    )
    tracks_repo.log(
        db,
        user_id=user.id,
        track_id=track.id,
        anime_id=anime_id,
        action="create",
        to_status=status,
        to_episodes=target,
    )
    db.commit()
    return {**track_dto(track, anime, tags), "created": True}


def list_tracks(
    db: Session,
    user: User,
    *,
    status: str = "all",
    q: str | None = None,
    sort: str = "updated",
    page: int = 1,
    page_size: int = 20,
) -> dict:
    status = (status or "all").strip() or "all"
    if status not in LIST_STATUSES:
        raise errors.invalid("状态筛选不合法")
    sort = (sort or "updated").strip() or "updated"
    if sort not in {"updated", "added", "broadcast"}:
        raise errors.invalid("排序方式不合法")
    try:
        page = max(1, int(page or 1))
        page_size = min(max(1, int(page_size or 20)), 100)
    except (TypeError, ValueError) as exc:
        raise errors.invalid("分页参数不合法") from exc

    rows, total = tracks_repo.list_tracks(
        db, user.id, status=status, q=q, sort=sort, page=page, page_size=page_size
    )
    ids = [anime.id for _, anime in rows]
    tags_map = animes_repo.tags_map(db, ids)
    items = [track_dto(track, anime, tags_map.get(anime.id, [])) for track, anime in rows]

    c = tracks_repo.counts(db, user.id)
    return {
        "items": items,
        "counts": {
            "all": c["all"],
            "wanted": c["wanted"],
            "watching": c["watching"],
            "dropped": c["dropped"],
        },
        "page": page,
        "page_size": page_size,
        "total": total,
    }


def completed(
    db: Session,
    user: User,
    *,
    year: int | None = None,
    page: int = 1,
    page_size: int = 20,
) -> dict:
    try:
        page = max(1, int(page or 1))
        page_size = min(max(1, int(page_size or 20)), 100)
        year = int(year) if year not in (None, "", "null") else None
    except (TypeError, ValueError) as exc:
        raise errors.invalid("分页或年份参数不合法") from exc

    rows = tracks_repo.completed_rows(db, user.id, year)
    total = len(rows)
    start = (page - 1) * page_size
    page_rows = rows[start : start + page_size]

    ids = [anime.id for _, anime in page_rows]
    tags_map = animes_repo.tags_map(db, ids)

    groups: list[dict] = []
    index: dict[str, dict] = {}
    for track, anime in page_rows:
        quarter = track.finished_quarter
        if not quarter:
            continue
        bucket = index.get(quarter)
        if bucket is None:
            bucket = {
                "quarter": quarter,
                "label": quarter_label(quarter),
                "count": 0,
                "items": [],
            }
            index[quarter] = bucket
            groups.append(bucket)
        bucket["items"].append(track_dto(track, anime, tags_map.get(anime.id, [])))

    # 每个季度的 count 是「该季度全量条数」，不是本页条数
    full_counts: dict[str, int] = {}
    for track, _anime in rows:
        if track.finished_quarter:
            full_counts[track.finished_quarter] = full_counts.get(track.finished_quarter, 0) + 1
    for bucket in groups:
        bucket["count"] = full_counts.get(bucket["quarter"], len(bucket["items"]))

    unknown_all = [r for r in rows if not r[0].finished_quarter]
    unknown_items = [
        track_dto(track, anime, tags_map.get(anime.id, []))
        for track, anime in page_rows
        if not track.finished_quarter
    ]

    return {
        "groups": groups,
        "time_unknown": {
            "label": "时间未知",
            "count": len(unknown_all),
            "items": unknown_items,
        },
        "total": total,
        "page": page,
        "page_size": page_size,
    }


def get_one(db: Session, user: User, track_id: int) -> dict:
    track = _require(db, user, track_id)
    anime = animes_repo.get(db, track.anime_id)
    if anime is None:
        raise errors.not_found("番剧不存在")
    return track_dto(track, anime, _tags_of(db, anime.id))


def update(db: Session, user: User, track_id: int, payload: TrackPatchIn) -> dict:
    track = _require(db, user, track_id)
    anime = animes_repo.get(db, track.anime_id)
    if anime is None:
        raise errors.not_found("番剧不存在")

    version = _parse_int(payload.version, "版本号")
    if version != track.version:
        raise AppError(
            errors.CONFLICT, "数据已更新，请刷新后重试", http_status=409
        )

    target = _parse_episodes(payload.watched_episodes)
    if target is not None and anime.total_episodes and target > anime.total_episodes:
        raise AppError(
            errors.EPISODE_OUT_OF_RANGE, f"最多只能记录到第 {anime.total_episodes} 集"
        )

    req_status = (payload.status or "").strip() or None
    if req_status is not None and req_status not in STATUSES:
        raise errors.invalid("状态不合法")

    original_status = track.status
    original_eps = track.watched_episodes
    new_status = req_status or original_status
    new_eps = target if target is not None else original_eps
    now = now_iso()

    started = track.started_at
    finished = track.finished_at
    finished_q = track.finished_quarter
    dropped = track.dropped_at

    # 1) 显式状态：先校验迁移合法性
    if req_status is not None and req_status != original_status:
        if req_status not in LEGAL_TRANSITIONS.get(original_status, set()):
            raise AppError(
                errors.CONFLICT,
                f"不能从「{original_status}」直接变更为「{req_status}」",
                http_status=200,
            )

    # 2) 显式状态：按目标状态推导字段
    if req_status is not None:
        if new_status == "completed":
            if anime.total_episodes:
                new_eps = anime.total_episodes
            elif target is not None:
                new_eps = target
            else:
                new_eps = original_eps
            if finished is None:
                finished = now
                finished_q = quarter_of_date(now)
            dropped = None
        elif new_status == "watching":
            finished = None
            finished_q = None
            dropped = None
            if original_status == "dropped":
                # 从弃番恢复：按当前集数落 wanted(0) / watching(≥1)
                if new_eps <= 0:
                    new_status = "wanted"
            if new_status == "watching" and new_eps <= 0:
                if target is not None and original_status == "wanted":
                    raise errors.invalid("在看状态至少记录 1 集")
                new_eps = 1
        elif new_status == "wanted":
            new_eps = 0
            started = None
            finished = None
            finished_q = None
            dropped = None
        elif new_status == "dropped":
            finished = None
            finished_q = None
            if dropped is None:
                dropped = now

    # 3) 只改进度：按规则自动迁移
    if req_status is None:
        if original_status == "wanted" and new_eps >= 1:
            new_status = "watching"
            started = started or now
        elif original_status == "watching" and new_eps == 0:
            new_status = "wanted"
            started = None
        elif original_status == "completed" and new_eps < original_eps:
            new_status = "watching"
            finished = None
            finished_q = None

    # 4) 兜底自洽（对齐库中 CHECK 约束）
    if new_status == "wanted":
        new_eps = 0
        started = None
        finished = None
        finished_q = None
        dropped = None
    elif new_status == "watching":
        new_eps = max(new_eps, 1)
        finished = None
        finished_q = None
        dropped = None
        started = started or now
    elif new_status == "completed":
        finished = finished or now
        finished_q = finished_q or quarter_of_date(now)
        # 直接从「想看」跳到「看完」时也要补开始观看时间（已有≥1集即视为看过）
        if new_eps >= 1:
            started = started or now
        dropped = None
    elif new_status == "dropped":
        dropped = dropped or now
        finished = None
        finished_q = None

    track.status = new_status
    track.watched_episodes = new_eps
    track.started_at = started
    track.finished_at = finished
    track.finished_quarter = finished_q
    track.dropped_at = dropped

    tracks_repo.log(
        db,
        user_id=user.id,
        track_id=track.id,
        anime_id=anime.id,
        action="status_change" if new_status != original_status else "progress_change",
        from_status=original_status,
        to_status=new_status,
        from_episodes=original_eps,
        to_episodes=new_eps,
    )
    tracks_repo.save(db, track)
    db.commit()
    return track_dto(track, anime, _tags_of(db, anime.id))


def delete(db: Session, user: User, track_id: int, version: int | None = None) -> dict:
    track = _require(db, user, track_id)
    if version is not None:
        parsed = _parse_int(version, "版本号")
        if parsed != track.version:
            raise AppError(errors.CONFLICT, "数据已更新，请刷新后重试", http_status=409)

    tracks_repo.log(
        db,
        user_id=user.id,
        track_id=track.id,
        anime_id=track.anime_id,
        action="delete",
        from_status=track.status,
        from_episodes=track.watched_episodes,
    )
    notifications_repo.delete_unread_for_anime(db, user.id, track.anime_id)
    tracks_repo.delete(db, track)
    db.commit()
    return {"deleted": True}
