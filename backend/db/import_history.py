"""把 2000 年至今的番剧整库导进本地库。

走 ``GET /v0/subjects?type=2&limit=100&offset=N`` —— 这是 Bangumi 唯一支持
真翻页的列表接口（``POST /v0/search/subjects`` 的 limit/offset 都会被忽略，
一次只给 10 条，不适合全量）。实测：

* ``limit`` 上限 100（200 直接 400）；
* 返回里带 ``total``（当前 33,439 部动画，含 1990 年代与未播）；
* 按 id 升序，深翻（offset=29000）也稳定。

所以做法是「整库翻页 → 本地按开播年份过滤 → 批量 upsert」。默认排掉 ``nsfw``
（里番混进列表会污染筛选与首页）。进度按 offset 记在
``backend/.cache/import_history.json``，中断后只补没抓的页。

用法::

    python db/import_history.py --dry-run --max-pages 3    # 先看三页
    python db/import_history.py                            # 2000-01-01 → 今天
    python db/import_history.py --workers 4 --reset
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]  # backend/
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.core.db import SessionLocal  # noqa: E402
from app.core.timeutil import local_today  # noqa: E402
from app.providers import bangumi as bg  # noqa: E402
from app.services.sync import upsert_anime  # noqa: E402

PROGRESS = ROOT / ".cache" / "import_history.json"
ROWS_CACHE = ROOT / ".cache" / "import_history_rows.json"
FIRST_YEAR = 2000
PAGE_SIZE = 100  # 上游上限，200 会 400
OLD_ANIME_DAYS = 400  # 开播超过这个天数的一律按完结处理
COMMIT_EVERY = 400


# --------------------------------------------------------------------- 进度
def load_progress() -> dict:
    if not PROGRESS.is_file():
        return {"done_offsets": [], "updated_at": None}
    try:
        data = json.loads(PROGRESS.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"done_offsets": [], "updated_at": None}
    data.setdefault("done_offsets", [])
    return data


def save_progress(data: dict) -> None:
    PROGRESS.parent.mkdir(parents=True, exist_ok=True)
    data["updated_at"] = datetime.now().isoformat(timespec="seconds")
    PROGRESS.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def save_rows_cache(rows: list[Mapping]) -> None:
    """把抓到的原始条目落盘。入库失败时重跑直接读这里，不用再抓一遍。"""
    ROWS_CACHE.parent.mkdir(parents=True, exist_ok=True)
    ROWS_CACHE.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")


def load_rows_cache() -> list[Mapping]:
    if not ROWS_CACHE.is_file():
        return []
    try:
        data = json.loads(ROWS_CACHE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    return [x for x in data if isinstance(x, Mapping)] if isinstance(data, list) else []


def drop_rows_cache() -> None:
    try:
        ROWS_CACHE.unlink()
    except OSError:
        pass


# --------------------------------------------------------------------- 抓取
def fetch_page(offset: int, retries: int = 4) -> tuple[int, list, bool]:
    """抓一页。代理偶尔 SSL 抖动，单页重试 4 次；仍失败就交给下一轮补，不拖垮整轮。"""
    last: Exception | None = None
    for attempt in range(retries):
        try:
            with bg._client() as client:
                resp = client.get(f"/v0/subjects?type=2&limit={PAGE_SIZE}&offset={offset}")
                resp.raise_for_status()
                body = resp.json()
            data = body.get("data")
            return offset, (data if isinstance(data, list) else []), True
        except Exception as exc:  # noqa: BLE001 - httpx 各种网络异常都算一次失败
            last = exc
            time.sleep(1.0 * (attempt + 1))
    print(f"  [失败] offset={offset}: {type(last).__name__}: {last}")
    return offset, [], False


def fetch_total(retries: int = 4) -> int:
    last: Exception | None = None
    for attempt in range(retries):
        try:
            with bg._client() as client:
                resp = client.get(f"/v0/subjects?type=2&limit={PAGE_SIZE}&offset=0")
                resp.raise_for_status()
                body = resp.json()
            return int(body.get("total") or len(body.get("data") or []))
        except Exception as exc:  # noqa: BLE001
            last = exc
            time.sleep(1.0 * (attempt + 1))
    raise RuntimeError(f"取不到全库总数：{type(last).__name__}: {last}")


# --------------------------------------------------------------------- 入库
def _aired_for(raw: Mapping, total: int | None, today: date) -> int:
    """老番直接按总集数记完结；近一年的才按周更推算，避免历史番被算成几千集。"""
    start_text = str(raw.get("date") or "")[:10]
    if not start_text:
        return 0
    try:
        start = date.fromisoformat(start_text)
    except ValueError:
        return 0
    if start <= today - timedelta(days=OLD_ANIME_DAYS):
        return total or 0
    return bg._estimate_aired(start_text, total, today)


def in_range(raw: Mapping, first: date, last: date) -> bool:
    text = str(raw.get("date") or "")[:10]
    if len(text) != 10:
        return False
    try:
        day = date.fromisoformat(text)
    except ValueError:
        return False
    return first <= day <= last


def save_rows(rows: list[Mapping], today: date, dry_run: bool) -> tuple[int, int, int]:
    """返回 (新增, 更新, 跳过)。单条脏数据只跳过自己，不拖垮整轮。"""
    new = updated = skipped = 0
    if dry_run:
        return len(rows), 0, 0

    from sqlalchemy import select

    from app.models.entities import AnimeExternalId

    errors: list[str] = []
    with SessionLocal() as db:
        for idx, raw in enumerate(rows, 1):
            try:
                total = bg._positive_int(raw.get("eps")) or bg._positive_int(raw.get("total_episodes"))
                row = bg.parse_subject(raw, aired=_aired_for(raw, total, today), today=today)
                if not row:
                    skipped += 1
                    continue
                tags = row.pop("tags", None)
                ext = row.pop("external_ids", None)
                # TV/WEB→tv、OVA→ova、剧场版→movie；PV/动态漫等没确切形态的落 ova，
                # 免得这批短片挤进「TV」筛选
                row.setdefault("type", "ova")
                existed = bool(
                    ext
                    and db.scalar(
                        select(AnimeExternalId.id).where(
                            AnimeExternalId.provider == "bangumi",
                            AnimeExternalId.external_id == str(ext.get("bangumi")),
                        )
                    )
                )
                upsert_anime(db, anime_data=row, tags=tags, external_ids=ext, manual=False)
                if existed:
                    updated += 1
                else:
                    new += 1
            except Exception as exc:  # noqa: BLE001 - 单条失败只跳过自己
                db.rollback()
                skipped += 1
                if len(errors) < 20:
                    errors.append(f"{raw.get('id')}: {type(exc).__name__}: {exc}")
                continue
            if idx % COMMIT_EVERY == 0:
                db.commit()
        db.commit()
    for line in errors:
        print(f"  [跳过] {line}")
    return new, updated, skipped


# --------------------------------------------------------------------- 主流程
def run(args) -> int:
    if not bg.is_available():
        print("[错误] Bangumi 未启用或没有 BANGUMI_TOKEN（见 backend/.env）")
        return 2

    today = local_today()
    first = date(args.from_year, 1, 1)
    last = date(args.to_year, 12, 31) if args.to_year else today

    progress = load_progress()
    if args.reset:
        progress = {"done_offsets": [], "updated_at": None}
        save_progress(progress)
        drop_rows_cache()
    done = {int(x) for x in progress.get("done_offsets") or []}

    cached = load_rows_cache()
    if cached:
        # 抓取阶段已经走完、只是入库那一步失败过（或被人中断）：直接拿缓存入库，
        # 不再重新抓 335 页（一次 15 分钟，不该因为入库 bug 重来）。
        t0 = time.time()
        rows = cached
        print(f"[缓存] 用上次抓取的 {len(rows)} 部直接入库（跳过抓取）")
        new, updated, skipped = save_rows(rows, today, args.dry_run)
        print(
            f"[{'DRY' if args.dry_run else 'OK'}] 新增 {new} / 更新 {updated} / 跳过 {skipped} / "
            f"耗时 {(time.time()-t0)/60:.1f} 分钟（来自缓存）"
        )
        if not args.dry_run:
            drop_rows_cache()
        return 0

    t0 = time.time()
    total = fetch_total()
    offsets = list(range(0, total, PAGE_SIZE))
    if args.max_pages:
        offsets = offsets[: args.max_pages]
    todo = [o for o in offsets if o not in done]
    print(
        f"[计划] 全库 {total} 部 / {len(offsets)} 页；已抓 {len(offsets) - len(todo)} 页，"
        f"本轮 {len(todo)} 页 × {args.workers} 并发；收录 {first} ~ {last}"
    )

    kept: dict = {}
    fetched = 0
    new_marks = []
    failed: list[int] = []
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        for offset, data, ok in pool.map(fetch_page, todo):
            if not ok:
                failed.append(offset)
                continue
            fetched += len(data)
            for raw in data:
                if not isinstance(raw, Mapping):
                    continue
                if raw.get("nsfw") and not args.include_nsfw:
                    continue
                if not in_range(raw, first, last):
                    continue
                kept.setdefault(raw.get("id"), raw)
            new_marks.append(offset)
            done.add(offset)
            if len(new_marks) >= 20:
                if not args.dry_run:
                    progress["done_offsets"] = sorted(done)
                    save_progress(progress)
                new_marks = []
                print(
                    f"  … 已抓 {len(done)}/{len(offsets)} 页，命中 {len(kept)} 部，"
                    f"{time.time()-t0:.0f}s"
                )
    progress["done_offsets"] = sorted(done)
    if not args.dry_run:
        save_progress(progress)

    rows = list(kept.values())
    print(f"[抓取完成] 扫描 {fetched} 部，落在 {first.year}~{last.year} 且非 nsfw 的 {len(rows)} 部")
    if not args.dry_run:
        save_rows_cache(rows)
    new, updated, skipped = save_rows(rows, today, args.dry_run)
    print(
        f"[{'DRY' if args.dry_run else 'OK'}] 新增 {new} / 更新 {updated} / 跳过 {skipped} / "
        f"耗时 {(time.time()-t0)/60:.1f} 分钟"
    )
    if not args.dry_run:
        drop_rows_cache()
    if failed:
        print(f"[重跑] {len(failed)} 页抓取失败（已跳过，下次运行自动补）：{failed[:20]}{' …' if len(failed) > 20 else ''}")
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="全量导入 2000 年至今的番剧（Bangumi 列表翻页）")
    parser.add_argument("--from-year", type=int, default=FIRST_YEAR, help="起始年份，默认 2000")
    parser.add_argument("--to-year", type=int, help="截止年份，默认今年")
    parser.add_argument("--dry-run", action="store_true", help="只抓不写库")
    parser.add_argument("--workers", type=int, default=3, help="并发页数，默认 3")
    parser.add_argument("--max-pages", type=int, help="只抓前 N 页（调试用）")
    parser.add_argument("--include-nsfw", action="store_true", help="连 nsfw 内容一起收（默认排除）")
    parser.add_argument("--reset", action="store_true", help="清空进度重跑")
    return run(parser.parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())