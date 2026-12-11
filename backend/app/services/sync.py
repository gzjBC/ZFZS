"""番剧数据维护：内部补录、集数推进、状态退役、手动同步任务。

抓取经 ``app.providers.bangumi``（Bangumi API v0，默认关闭）：
``job_type=incremental`` 更新库里已有番剧的集数与元信息，
``job_type=full`` 额外按 ``BANGUMI_FULL_KEYWORDS`` 补搜新番。
未启用或未配 token 时按「本次没有数据」处理，任务仍记 success。
"""

from __future__ import annotations

import logging
from datetime import timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import errors
from app.core.config import settings
from app.core.timeutil import date_str, local_today, now_iso, quarter_of, parse_date
from app.models.entities import Anime, AnimeExternalId, AnimeTag, SyncJob, Tag
from app.repositories import snapshots as snapshots_repo
from app.services import notifications as notifications_service

logger = logging.getLogger("app.sync")

TEXT_FIELDS = {"title", "title_orig", "cover_url", "synopsis", "broadcast_time"}
INT_FIELDS = {"broadcast_year", "broadcast_weekday", "total_episodes", "current_episodes"}
DATE_FIELDS = {"broadcast_start_date"}
FLOAT_FIELDS = {"score"}

# 本地封面缓存目录（与 db/download_covers.py 的 COVER_DIR 一致）
_COVER_DIR = Path(__file__).resolve().parents[2] / "static" / "covers"


def _has_local_cover(anime_id: int | None) -> bool:
    """本地是否已缓存这张封面。

    同步时上游一定返回 lain.bgm.tv 的外网地址，直接覆盖库里的
    ``/static/covers/<id>.jpg`` 会让前端又变回黑卡片（图床国内不可达）。
    本地已有图就保留本地路径，别用外网地址盖掉。
    """
    if not anime_id:
        return False
    path = _COVER_DIR / f"{anime_id}.jpg"
    try:
        return path.is_file() and path.stat().st_size > 0
    except OSError:
        return False

# 集数未知（Bangumi eps 为空）时的停更宽限期：按"开播 12 周后才可能停更"算。
STALLED_UNKNOWN_TOTAL_GRACE_DAYS = 84


def _next_tag(db: Session, name: str) -> Tag:
    tag = db.scalar(select(Tag).where(Tag.name == name))
    if tag is None:
        tag = Tag(name=name, created_at=now_iso())
        db.add(tag)
        db.flush()
    return tag


def _normalize_title(*titles: str | None) -> str:
    return " ".join(t for t in titles if t).strip().lower()


def upsert_anime(
    db: Session,
    *,
    anime_data: dict[str, Any],
    tags: list[str] | None = None,
    external_ids: dict[str, str] | None = None,
    sync_episodes: bool = False,
    manual: bool = True,
) -> dict:
    if not isinstance(anime_data, dict) or not anime_data:
        raise errors.invalid("anime 不能为空")

    anime: Anime | None = None
    raw_id = anime_data.get("id")
    if raw_id is not None:
        try:
            anime = db.get(Anime, int(raw_id))
        except (TypeError, ValueError):
            anime = None

    if anime is None and external_ids:
        for provider, external_id in external_ids.items():
            if provider != "bangumi":
                continue
            mapping = db.scalar(
                select(AnimeExternalId).where(
                    AnimeExternalId.provider == provider,
                    AnimeExternalId.external_id == str(external_id),
                )
            )
            if mapping is not None:
                anime = db.get(Anime, mapping.anime_id)
                if anime is not None:
                    break

    created = anime is None
    pending_episodes: int | None = None
    ts = now_iso()
    if anime is None:
        title = str(anime_data.get("title") or "").strip()
        if not title:
            raise errors.invalid("新建番剧必须提供 title")
        anime = Anime(
            title=title,
            title_orig=anime_data.get("title_orig"),
            title_norm=_normalize_title(title, anime_data.get("title_orig")),
            cover_url=anime_data.get("cover_url"),
            synopsis=anime_data.get("synopsis"),
            score=anime_data.get("score"),
            type=str(anime_data.get("type") or "tv"),
            broadcast_year=anime_data.get("broadcast_year"),
            status=str(anime_data.get("status") or "upcoming"),
            broadcast_start_date=anime_data.get("broadcast_start_date"),
            season=anime_data.get("season"),
            broadcast_weekday=anime_data.get("broadcast_weekday"),
            broadcast_time=anime_data.get("broadcast_time"),
            total_episodes=anime_data.get("total_episodes"),
            current_episodes=int(anime_data.get("current_episodes") or 0),
            last_episode_change_at=None,
            source="manual" if manual else "third_party",
            is_available=1,
            created_at=ts,
            updated_at=ts,
        )
        if anime.broadcast_start_date and not anime.season:
            d = parse_date(str(anime.broadcast_start_date))
            anime.season = quarter_of(d) if d else None
        if not anime.broadcast_year and anime.broadcast_start_date:
            anime.broadcast_year = parse_date(str(anime.broadcast_start_date)).year
        db.add(anime)
        db.flush()
    else:
        # 同步链路里集数推进必须走 apply_episode_update（要写 last_episode_change_at 并生成提醒），
        # 不能在这里直接 setattr，否则提醒与首页「本周更新」永远拿不到数据。
        if sync_episodes and anime_data.get("current_episodes") is not None:
            try:
                pending_episodes = int(anime_data["current_episodes"])
            except (TypeError, ValueError):
                pending_episodes = None

        # 谁能覆盖谁：
        # - 内部补录（manual=True）：可以改任何记录（人工修数据）；
        # - 第三方同步（manual=False）：只能改 third_party 记录，绝不覆盖人工录入的数据
        #   （否则一次同步就把人工修正的标题/简介冲掉）。
        can_override = (
            manual or anime.source != "manual" or anime_data.get("allow_override_manual")
        )
        if can_override:
            for field in TEXT_FIELDS | DATE_FIELDS:
                if field in anime_data and anime_data[field] is not None:
                    # 封面：本地已缓存就保留本地路径（见 _has_local_cover 注释）
                    if field == "cover_url" and _has_local_cover(anime.id):
                        continue
                    setattr(anime, field, anime_data[field])
            for field in INT_FIELDS:
                if pending_episodes is not None and field == "current_episodes":
                    continue
                if field in anime_data and anime_data[field] is not None:
                    setattr(anime, field, int(anime_data[field]))
            for field in FLOAT_FIELDS:
                if field in anime_data and anime_data[field] is not None:
                    setattr(anime, field, float(anime_data[field]))
            if "status" in anime_data and anime_data["status"]:
                anime.status = str(anime_data["status"])
            if "season" in anime_data and anime_data["season"]:
                anime.season = str(anime_data["season"])
            anime.title_norm = _normalize_title(anime.title, anime.title_orig)
            anime.updated_at = ts
        # 第三方来源的记录，内部接口不改字段，只补标签与外部 ID

    if tags:
        existing = {
            row.tag_id
            for row in db.scalars(select(AnimeTag).where(AnimeTag.anime_id == anime.id)).all()
        }
        for name in tags:
            clean = str(name).strip()
            if not clean:
                continue
            tag = _next_tag(db, clean)
            # 同一部番的标签列表里可能出现两个「看着不同、归一化后同一个」的名字
            # （如 "奇幻" 与 " 奇幻 "、或 Bangumi 的重复 tag），
            # _next_tag 会映射到同一个 tag_id，不去重就会撞 anime_tags 唯一约束。
            if tag.id in existing:
                continue
            existing.add(tag.id)
            db.add(AnimeTag(anime_id=anime.id, tag_id=tag.id, created_at=ts))
        db.flush()

    if external_ids:
        for provider, external_id in external_ids.items():
            if provider != "bangumi" or external_id in (None, ""):
                continue
            mapping = db.scalar(
                select(AnimeExternalId).where(
                    AnimeExternalId.provider == provider,
                    AnimeExternalId.external_id == str(external_id),
                )
            )
            if mapping is None:
                db.add(
                    AnimeExternalId(
                        anime_id=anime.id,
                        provider=provider,
                        external_id=str(external_id),
                        created_at=ts,
                    )
                )
            else:
                mapping.anime_id = anime.id
        db.flush()

    result: dict[str, Any] = {"id": anime.id, "created": created}
    if not created and pending_episodes is not None:
        outcome = apply_episode_update(db, anime.id, pending_episodes)
        result["episode_changed"] = outcome["changed"]
        result["notifications"] = outcome["notifications"]
    db.commit()
    return result


def apply_episode_update(
    db: Session, anime_id: int, current_episodes: int, *, notify: bool = True
) -> dict:
    """集数推进：更新 current_episodes / last_episode_change_at、状态退役判定、批量生成提醒。"""
    anime = db.get(Anime, anime_id)
    if anime is None:
        raise errors.not_found("番剧不存在")
    if current_episodes <= (anime.current_episodes or 0):
        return {"anime_id": anime_id, "changed": False, "notifications": 0}

    anime.current_episodes = int(current_episodes)
    anime.last_episode_change_at = now_iso()
    anime.updated_at = now_iso()
    if anime.total_episodes and anime.current_episodes >= anime.total_episodes:
        anime.status = "completed"
    elif anime.status in {"upcoming", "stalled"}:
        anime.status = "airing"
    created = notifications_service.generate_for_anime(db, anime, commit=False) if notify else 0
    db.commit()
    return {"anime_id": anime_id, "changed": True, "notifications": created}


def mark_stalled(db: Session) -> int:
    """放送中但超过 STALLED_AFTER_DAYS 天无集数增量 → stalled。

    集数已知（``total_episodes`` 有值）的番不在这里判：它们该由
    ``apply_episode_update`` 在集数追平时判 completed，提前标 stalled 会误伤。

    集数未知的番额外给 ``STALLED_UNKNOWN_TOTAL_GRACE_DAYS`` 宽限：Bangumi 上一大批
    当季番的 eps 是空的，按「开播 30 天没动静就停更」会把整个 10 月季判成停更。
    有空的话优先用 ``last_episode_change_at``（真实的最近更新时刻），它比开播日准。
    """
    plain = local_today() - timedelta(days=settings.stalled_after_days)
    graced = plain - timedelta(days=STALLED_UNKNOWN_TOTAL_GRACE_DAYS)
    plain_str, graced_str = date_str(plain), date_str(graced)
    rows = db.scalars(select(Anime).where(Anime.status == "airing")).all()
    changed = 0
    for anime in rows:
        if anime.total_episodes is not None:
            continue
        if anime.last_episode_change_at:
            ref, limit_str = str(anime.last_episode_change_at)[:10], plain_str
        else:
            ref, limit_str = str(anime.broadcast_start_date or "")[:10], graced_str
        if ref and ref < limit_str:
            anime.status = "stalled"
            anime.updated_at = now_iso()
            changed += 1
    if changed:
        db.commit()
    return changed


def sync_season(db: Session, season: str, *, provider: str = "bangumi") -> dict:
    """把某一季度的番剧拉进库（按季度补数据，不依赖库里已有映射）。

    与 ``run_sync`` 的区别：``run_sync`` 只更新**库里已有**的番，
    这条链路专门解决"库里某季度一部番都没有"的问题，走 Bangumi 按 air_date 搜索。
    已存在的番走 upsert 更新，新的直接建；不覆盖人工录入记录（manual=False）。
    """
    from app.core.timeutil import is_valid_quarter

    if not is_valid_quarter(season):
        raise errors.invalid("season 格式应为 2026Q4")

    from app.providers import bangumi
    from app.providers.base import ProviderError, ProviderUnavailable

    try:
        rows = bangumi.fetch_season_subjects(season)
    except ProviderUnavailable as exc:
        logger.info("provider 未启用，按季度同步跳过：%s", exc)
        return {"season": season, "fetched": 0, "created": 0, "updated": 0, "skipped": "disabled"}
    except ProviderError as exc:
        logger.warning("季度 %s 拉取失败：%s", season, exc)
        return {"season": season, "fetched": 0, "created": 0, "updated": 0, "error": str(exc)}

    created = updated = 0
    for row in rows:
        result = upsert_anime(
            db,
            anime_data=row,
            tags=row.get("tags"),
            external_ids=row.get("external_ids"),
            sync_episodes=True,
            manual=False,
        )
        if result.get("created"):
            created += 1
        elif result.get("episode_changed"):
            updated += 1

    return {"season": season, "fetched": len(rows), "created": created, "updated": updated}


def _full_keywords() -> list[str]:
    """full 模式的搜索关键词（配置项逗号分隔，去空去重）。留空表示不补搜。"""
    raw = (settings.bangumi_full_keywords or "").replace("，", ",")
    seen: list[str] = []
    for item in raw.split(","):
        word = item.strip()
        if word and word not in seen:
            seen.append(word)
    return seen


def _search_new(db: Session, job_type: str) -> list[dict[str, Any]]:
    """full 模式按关键词补搜新番；单个关键词失败只跳过，不把整轮任务判失败。"""
    if job_type != "full":
        return []
    keywords = _full_keywords()
    if not keywords:
        logger.info("full 模式未配置 BANGUMI_FULL_KEYWORDS，按 incremental 处理")
        return []

    from app.providers import bangumi
    from app.providers.base import ProviderError, ProviderUnavailable

    rows: list[dict[str, Any]] = []
    for keyword in keywords:
        try:
            rows.extend(bangumi.fetch_new_subjects(keyword))
        except ProviderUnavailable as exc:
            logger.info("provider 未启用，跳过补搜：%s", exc)
            return rows
        except ProviderError as exc:
            logger.warning("关键词 %s 补搜失败，已跳过：%s", keyword, exc)
    return rows


def _fetch_from_provider(
    db: Session, provider: str, job_type: str, *, statuses: tuple[str, ...] | None = None
) -> list[dict[str, Any]]:
    """按 provider 分发到适配器。

    - 未启用 / 未配 token：视为「本次没有数据」，任务仍记 success（fetched=0）；
    - 上游报错：抛 ``ProviderError``，由 ``run_sync`` 落 ``sync_jobs(status=failed)``。
    - ``job_type=full`` 时额外按关键词补搜新番（聚合时按 external_ids 去重，见 run_sync）。
    """
    if provider != "bangumi":
        logger.warning("未知 provider=%s，按无数据处理", provider)
        return []

    from app.providers import bangumi
    from app.providers.base import ProviderUnavailable

    try:
        rows = (
            bangumi.fetch_updates(db, limit=0, statuses=statuses)
            if statuses is not None
            else bangumi.fetch_updates(db)
        )
    except ProviderUnavailable as exc:
        logger.info("provider 未启用：%s", exc)
        return []

    rows.extend(_search_new(db, job_type))
    return rows


def run_sync(
    db: Session, *, job_type: str = "incremental", provider: str = "bangumi",
    statuses: tuple[str, ...] | None = None,
) -> dict:
    job_type = (job_type or "incremental").strip()
    if job_type not in {"incremental", "full", "manual"}:
        raise errors.invalid("job_type 不合法")
    provider = (provider or "bangumi").strip()

    job: SyncJob = snapshots_repo.create_job(db, provider, job_type)
    db.commit()

    fetched: list[dict[str, Any]] = []
    updated = 0
    try:
        # full 模式会把「更新已有」和「补搜新番」的结果拼在一起，同一部番可能出现两次，
        # 按 external_ids 去重，避免重复 upsert 与 fetched 计数虚高。
        seen: set[tuple[str, str]] = set()
        raw_rows = (
            _fetch_from_provider(db, provider, job_type, statuses=statuses)
            if statuses is not None
            else _fetch_from_provider(db, provider, job_type)
        )
        for row in raw_rows:
            keys = tuple(
                (str(k), str(v)) for k, v in (row.get("external_ids") or {}).items() if v not in (None, "")
            )
            if keys and keys in seen:
                continue
            if keys:
                seen.add(keys)
            fetched.append(row)
        for row in fetched:
            result = upsert_anime(
                db,
                anime_data=row,
                tags=row.get("tags"),
                external_ids=row.get("external_ids"),
                sync_episodes=True,
                manual=False,
            )
            if result.get("created") or result.get("episode_changed"):
                updated += 1
        stalled = mark_stalled(db)
        snapshots_repo.finish_job(
            db, job, status="success", fetched_count=len(fetched), updated_count=updated
        )
        db.commit()
    except Exception as exc:  # noqa: BLE001 - 任务失败要落库而不是抛给调用方
        db.rollback()
        snapshots_repo.finish_job(
            db, job, status="failed", fetched_count=len(fetched), error_message=str(exc)[:500]
        )
        db.commit()
        return {"job_id": job.id, "status": "failed"}

    return {
        "job_id": job.id,
        "status": job.status,
        "fetched": len(fetched),
        "updated": updated,
        "stalled": stalled,
    }
