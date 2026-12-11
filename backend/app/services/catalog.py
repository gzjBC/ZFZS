"""番剧库业务：季度新番、全部番剧、详情、筛选项。

登录用户会内联 track 字段（AnimeDTO.track），未登录恒为 null。
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.core import errors
from app.core.timeutil import current_quarter, is_valid_quarter, quarter_label
from app.repositories import animes as animes_repo
from app.repositories import snapshots as snapshots_repo
from app.repositories import tracks as tracks_repo
from app.schemas.dto import anime_detail_dto, anime_dto, track_dto

VALID_STATUS = {"upcoming", "airing", "completed", "stalled"}
VALID_SORT = {"broadcast_desc", "hot", "score"}
STATUS_LABELS = {
    "upcoming": "未放送",
    "airing": "放送中",
    "completed": "已完结",
    "stalled": "停更",
}
# 作品形态：库里 animes.type 的取值域，另有前端展示用中文名
VALID_FORMAT = {"tv", "movie", "ova"}
FORMAT_LABELS = {"tv": "TV", "movie": "剧场版", "ova": "OVA/短片"}
FORMAT_ORDER = ["tv", "movie", "ova"]


def _normalize_page(page: int, page_size: int) -> tuple[int, int]:
    try:
        page = int(page or 1)
        page_size = int(page_size or 20)
    except (TypeError, ValueError) as exc:
        raise errors.invalid("分页参数不合法") from exc
    if page < 1:
        page = 1
    if page_size < 1:
        page_size = 20
    return page, min(page_size, 100)


def _with_tracks(
    db: Session, user_id: int | None, animes: list
) -> tuple[dict[int, object], dict[int, list[str]], dict[int, int]]:
    ids = [a.id for a in animes]
    tags = animes_repo.tags_map(db, ids)
    track_map = tracks_repo.map_by_anime(db, user_id, ids) if user_id else {}
    hot = animes_repo.hot_counts(db, ids)
    return track_map, tags, hot


def season_page(
    db: Session,
    *,
    season: str | None,
    page: int = 1,
    page_size: int = 20,
    user_id: int | None = None,
) -> dict:
    page, page_size = _normalize_page(page, page_size)
    season = (season or "").strip() or current_quarter()
    if not is_valid_quarter(season):
        raise errors.invalid("季度格式不合法，应为 2026Q4 形式")

    # 当季默认视图隐藏 stalled；历史季正常返回
    hide_stalled = season == current_quarter()
    items, total = animes_repo.list_by_season(
        db,
        season,
        page=page,
        page_size=page_size,
        hide_stalled=hide_stalled,
        formats=["tv", "movie"],
    )
    track_map, tags, hot = _with_tracks(db, user_id, items)
    return {
        "season": season,
        "data_updated_at": snapshots_repo.last_sync_success_at(db),
        "items": [
            anime_dto(a, tags.get(a.id, []), track_map.get(a.id), hot=hot.get(a.id, 0))
            for a in items
        ],
        "page": page,
        "page_size": page_size,
        "total": total,
    }


def seasons(db: Session) -> dict:
    rows = animes_repo.season_options(db)
    return {
        "items": [
            {"season": season, "label": quarter_label(season), "count": count}
            for season, count in rows
        ],
        "current": current_quarter(),
    }


def list_animes(
    db: Session,
    *,
    q: str | None = None,
    type_: str | None = None,
    tag: str | None = None,
    year: int | None = None,
    status: str | None = None,
    formats: str | None = None,
    sort: str | None = None,
    page: int = 1,
    page_size: int = 20,
    user_id: int | None = None,
) -> dict:
    page, page_size = _normalize_page(page, page_size)

    # type 是「同维度多选」-> 标签之间取并集；tag 是另一路入口（发现页标签云跳转），
    # 与 type 同时出现时取交集（需求文档《首页与导航》参数表 §120-121 行）。
    type_names: list[str] = []
    for piece in str(type_ or "").split(","):
        name = piece.strip()
        if name and name not in type_names:
            type_names.append(name)
    tag_name = (tag or "").strip() or None

    format_names: list[str] = []
    for piece in str(formats or "").split(","):
        name = piece.strip().lower()
        if not name:
            continue
        if name not in VALID_FORMAT:
            raise errors.invalid("作品形态不合法")
        if name not in format_names:
            format_names.append(name)

    if status and status not in VALID_STATUS:
        raise errors.invalid("番剧状态不合法")
    sort_key = (sort or "broadcast_desc").strip()
    if sort_key not in VALID_SORT:
        raise errors.invalid("排序方式不合法")
    if year is not None:
        try:
            year = int(year)
        except (TypeError, ValueError) as exc:
            raise errors.invalid("年份不合法") from exc

    items, total, hot = animes_repo.list_animes(
        db,
        q=q,
        tag_names=type_names or None,
        single_tag=tag_name,
        year=year,
        status=status,
        formats=format_names or None,
        sort=sort_key,
        page=page,
        page_size=page_size,
    )
    track_map, tags, all_hot = _with_tracks(db, user_id, items)
    hot.update(all_hot)
    return {
        "items": [
            anime_dto(a, tags.get(a.id, []), track_map.get(a.id), hot=hot.get(a.id, 0))
            for a in items
        ],
        "data_updated_at": snapshots_repo.last_sync_success_at(db),
        "page": page,
        "page_size": page_size,
        "total": total,
    }


def detail(db: Session, anime_id: int, user_id: int | None = None) -> dict:
    anime = animes_repo.get(db, anime_id)
    if anime is None:
        raise errors.not_found("番剧不存在")

    tags = animes_repo.tags_map(db, [anime.id]).get(anime.id, [])
    hot = animes_repo.hot_counts(db, [anime.id]).get(anime.id, 0)
    track = tracks_repo.map_by_anime(db, user_id, [anime.id]).get(anime.id) if user_id else None

    track_full = track_dto(track, anime, tags) if track is not None else None
    data = anime_detail_dto(
        anime,
        tags,
        track,
        track_full,
        hot=hot,
        data_updated_at=snapshots_repo.last_sync_success_at(db),
    )
    return data


def filters(db: Session) -> dict:
    options = animes_repo.filter_options(db)
    counts = {f: c for f, c in options["formats"]}
    return {
        "years": [{"value": y, "label": str(y), "count": c} for y, c in options["years"]],
        "statuses": [
            {"value": s, "label": STATUS_LABELS.get(s, s), "count": c}
            for s, c in options["statuses"]
        ],
        "formats": [
            {"value": f, "label": FORMAT_LABELS[f], "count": counts.get(f, 0)}
            for f in FORMAT_ORDER
            if counts.get(f)
        ],
        "tags": [{"id": i, "name": n, "count": c} for i, n, c in options["tags"]],
    }
