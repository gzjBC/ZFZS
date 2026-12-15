"""首页聚合（API-27）。

规则：
- H2 hero：当季放送中，按放送开始日倒序前 4，第 1 部头条 + 其余次推
- H3 continue_watching：登录且在看 → 最近更新前 6；零追番 → empty；未登录 → login_prompt
- H4 week_updates：近 7 天有更新且未看到最新的在看番，前 5；无则 null
- H5 season_preview：当季放送中 / 已完结各前 8
- 任一区块失败只该区块降级为 null，不整接口报错
"""

from __future__ import annotations

import logging

from sqlalchemy.orm import Session

from app.core.timeutil import current_quarter, weekday_label
from app.models.entities import User
from app.repositories import animes as animes_repo
from app.repositories import snapshots as snapshots_repo
from app.repositories import tracks as tracks_repo
from app.schemas.dto import anime_dto, home_track_dto

logger = logging.getLogger("app.home")


def _safe(default, fn):
    try:
        return fn()
    except Exception:  # noqa: BLE001 - 区块级降级，不影响整接口
        logger.exception("首页区块查询失败，已降级")
        return default


def _with_meta(db: Session, animes: list, user: User | None) -> list[dict]:
    tags = animes_repo.tags_map(db, [a.id for a in animes])
    hot = animes_repo.hot_counts(db, [a.id for a in animes])
    tracks = tracks_repo.map_by_anime(db, user.id, [a.id for a in animes]) if user else {}
    return [anime_dto(a, tags.get(a.id, []), tracks.get(a.id), hot=hot.get(a.id, 0)) for a in animes]


def _hero(db: Session, user: User | None) -> dict | None:
    season = current_quarter()
    head = animes_repo.pick_hero(db, limit=4)
    if not head:
        # 当季没有正在放送的番时，回退到全库高分，避免首页 hero 整块空着
        head = animes_repo.pick_top_rated(db, limit=4)
    if not head:
        return {"headline": None, "secondary": [], "season": season}
    items = _with_meta(db, head, user)
    return {"headline": items[0], "secondary": items[1:], "season": season}


def _continue_watching(db: Session, user: User | None) -> dict:
    if user is None:
        return {"mode": "login_prompt"}
    rows = tracks_repo.home_continue_with_anime(db, user.id, limit=6)
    if not rows:
        return {"mode": "empty", "items": []}
    items = [home_track_dto(track, anime) for track, anime in rows]
    return {"mode": "list", "items": items}


def _week_updates(db: Session, user: User | None) -> dict | None:
    if user is None:
        return None
    rows = tracks_repo.recently_updated_tracks(db, user.id, days=7, limit=5)
    if not rows:
        return None
    items = []
    for track, anime in rows:
        item = home_track_dto(track, anime)
        item["new_episodes"] = max(anime.current_episodes - track.watched_episodes, 0)
        item["latest_episode"] = anime.current_episodes
        items.append(item)
    return {"items": items}


def _airing_by_weekday(db: Session, user: User | None) -> list[dict]:
    """当季放送中的番按放送星期分 7 栏，供首页「按更新日浏览」。

    全量取（不限条数）而不是只取前 8：用户要的是"这一季每天更新什么"，
    截断掉一半就失去浏览意义。DTO 去掉 synopsis，列表页用不到，能省一大截体积。
    """
    animes = animes_repo.pick_airing_of_season(db, current_quarter(), limit=None)
    items = _with_meta(db, animes, user)
    for item in items:
        item.pop("synopsis", None)
    buckets: dict[int, list[dict]] = {wd: [] for wd in range(1, 8)}
    for item in items:
        wd = item.get("broadcast_weekday")
        if isinstance(wd, int) and 1 <= wd <= 7:
            buckets[wd].append(item)
    return [
        {"weekday": wd, "label": weekday_label(wd), "items": buckets[wd]}
        for wd in range(1, 8)
    ]


def _season_preview(db: Session, user: User | None) -> dict | None:
    season = current_quarter()
    airing = animes_repo.pick_airing_of_season(db, season, limit=8)
    completed = animes_repo.pick_completed_of_season(db, season, limit=8)
    fallback = not airing and not completed
    if fallback:
        # 当季确实没有番时回退全库高分，避免「新番速览」整块空白。
        # 必须带 fallback=True 交给前端：否则会出现「2026 年 10-12 月」里
        # 摆着 2021~2023 年老番的情况（用户视角就是数据错了）。
        completed = animes_repo.pick_top_rated(db, limit=8)
    return {
        "season": season,
        "fallback": fallback,
        "airing": _with_meta(db, airing, user),
        "completed": _with_meta(db, completed, user),
        "airing_week": _airing_by_weekday(db, user),
    }


def _recommend(db: Session, user: User | None) -> dict | None:
    # F3 个性化推荐本期未上线 → 回落热门
    animes = animes_repo.pick_airing_of_season(db, current_quarter(), limit=6)
    if not animes:
        # 当季无番时回退全库高分，避免推荐/热门区块空着
        animes = animes_repo.pick_top_rated(db, limit=6)
    return {"mode": "hot", "items": _with_meta(db, animes, user)}


def aggregate(db: Session, user: User | None) -> dict:
    return {
        "hero": _safe(None, lambda: _hero(db, user)),
        "continue_watching": _safe({"mode": "login_prompt"}, lambda: _continue_watching(db, user)),
        "week_updates": _safe(None, lambda: _week_updates(db, user)),
        "season_preview": _safe(None, lambda: _season_preview(db, user)),
        "recommend": _safe(None, lambda: _recommend(db, user)),
        "data_updated_at": _safe(None, lambda: snapshots_repo.last_sync_success_at(db)),
    }
