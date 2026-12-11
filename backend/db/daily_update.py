"""每日番剧数据更新（一次跑完六件事）。

    1. 按当前季度补番：走 Bangumi 季度检索，把当季新番拉进库（sync_season）
    2. 增量更新已有番的集数：只处理 airing，避免打爆上游（run_sync incremental）
    3. 封面本地化：新番的 lain.bgm.tv 图下到 static/covers 并改写 cover_url
    4. 首页 hero 高清图：挑前 8 部下 1200px 大图到 covers/large
    5. 列表缩略图：把封面压成 240px 存 covers/thumb，列表页只下缩略图
    6. 每周更新时间：B站番剧/国创时间表 + yuc.wiki 新番表 → animes.broadcast_time

三种触发方式，共用 ``run_daily_update()`` 这一条实现：
    - 后端内置调度（app/services/maintenance.py，每天 DAILY_SYNC_AT 到点跑）
    - Windows 计划任务（每天 04:00 拉起本脚本，服务没开也能更新）
    - 手动补跑：``python db/daily_update.py --force``

幂等：同一天成功跑过就跳过（标记文件 ``backend/.cache/daily_update.date``），
``--force`` 强制重跑。这样「内置调度 + 计划任务」两条线撞车也不会重复打上游。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

try:  # pragma: no cover
    import asyncio  # noqa: F401
except OSError:  # pragma: no cover
    import types

    for _name in [m for m in list(sys.modules) if m == "asyncio" or m.startswith("asyncio.")]:
        del sys.modules[_name]
    _stub = types.ModuleType("_overlapped")
    _stub.__getattr__ = lambda name: type(name, (object,), {})
    sys.modules["_overlapped"] = _stub
    import asyncio  # noqa: F401

MARK_DIR = BACKEND_DIR / ".cache"
MARK_FILE = MARK_DIR / "daily_update.date"


def _mark_path() -> Path:
    MARK_DIR.mkdir(parents=True, exist_ok=True)
    return MARK_FILE


def already_ran_today(day: str) -> bool:
    path = MARK_FILE
    if not path.is_file():
        return False
    try:
        return path.read_text(encoding="utf-8").strip() == day
    except OSError:
        return False


def mark_ran(day: str) -> None:
    try:
        _mark_path().write_text(day, encoding="utf-8")
    except OSError:
        pass


def run_daily_update(
    *,
    season: str | None = None,
    skip_season: bool = False,
    skip_episodes: bool = False,
    skip_covers: bool = False,
    skip_hero_covers: bool = False,
    skip_thumbs: bool = False,
    skip_airtimes: bool = False,
    force: bool = False,
    quiet: bool = False,
) -> dict:
    """执行每日更新，返回各项统计。异常向上抛，由调用方决定降级方式。"""
    from app.core.db import SessionLocal, engine
    from app.core.timeutil import current_quarter, local_today
    from app.services.sync import run_sync, sync_season

    say = (lambda *a, **k: None) if quiet else print
    day = local_today().isoformat()
    stat: dict = {"day": day, "skipped": None}

    if not force and already_ran_today(day):
        stat["skipped"] = "today-done"
        say(f"[跳过] {day} 已经更新过（--force 可强制重跑）")
        return stat

    target_season = season or current_quarter()
    stat["season"] = target_season

    try:
        if not skip_season:
            say(f"--- 1/6 按季度补番 {target_season} ---")
            db = SessionLocal()
            try:
                res = sync_season(db, target_season)
            finally:
                db.close()
            stat["season_stat"] = res
            say(f"    拉到 {res.get('fetched', 0)} 部，新增 {res.get('created', 0)}，"
                f"更新 {res.get('updated', 0)}"
                + (f"（{res['error']}）" if res.get("error") else "")
                + (f"（{res['skipped']}）" if res.get("skipped") else ""))

        if not skip_episodes:
            say("--- 2/6 更新放送中番剧的集数 ---")
            db = SessionLocal()
            try:
                res = run_sync(db, job_type="incremental", statuses=("airing",))
            finally:
                db.close()
            stat["episode_stat"] = res
            say(f"    拉取 {res.get('fetched', 0)} 部，更新 {res.get('updated', 0)}")
    finally:
        engine.dispose()

    if not skip_covers:
        say("--- 3/6 封面本地化 ---")
        try:  # 脚本直跑时 db 在 sys.path[0]，被 app 调用时走包路径
            from download_covers import download_all
        except ImportError:  # pragma: no cover
            from db.download_covers import download_all

        try:
            cover_stat = download_all(quiet=True)
        except Exception as exc:  # noqa: BLE001 - 封面失败不影响数据入库
            stat["cover_stat"] = {"error": f"{type(exc).__name__}: {exc}"}
            say(f"    封面失败：{type(exc).__name__}: {exc}")
        else:
            stat["cover_stat"] = cover_stat
            say(f"    待处理 {cover_stat['total']} 张，新下 {cover_stat['downloaded']}，"
                f"失败 {cover_stat['failed']}，改路径 {cover_stat['relinked']}")

    if not skip_hero_covers:
        say("--- 4/6 首页 hero 高清图 ---")
        try:
            from fetch_hero_covers import fetch as fetch_hero
        except ImportError:  # pragma: no cover
            from db.fetch_hero_covers import fetch as fetch_hero

        try:
            hero_stat = fetch_hero(top=8)
        except Exception as exc:  # noqa: BLE001 - hero 缺图会回退小图，不影响主流程
            stat["hero_stat"] = {"error": f"{type(exc).__name__}: {exc}"}
            say(f"    hero 高清图失败：{type(exc).__name__}: {exc}")
        else:
            stat["hero_stat"] = hero_stat
            say(f"    候选 {hero_stat['total']} 部，新下 {hero_stat['downloaded']}，"
                f"已有 {hero_stat['skipped']}，失败 {hero_stat['failed']}")

    if not skip_thumbs:
        say("--- 5/6 列表缩略图 ---")
        try:
            from make_thumbs import build as build_thumbs
        except ImportError:  # pragma: no cover
            from db.make_thumbs import build as build_thumbs

        try:
            thumb_stat = build_thumbs(quiet=True)
        except Exception as exc:  # noqa: BLE001 - 缩略图失败只是回退原图，不影响主流程
            stat["thumb_stat"] = {"error": f"{type(exc).__name__}: {exc}"}
            say(f"    缩略图失败：{type(exc).__name__}: {exc}")
        else:
            stat["thumb_stat"] = thumb_stat
            say(f"    共 {thumb_stat['total']} 张，新建 {thumb_stat['built']}，"
                f"跳过 {thumb_stat['skipped']}，失败 {thumb_stat['failed']}，"
                f"省下 {thumb_stat['saved_bytes'] // 1024} KB")

    if not skip_airtimes:
        say("--- 6/6 每周更新时间 ---")
        try:
            from sync_airtimes import (
                fetch_bili_slots,
                fetch_yuc_slots,
                match_and_apply,
                previous_season,
            )
        except ImportError:  # pragma: no cover
            from db.sync_airtimes import (
                fetch_bili_slots,
                fetch_yuc_slots,
                match_and_apply,
                previous_season,
            )

        # 上季也要抓：跨季连载的番（24 集分两季播）时间表还挂在上一季的页面里
        slots: list = []
        loaders = [("B站", fetch_bili_slots)]
        for season in (target_season, previous_season(target_season)):
            loaders.append((f"yuc {season}", lambda s=season: fetch_yuc_slots(s)))
        for label, loader in loaders:
            try:
                got = loader()
            except Exception as exc:  # noqa: BLE001 - 上游抽风不该拖垮整轮
                say(f"    {label} 时间表失败：{type(exc).__name__}: {exc}")
                continue
            slots.extend(got)
            say(f"    {label} {len(got)} 条")
        if slots:
            try:
                air_stat = match_and_apply(slots, dry_run=False)
            except Exception as exc:  # noqa: BLE001
                stat["airtime_stat"] = {"error": f"{type(exc).__name__}: {exc}"}
                say(f"    写入失败：{type(exc).__name__}: {exc}")
            else:
                stat["airtime_stat"] = air_stat
                say(f"    匹配 {air_stat['matched']} 部，写入 {air_stat['updated']} 部")

    mark_ran(day)
    say(f"[完成] {day} 番剧数据已更新")
    return stat


def main() -> int:
    parser = argparse.ArgumentParser(description="每日番剧数据更新（当季补番 + 集数 + 封面 + hero 大图 + 缩略图）")
    parser.add_argument("--season", help="指定季度，如 2026Q4；默认按当前季度")
    parser.add_argument("--skip-season", action="store_true", help="不拉当季新番")
    parser.add_argument("--skip-episodes", action="store_true", help="不更新集数")
    parser.add_argument("--skip-covers", action="store_true", help="不下载封面")
    parser.add_argument("--skip-hero-covers", action="store_true", help="不下载首页 hero 高清图")
    parser.add_argument("--skip-thumbs", action="store_true", help="不生成列表缩略图")
    parser.add_argument("--skip-airtimes", action="store_true", help="不更新每周更新时间")
    parser.add_argument("--force", action="store_true", help="今天已跑过也重跑")
    parser.add_argument("--quiet", action="store_true", help="只输出错误")
    args = parser.parse_args()

    print("=" * 62)
    print("每日番剧数据更新")
    print("=" * 62)
    stat = run_daily_update(
        season=args.season,
        skip_season=args.skip_season,
        skip_episodes=args.skip_episodes,
        skip_covers=args.skip_covers,
        skip_hero_covers=args.skip_hero_covers,
        skip_thumbs=args.skip_thumbs,
        skip_airtimes=args.skip_airtimes,
        force=args.force,
        quiet=args.quiet,
    )
    return 0 if not stat.get("skipped") or stat.get("skipped") == "today-done" else 1


if __name__ == "__main__":
    raise SystemExit(main())