"""按季度把番剧补进库（走 Bangumi 按 air_date 搜索）。

背景：库里原来只有 27 部手工映射的番，最新一部停在 2023 年 10 月，
导致首页「新番速览」拿当季数据取不到、静默回退成全库高分，
看起来像「2026 年 10-12 月」区块里塞了 2021~2023 的番。

用法（在 backend 目录下）：
    python db/sync_season.py                    # 只同步当前季度（只读预览用 --dry-run）
    python db/sync_season.py --season 2026Q4    # 指定季度
    python db/sync_season.py --year 2026        # 整年四季
    python db/sync_season.py --year 2026 --dry-run   # 只打印会写入什么，不落库

安全保证
--------
- ``--dry-run`` 不写库；
- 已存在的番走 upsert 更新，但不覆盖 ``source='manual'`` 的人工录入记录；
- 只拉 TV / WEB，不把单集 OVA、剧场版塞进番剧库（可用 ``--platforms`` 放宽）。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

try:  # pragma: no cover - 网络受限机器的兼容补丁
    import asyncio  # noqa: F401
except OSError:  # pragma: no cover
    import types

    for _name in [m for m in list(sys.modules) if m == "asyncio" or m.startswith("asyncio.")]:
        del sys.modules[_name]
    _stub = types.ModuleType("_overlapped")
    _stub.__getattr__ = lambda name: type(name, (object,), {})
    sys.modules["_overlapped"] = _stub
    import asyncio  # noqa: F401


def _seasons_of_year(year: int) -> list[str]:
    return [f"{year}Q{q}" for q in (1, 2, 3, 4)]


def main() -> int:
    from app.core.config import settings
    from app.core.db import SessionLocal, engine
    from app.core.timeutil import current_quarter, is_valid_quarter

    parser = argparse.ArgumentParser(description="按季度补番（Bangumi）")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--season", help="单个季度，如 2026Q4")
    group.add_argument("--year", type=int, help="整年四季，如 2026")
    parser.add_argument("--dry-run", action="store_true", help="只预览，不写库")
    parser.add_argument("--platforms", default="TV,WEB", help="只拉这些形态，逗号分隔，默认 TV,WEB")
    parser.add_argument("--skip-covers", action="store_true",
                        help="跳过封面下载（默认写库后自动把新番封面下到 static/covers）")
    args = parser.parse_args()

    if args.season and not is_valid_quarter(args.season):
        print(f"[错误] --season 格式应为 2026Q4，收到：{args.season}")
        return 2
    seasons = [args.season] if args.season else (
        _seasons_of_year(args.year) if args.year else [current_quarter()]
    )

    platforms = tuple(p.strip().upper() for p in args.platforms.split(",") if p.strip())

    print("=" * 62)
    print("按季度补番" + ("（预览，不写库）" if args.dry_run else ""))
    print("=" * 62)
    print(f"enabled  : {settings.bangumi_enabled}")
    print(f"proxy    : {settings.bangumi_proxy or '（直连）'}")
    print(f"platforms: {', '.join(platforms)}")
    print(f"季度     : {', '.join(seasons)}")
    print()

    from app.providers import bangumi
    from app.providers.base import ProviderError, ProviderUnavailable

    total_created = total_updated = 0
    try:
        for season in seasons:
            try:
                rows = bangumi.fetch_season_subjects(season, platforms=platforms)
            except ProviderUnavailable as exc:
                print(f"[跳过] Bangumi 未启用：{exc}")
                return 1
            except ProviderError as exc:
                print(f"[失败] {season}：{exc}")
                continue

            print(f"--- {season}：拉到 {len(rows)} 部 ---")
            for row in rows[:8]:
                print(f"    {row.get('broadcast_start_date', '?')}  {row.get('title')}  "
                      f"{row.get('current_episodes', 0)}/{row.get('total_episodes') or '?'}  "
                      f"[{row.get('status')}]")
            if len(rows) > 8:
                print(f"    …… 其余 {len(rows) - 8} 部")

            if args.dry_run:
                continue

            from app.services import sync as sync_service

            db = SessionLocal()
            try:
                stat = sync_service.sync_season(db, season)
            finally:
                db.close()
            total_created += stat.get("created", 0)
            total_updated += stat.get("updated", 0)
            print(f"    写入：新增 {stat.get('created', 0)} 部，更新 {stat.get('updated', 0)} 部")
            print()

        if not args.dry_run:
            print("=" * 62)
            print(f"合计新增 {total_created} 部、更新 {total_updated} 部")

            # 封面必须紧跟同步落地：Bangumi 图床 lain.bgm.tv 国内直连超时，
            # 不同步下载的话前端就是一整片黑卡片（表现为「番剧看起来没数据」）。
            if args.skip_covers:
                print("封面：已跳过（--skip-covers）")
            else:
                from download_covers import download_all

                cover_stat = download_all(quiet=True)
                print(f"封面：待处理 {cover_stat['total']} 张，"
                      f"新下 {cover_stat['downloaded']}，失败 {cover_stat['failed']}，"
                      f"改路径 {cover_stat['relinked']}")
    finally:
        engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())