"""Bangumi 连通性自检：只读，不写库、不改数据。

用途：拿到 BANGUMI_TOKEN 后，确认「配置生效 + 上游可达 + 解析正确」。
国内多数网络直连 api.bgm.tv 会超时（浏览器能开是因为浏览器走系统代理），
此时在 .env 里配 BANGUMI_PROXY=http://127.0.0.1:7890 即可。

运行：
    cd backend
    python db/check_bangumi.py            # 只探测，不写库
    python db/check_bangumi.py --apply    # 探测并把这些更新真正写进库（会推进集数、生成提醒）

判定口径：
    - 打印 enabled / token 长度 / base_url，确认读的是 .env 而不是默认值；
    - 拉取库中可同步番剧的最新集数，逐条打印「库内 -> 上游」；
    - 任何一条都不改库（除非 --apply），可放心重复跑。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

# 本机 Winsock 异常时 import asyncio 会抛 WinError 10038（SQLAlchemy 间接依赖）。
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


def _apply_rows(db, rows) -> int:
    """把 upsert 行写进库（推进集数、按需生成提醒）。返回进程退出码。"""
    from app.services.sync import upsert_anime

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
        created += 1 if result.get("created") else 0
        updated += 0 if result.get("created") else 1
    db.commit()
    print(f"\n[已写入] 新建 {created} 部，更新 {updated} 部。集数变化会生成提醒（仅「在看」且进度落后的用户）。")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Bangumi 连通性自检（默认只读）")
    parser.add_argument("--apply", action="store_true", help="把拉到的更新写入库（会推进集数与生成提醒）")
    parser.add_argument("--limit", type=int, default=None, help="最多探测多少部番剧（默认取配置）")
    parser.add_argument(
        "--search",
        metavar="KEYWORD",
        help="只测搜索接口：按关键词搜番并打印结果（只读）。验证 token 是否有效用这个最快",
    )
    parser.add_argument(
        "--add",
        metavar="SUBJECT_ID",
        help="按 Bangumi subject id 精确拉取一部番（含集数，能算准已播集数与状态）；默认只读，加 --apply 才入库",
    )
    parser.add_argument(
        "--verify",
        action="store_true",
        help="逐条校验库里所有 bangumi 映射是否指向真实条目（只拉 subject 不拉集数，只读）",
    )
    args = parser.parse_args()

    from app.core.config import settings
    from app.core.db import SessionLocal
    from app.providers import bangumi
    from app.providers.base import ProviderError, ProviderUnavailable

    print("=" * 62)
    print("Bangumi 连通性自检")
    print("=" * 62)
    print(f"enabled      : {settings.bangumi_enabled}")
    print(f"token        : {'已配置（' + str(len(settings.bangumi_token)) + ' 字符）' if settings.bangumi_token else '未配置'}")
    print(f"base_url     : {settings.bangumi_base_url}")
    print(f"user_agent   : {settings.bangumi_user_agent}")
    print(f"max_subjects : {settings.bangumi_max_subjects}")
    print(f"proxy        : {settings.bangumi_proxy or '（直连）'}")
    print(f"full_keywords: {settings.bangumi_full_keywords or '（空，full 等同 incremental）'}")

    if not bangumi.is_available():
        print("\n[未启用] BANGUMI_ENABLED 或 BANGUMI_TOKEN 缺失，同步任务会按「没有数据」处理。")
        print("请检查 backend/.env。")
        return 2

    db = SessionLocal()
    try:
        if args.verify:
            import time

            from sqlalchemy import select

            from app.models.entities import Anime, AnimeExternalId
            from app.services.title_match import similarity

            mappings = db.execute(
                select(Anime.id, Anime.title, Anime.status, AnimeExternalId.external_id)
                .join(AnimeExternalId, AnimeExternalId.anime_id == Anime.id)
                .where(AnimeExternalId.provider == "bangumi")
                .order_by(Anime.id)
            ).all()
            print(f"\n[逐条校验] 共 {len(mappings)} 条映射（只拉 subject，不拉集数）")
            ok = bad = placeholder = 0
            with bangumi._client() as client:
                for anime_id, title, _status, ext in mappings:
                    ext_text = str(ext)
                    if not ext_text.isdigit():
                        print(f"  {anime_id:>3}  {title:<22} {ext_text:>10}  [占位符，未校准]")
                        placeholder += 1
                        continue
                    try:
                        subject = bangumi._get_json(client, f"/v0/subjects/{ext_text}")
                    except ProviderError as exc:
                        print(f"  {anime_id:>3}  {title:<22} {ext_text:>10}  [无效] {exc}")
                        bad += 1
                        time.sleep(0.35)
                        continue
                    upstream = str(bangumi._pick(subject, "name_cn", "name") or "?")
                    mark = "" if similarity(title, upstream) >= 0.5 else "   <- 标题差异大，建议核对"
                    print(f"  {anime_id:>3}  {title:<22} {ext_text:>10}  {upstream}{mark}")
                    ok += 1
                    time.sleep(0.35)
            print(f"\n[结论] 有效 {ok} 条 / 无效 {bad} 条 / 占位 {placeholder} 条")
            return 0

        if args.search:
            print(f"\n[搜索测试] 关键词：{args.search}")
            try:
                rows = bangumi.fetch_new_subjects(args.search)
            except ProviderUnavailable as exc:
                print(f"[未启用] {exc}")
                return 2
            except ProviderError as exc:
                print(f"[上游失败] {exc}")
                print("常见原因：token 过期/无效（401）、网络不通（国内直连 api.bgm.tv 常超时，需配 BANGUMI_PROXY）。")
                return 1
            if not rows:
                print("搜索成功，但没有命中结果（换个关键词试试）。")
                return 0
            print(f"搜索成功，命中 {len(rows)} 条：")
            for row in rows[:10]:
                ext = (row.get("external_ids") or {}).get("bangumi", "?")
                print(f"  - bangumi:{ext}  {row.get('title', '?')}  |  状态 {row.get('status', '?')}")
            print("\n[结论] token 有效、上游可达、解析正常。")
            return 0

        if args.add:
            subject_id = args.add.strip()
            print(f"\n[按 id 拉取] bangumi:{subject_id}")
            try:
                with bangumi._client() as client:
                    subject = bangumi._get_json(client, f"/v0/subjects/{subject_id}")
                    episodes = bangumi.fetch_episodes(client, subject_id)
            except ProviderError as exc:
                print(f"[上游失败] {exc}")
                print("常见原因：id 不存在（404）、token 无效（401）、网络不通（需配 BANGUMI_PROXY）。")
                return 1
            aired = bangumi.aired_count(episodes)
            row = bangumi.parse_subject(subject, aired=aired)
            if not row:
                print("[解析失败] 上游返回缺少 id / 标题，无法入库。")
                return 1
            print(f"  标题    : {row.get('title')}")
            print(f"  原名    : {row.get('title_orig') or '（与标题相同）'}")
            print(f"  类型    : {row.get('type') or '?'}")
            print(f"  总集数  : {row.get('total_episodes') or '?'}")
            print(f"  已播集数: {aired}（按 airdate <= 今天 统计）")
            print(f"  状态    : {row.get('status') or '（信息不足，不覆盖库里的值）'}")
            print(f"  开始放送: {row.get('broadcast_start_date') or '?'}")
            print(f"  评分    : {row.get('score') if row.get('score') is not None else '?'}")
            print(f"  封面    : {'有' if row.get('cover_url') else '无'}")
            print(f"  标签    : {', '.join(row.get('tags') or []) or '（无）'}")
            if not args.apply:
                print("\n[只读模式] 以上结果未写入库。确认无误后加 --apply 再跑一次。")
                return 0
            return _apply_rows(db, [row])

        targets = bangumi._targets(db, args.limit or settings.bangumi_max_subjects)
        print(f"\n可同步番剧: {len(targets)} 部（airing / upcoming / stalled 且已挂 bangumi 映射）")
        if not targets:
            print("库里没有可同步的番剧：先用内部接口补录几部并写 external_ids.bangumi，再跑本脚本。")
            print("也可以先用 --search 关键词 验证 token。")
            return 0

        placeholder = [ext for _aid, ext in targets if not ext.isdigit()]
        if placeholder:
            print(
                f"[注意] 其中 {len(placeholder)} 部的 external_id 不是纯数字"
                f"（如 {placeholder[0]}），是种子数据的占位符。"
            )
            print("       上游对这类 id 一律 404，真实联调请改用 --search 关键词，")
            print("       或走 full 模式（BANGUMI_FULL_KEYWORDS）把真实番剧搜进来。")

        print("\n开始拉取……")
        try:
            rows = bangumi.fetch_updates(db, limit=args.limit)
        except ProviderUnavailable as exc:
            print(f"\n[未启用] {exc}")
            return 2
        except ProviderError as exc:
            print(f"\n[上游失败] {exc}")
            print("常见原因：token 过期/无效（401）、网络不通（国内直连 api.bgm.tv 常超时，需配 BANGUMI_PROXY）。")
            return 1

        print(f"拉回 {len(rows)} 条：")
        for row in rows:
            ext = (row.get("external_ids") or {}).get("bangumi", "?")
            print(
                f"  - bangumi:{ext}  {row.get('title', '?')}"
                f"  |  上游已播 {row.get('current_episodes', '?')}"
                f"  |  状态 {row.get('status', '?')}"
                f"  |  总集数 {row.get('total_episodes', '?')}"
            )

        if not args.apply:
            print("\n[只读模式] 以上结果未写入库。确认无误后加 --apply 再跑一次。")
            return 0

        return _apply_rows(db, rows)
    finally:
        db.close()
        from app.core.db import engine

        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())