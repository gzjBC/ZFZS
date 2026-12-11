"""回填 animes.broadcast_weekday（每周更新日）。

背景：Bangumi 只给首播日期，没有"星期几"字段，早期同步因此全写成 null，
导致「按星期几分栏」「本周日历」都没数据可用。连续放送的番首播那天就是
每周更新日，所以直接用 broadcast_start_date 推 isoweekday（1=周一…7=周日）。

用法：
    python db/backfill_weekday.py            # 只补 null 的
    python db/backfill_weekday.py --force    # 全部按日期重算
    python db/backfill_weekday.py --dry-run  # 只看会改多少
"""

from __future__ import annotations

import argparse
import sys
from datetime import date, datetime
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from sqlalchemy import select  # noqa: E402

from app.core.db import SessionLocal  # noqa: E402
from app.models.entities import Anime  # noqa: E402


def _weekday_of(value) -> int | None:
    """把 broadcast_start_date（Date 或 'YYYY-MM-DD' 字符串）转成 1..7。"""
    if not value:
        return None
    if isinstance(value, datetime):
        return value.date().isoweekday()
    if isinstance(value, date):
        return value.isoweekday()
    try:
        return date.fromisoformat(str(value)[:10]).isoweekday()
    except ValueError:
        return None


def backfill(force: bool = False, dry_run: bool = False) -> dict:
    """返回 {'scanned', 'filled', 'skipped_no_date', 'unchanged'}。"""
    stats = {"scanned": 0, "filled": 0, "unchanged": 0, "skipped_no_date": 0}
    with SessionLocal() as db:
        rows = db.execute(select(Anime)).scalars().all()
        for anime in rows:
            stats["scanned"] += 1
            current = anime.broadcast_weekday
            if current and not force:
                stats["unchanged"] += 1
                continue
            wd = _weekday_of(anime.broadcast_start_date)
            if wd is None:
                stats["skipped_no_date"] += 1
                continue
            if current == wd:
                stats["unchanged"] += 1
                continue
            stats["filled"] += 1
            if not dry_run:
                anime.broadcast_weekday = wd
        if not dry_run:
            db.commit()
    return stats


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="回填番剧放送星期")
    parser.add_argument("--force", action="store_true", help="已有值也按首播日期重算")
    parser.add_argument("--dry-run", action="store_true", help="只统计不写库")
    args = parser.parse_args(argv)

    stats = backfill(force=args.force, dry_run=args.dry_run)
    tag = "[试算] " if args.dry_run else ""
    print(f"{tag}扫描 {stats['scanned']} 部 / 补写 {stats['filled']} / "
          f"无需改 {stats['unchanged']} / 无首播日期 {stats['skipped_no_date']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())