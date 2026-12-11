"""在单进程 Web 服务中调度番剧同步与提醒清理。

- **每天**在 ``DAILY_SYNC_AT``（默认 04:00，本地时区）到点跑一次完整更新：
  清已读提醒 → mark_stalled → 非放送中番的全库刷新 → 当季补番 + 放送中集数 + 封面本地化。
  当天错过（服务没开）的话，启动后的第一轮就会补跑。
- **每 6 小时**同步一次放送中的番剧，保证「已更新到第几集」不会太滞后。
"""

from __future__ import annotations

import logging
from asyncio import Event, to_thread, wait_for
from datetime import time, timedelta
from time import monotonic

from app.core.config import settings
from app.core.db import SessionLocal
from app.core.timeutil import local_now, to_iso, utc_now
from app.providers.bangumi import is_available
from app.repositories import notifications
from app.repositories import sessions as sessions_repo
from app.services.sync import mark_stalled, run_sync

logger = logging.getLogger("app.maintenance")

_DEFAULT_DAILY_AT = time(4, 0)


def daily_target_time(text: str | None = None) -> time:
    """把 ``DAILY_SYNC_AT``（HH:MM）解析成时间；格式不对退回 04:00。"""
    raw = (text if text is not None else settings.daily_sync_at) or ""
    try:
        hour, minute = raw.strip().split(":")
        return time(int(hour), int(minute))
    except (ValueError, AttributeError):
        logger.warning("DAILY_SYNC_AT 格式应为 HH:MM，收到 %r，按 04:00 处理", raw)
        return _DEFAULT_DAILY_AT


def run_maintenance(*, daily: bool, airing: bool) -> None:
    """执行本轮到期的任务。过期提醒与停更扫描独立于上游是否可用。"""
    if daily:
        with SessionLocal() as db:
            cutoff = to_iso(utc_now() - timedelta(days=settings.notification_retention_days))
            removed = notifications.delete_read_before(db, cutoff)
            db.commit()
            mark_stalled(db)
            # 过期的 refresh 会话不必留着占位（吊销记录保留，只清过期的）
            expired_sessions = sessions_repo.delete_expired(db, to_iso(utc_now()))
            db.commit()
            logger.info(
                "提醒清理完成，共删除 %d 条已读提醒；清理过期会话 %d 条", removed, expired_sessions
            )

    if not is_available():
        return
    if airing:
        with SessionLocal() as db:
            run_sync(db, statuses=("airing",))
    if daily:
        # 非放送中的番只做元信息刷新（受 BANGUMI_MAX_SUBJECTS 限流，不会打爆上游）
        with SessionLocal() as db:
            run_sync(db, job_type="full", statuses=("upcoming", "stalled", "completed"))

        # 当季补番 + 放送中集数 + 封面，与 db/daily_update.py 是同一条实现
        from db.daily_update import run_daily_update

        stat = run_daily_update(skip_season=not settings.daily_season_sync)
        logger.info("每日更新完成：%s", stat)


async def maintain_catalog(stop: Event) -> None:
    """启动时按需补跑，此后每天到点跑一次、每六小时同步放送中的番剧。"""
    last_day = None
    next_airing = 0.0
    target = daily_target_time()
    logger.info("维护调度已启动：每日 %s，放送中每 6 小时", target.strftime("%H:%M"))
    while not stop.is_set():
        now = local_now()
        today = now.date()
        started = monotonic()
        # 到点才跑；若启动时已过点且今天还没跑过，第一轮就补
        daily = today != last_day and now.time() >= target
        airing = started >= next_airing
        if daily or airing:
            try:
                await to_thread(run_maintenance, daily=daily, airing=airing)
            except Exception:
                logger.exception("例行维护执行失败，将重试")
            else:
                if daily:
                    last_day = today
                if airing:
                    next_airing = started + 6 * 60 * 60
        try:
            await wait_for(stop.wait(), timeout=60)
        except TimeoutError:
            continue