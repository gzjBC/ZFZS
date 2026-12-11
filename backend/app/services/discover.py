"""发现页（API-26）：热门榜读快照（TTL ≤ 1 小时），新番与标签实时查询。"""

from __future__ import annotations

from datetime import timedelta
from datetime import date as date_cls

from sqlalchemy.orm import Session

from app.core import errors
from app.core.timeutil import date_str, local_today
from app.models.entities import Anime
from app.repositories import animes as animes_repo
from app.repositories import snapshots as snapshots_repo
from app.repositories import tracks as tracks_repo
from app.schemas.dto import anime_dto

SNAPSHOT_TTL_HOURS = 1


def _normalize_limit(limit: int | None) -> int:
    try:
        value = int(limit or 12)
    except (TypeError, ValueError) as exc:
        raise errors.invalid("limit 不合法") from exc
    return max(1, min(value, 20))


def _ensure_hot_snapshot(db: Session) -> tuple[str, list[tuple[int, int]], bool]:
    """返回 (快照日期, [(anime_id, count)], 是否命中缓存)。"""
    today = local_today()
    latest = snapshots_repo.latest_snapshot_date(db)
    if latest:
        latest_date = date_cls.fromisoformat(latest)
        if today - latest_date <= timedelta(hours=SNAPSHOT_TTL_HOURS):
            rows = snapshots_repo.snapshot_rows(db, latest)
            if rows:
                return latest, [(int(r.anime_id), int(r.track_count_7d)) for r in rows], True

    counts = animes_repo.hot_counts(db, days=7)
    ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:20]
    if ranked:
        snapshots_repo.replace_snapshot(db, date_str(today), ranked)
        db.commit()
    return date_str(today), ranked, False


def page(db: Session, user_id: int | None, limit: int | None = 12) -> dict:
    limit = _normalize_limit(limit)

    snapshot_date, ranked, _cached = _ensure_hot_snapshot(db)
    top = ranked[:limit]
    hot_animes = [a for a in (animes_repo.get(db, aid) for aid, _ in top) if a is not None]
    hot_counts = dict(top)
    if not hot_animes:
        # 近 7 天没有追番数据时回退为评分榜，保证发现页不空
        hot_animes = animes_repo.pick_top_rated(db, limit)
        hot_counts = {}
    new_animes = animes_repo.pick_new_and_airing(db, limit=limit)
    ids = list({a.id for a in hot_animes + new_animes})
    tags = animes_repo.tags_map(db, ids)
    tracks = tracks_repo.map_by_anime(db, user_id, ids) if user_id else {}
    hot_items = [
        anime_dto(a, tags.get(a.id, []), tracks.get(a.id), hot=hot_counts.get(a.id, 0))
        for a in hot_animes
    ]
    new_items = [anime_dto(a, tags.get(a.id, []), tracks.get(a.id)) for a in new_animes]

    # 推荐（F3 猜你喜欢）本期未上线：enabled=false，前端隐藏该段并回落热门
    recommend = {"enabled": False, "items": [], "reason_tags": []}
    if user_id:
        watched = tracks_repo.watched_anime_ids(db, user_id)
        recommend["watched_count"] = len(watched)

    tag_rows = animes_repo.filter_options(db)["tags"][:12]
    return {
        "hot": {
            "items": hot_items,
            "computed_at": f"{snapshot_date}T00:00:00Z",
            "total_new_tracks": sum(c for _, c in ranked),
        },
        "new": {"items": new_items},
        "recommend": recommend,
        "tags": [{"id": i, "name": n, "count": c} for i, n, c in tag_rows],
    }
