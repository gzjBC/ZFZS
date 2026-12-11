"""把库里 ``demo-*`` 占位 external_id 校准成真实 Bangumi subject id。

背景：种子数据写的是 ``demo-0001`` 这类占位符，上游对非数字 id 一律 404，
所以 ``incremental`` 同步在真实库里等于没接上。

用法（在 backend 目录下）：
    python db/calibrate_external_ids.py                  # 只读，打印对照表
    python db/calibrate_external_ids.py --threshold 0.9  # 收紧阈值，少写几条但更稳
    python db/calibrate_external_ids.py --only 7         # 只处理 anime id=7
    python db/calibrate_external_ids.py --apply          # 写回

安全保证
--------
- 默认只读，``--apply`` 才写；
- 低置信度不写（默认阈值 0.85），低分项会在表里标 ``[跳过]`` 并给出原因；
- 目标 id 已被别的番剧占用时不写，避免撞 ``UNIQUE(provider, external_id)``；
- 写回只改 ``external_id`` 一个字段，不动标题、集数、状态。
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
import time
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

# 本机 Winsock / 网络受限时 import asyncio 会抛 WinError 10038（SQLAlchemy 间接依赖）。
# 仅在失败时打补丁，正常机器完全不触发。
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


def load_rows(db_path: Path) -> list[dict]:
    """只读打开，取出所有挂了 bangumi 映射的番剧。"""
    uri = "file:" + db_path.as_posix().replace(" ", "%20") + "?mode=ro"
    con = sqlite3.connect(uri, uri=True)
    try:
        rows = con.execute(
            """
            SELECT a.id, a.title, a.type, a.broadcast_start_date, a.status, e.external_id
            FROM animes a
            JOIN anime_external_ids e ON e.anime_id = a.id
            WHERE e.provider = 'bangumi'
            ORDER BY a.id
            """
        ).fetchall()
    finally:
        con.close()
    return [
        {
            "anime_id": int(r[0]),
            "title": r[1],
            "type": r[2],
            "start_date": r[3],
            "status": r[4],
            "external_id": str(r[5]),
        }
        for r in rows
    ]


def write_updates(db_path: Path, updates: list[tuple[int, str]]) -> int:
    con = sqlite3.connect(db_path.as_posix())
    try:
        with con:
            for anime_id, new_external_id in updates:
                con.execute(
                    "UPDATE anime_external_ids SET external_id = ? "
                    "WHERE anime_id = ? AND provider = 'bangumi'",
                    (new_external_id, anime_id),
                )
    finally:
        con.close()
    return len(updates)


def search_with_fallback(bangumi, title: str) -> list[dict]:
    """整标题搜一次，空了再退化关键词重试。"""
    from app.services.title_match import fallback_keywords

    attempts = [title] + fallback_keywords(title)
    for keyword in attempts:
        rows = bangumi.fetch_new_subjects(keyword)
        if rows:
            return rows
    return []


def main() -> int:
    parser = argparse.ArgumentParser(description="把 demo-* 占位 external_id 校准成真实 Bangumi id（默认只读）")
    parser.add_argument("--apply", action="store_true", help="真正写回数据库")
    parser.add_argument("--threshold", type=float, default=0.95, help="低于该置信度不写（默认 0.95）")
    parser.add_argument("--limit", type=int, default=None, help="最多处理多少部（调试用）")
    parser.add_argument("--only", type=int, default=None, help="只处理某个 anime id")
    parser.add_argument(
        "--explain",
        action="store_true",
        help="对低于阈值的项打印 Top5 候选明细（id / 分数 / 标题 / 类型 / 日期），用于人工定 id",
    )
    parser.add_argument(
        "--pin",
        action="append",
        metavar="ANIME_ID=SUBJECT_ID",
        help="人工指定映射，可重复：--pin 7=363570 --pin 26=253333；指定的项跳过搜索直接写",
    )
    parser.add_argument("--sleep", type=float, default=0.35, help="每次搜索间隔秒数，防触发上游限流")
    args = parser.parse_args()

    from app.core.config import settings
    from app.providers import bangumi
    from app.providers.base import ProviderError
    from app.services.title_match import pick_best, score_candidate, year_of

    if not bangumi.is_available():
        print("[未启用] BANGUMI_ENABLED 或 BANGUMI_TOKEN 缺失，请先检查 backend/.env。")
        return 2

    db_path = settings.db_file
    if not db_path.exists():
        print(f"[找不到库] {db_path}")
        return 2

    rows = load_rows(db_path)
    placeholders = [r for r in rows if not r["external_id"].isdigit()]
    taken = {r["external_id"] for r in rows if r["external_id"].isdigit()}

    targets = placeholders
    if args.only is not None:
        targets = [r for r in targets if r["anime_id"] == args.only]
    if args.limit:
        targets = targets[: args.limit]

    print("=" * 88)
    print("external_id 校准（占位符 → 真实 Bangumi subject id）")
    print("=" * 88)
    print(f"库           : {db_path}")
    print(f"总番剧       : {len(rows)} 部，其中占位符 {len(placeholders)} 部")
    print(f"本次处理     : {len(targets)} 部")
    print(f"阈值         : {args.threshold}")
    print(f"模式         : {'写入' if args.apply else '只读'}")
    print()

    if not targets:
        print("没有需要处理的占位符。")
        return 0

    updates: list[tuple[int, str]] = []
    skipped: list[str] = []

    pins: dict[int, str] = {}
    for spec in args.pin or []:
        raw_anime, _, raw_subject = spec.partition("=")
        if not raw_anime.strip().isdigit() or not raw_subject.strip().isdigit():
            print(f"[参数错误] --pin 需要 ANIME_ID=SUBJECT_ID，收到 {spec!r}")
            return 2
        pins[int(raw_anime.strip())] = raw_subject.strip()

    print(f"{'id':>4}  {'库里标题':<24} {'->':<3}{'bangumi':>9}  {'分数':>5}  匹配 / 说明")
    print("-" * 88)

    for index, item in enumerate(targets, 1):
        title = str(item["title"])

        if item["anime_id"] in pins:
            pinned = pins[item["anime_id"]]
            if pinned in taken:
                print(f"{item['anime_id']:>4}  {title:<24} {'->':<3}{pinned:>9}  {'-':>5}  [跳过] pin 的 id 已被占用")
                skipped.append(f"id={item['anime_id']} pin 冲突 {pinned}")
            else:
                taken.add(pinned)
                updates.append((item["anime_id"], pinned))
                print(f"{item['anime_id']:>4}  {title:<24} {'->':<3}{pinned:>9}  {'pin':>5}  人工指定")
            continue

        try:
            candidates = search_with_fallback(bangumi, title)
        except ProviderError as exc:
            print(f"{item['anime_id']:>4}  {title:<24} {'->':<3}{'-':>9}  {'-':>5}  上游失败：{exc}")
            skipped.append(f"id={item['anime_id']} 上游失败")
            continue
        except Exception as exc:  # noqa: BLE001 - 单条失败不该中断整批
            print(f"{item['anime_id']:>4}  {title:<24} {'->':<3}{'-':>9}  {'-':>5}  异常：{exc}")
            skipped.append(f"id={item['anime_id']} 异常")
            continue

        if not candidates:
            print(f"{item['anime_id']:>4}  {title:<24} {'->':<3}{'-':>9}  {'-':>5}  搜索无结果")
            skipped.append(f"id={item['anime_id']} 无结果")
            continue

        best, score, notes = pick_best(
            title,
            candidates,
            query_type=item["type"],
            query_year=year_of(item["start_date"]),
        )
        new_id = str(((best or {}).get("external_ids") or {}).get("bangumi", ""))
        matched_title = str((best or {}).get("title", "?"))

        if args.explain and score < args.threshold:
            ranked = sorted(
                (
                    (
                        score_candidate(
                            title, cand, query_type=item["type"], query_year=year_of(item["start_date"])
                        )[0],
                        cand,
                    )
                    for cand in candidates
                ),
                key=lambda pair: pair[0],
                reverse=True,
            )[:5]
            for cand_score, cand in ranked:
                cid = ((cand.get("external_ids") or {}).get("bangumi", "?"))
                print(
                    f"        · {cid:>8}  {cand_score:>5.2f}  {cand.get('title', '?')}"
                    f"  [{cand.get('type') or '?'} {str(cand.get('broadcast_start_date') or '')[:10]}]"
                )

        reason = "、".join(notes) if notes else "标题匹配"
        if not new_id:
            print(f"{item['anime_id']:>4}  {title:<24} {'->':<3}{'-':>9}  {score:>5.2f}  候选缺 id，跳过")
            skipped.append(f"id={item['anime_id']} 候选缺 id")
        elif score < args.threshold:
            print(f"{item['anime_id']:>4}  {title:<24} {'->':<3}{new_id:>9}  {score:>5.2f}  [跳过] {reason}｜{matched_title}")
            skipped.append(f"id={item['anime_id']} 置信度 {score:.2f} < {args.threshold}")
        elif new_id in taken:
            print(f"{item['anime_id']:>4}  {title:<24} {'->':<3}{new_id:>9}  {score:>5.2f}  [跳过] 该 id 已被别的番占用")
            skipped.append(f"id={item['anime_id']} 目标 id {new_id} 冲突")
        else:
            taken.add(new_id)
            updates.append((item["anime_id"], new_id))
            print(f"{item['anime_id']:>4}  {title:<24} {'->':<3}{new_id:>9}  {score:>5.2f}  {matched_title}")

        if index < len(targets) and args.sleep > 0:
            time.sleep(args.sleep)

    print("-" * 88)
    print(f"可写回 {len(updates)} 条，跳过 {len(skipped)} 条")
    if skipped:
        for line in skipped[:20]:
            print(f"  · {line}")
        if len(skipped) > 20:
            print(f"  · ……另有 {len(skipped) - 20} 条")

    if not args.apply:
        print("\n[只读模式] 未写入数据库。确认对照表无误后加 --apply 再跑一次。")
        return 0

    if not updates:
        print("\n没有可写回的条目。")
        return 0

    written = write_updates(db_path, updates)
    print(f"\n[已写入] {written} 条 external_id 已更新。")
    print("下一步：python db/check_bangumi.py   # 走 incremental，看集数是否被真实推进")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())