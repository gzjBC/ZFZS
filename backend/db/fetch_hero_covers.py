"""给首页 hero 下载高清封面。

列表卡片 100~180px 宽，400px 缩略图足够；但首页 hero 要铺到 940px 宽，
把 400px 的图拉上去就是一片模糊。这里按 Bangumi subject 详情重新取原图
（实测 1414×2000），压到宽 1200 存到 ``static/covers/large/<id>.jpg``。

前端 hero 优先用 large，没有时 onerror 回退到 400px 普通封面。

用法（在 backend 目录下）：
    python db/fetch_hero_covers.py --dry-run
    python db/fetch_hero_covers.py --top 8        # 当季评分前 8 部
    python db/fetch_hero_covers.py --force        # 已存在也重下
"""

from __future__ import annotations

import argparse
import io
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from sqlalchemy import select  # noqa: E402

from app.core.config import settings  # noqa: E402
from app.core.db import SessionLocal, engine  # noqa: E402
from app.core.timeutil import current_quarter  # noqa: E402
from app.models.entities import Anime, AnimeExternalId  # noqa: E402

LARGE_DIR = BACKEND_DIR / "static" / "covers" / "large"
_BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)
_TARGET_WIDTH = 1200
_QUALITY = 85


def _hero_candidates(db, top: int) -> list[tuple[int, str, str]]:
    """当季放送中按评分取前 N 部（与首页 pick_hero 口径一致）。"""
    from app.core.timeutil import quarter_end, quarter_start

    season = current_quarter()
    start = quarter_start(season).strftime("%Y-%m-%d")
    end = quarter_end(season).strftime("%Y-%m-%d")
    rows = db.execute(
        select(Anime.id, Anime.title, Anime.broadcast_start_date, AnimeExternalId.external_id)
        .join(AnimeExternalId, AnimeExternalId.anime_id == Anime.id)
        .where(
            AnimeExternalId.provider == "bangumi",
            Anime.is_available == 1,
            Anime.status == "airing",
            Anime.broadcast_start_date.is_not(None),
        )
        .order_by(Anime.score.is_(None), Anime.score.desc(), Anime.id.desc())
    ).all()

    picked: list[tuple[int, str, str]] = []
    for anime_id, title, start_date, external_id in rows:
        if not start <= str(start_date)[:10] <= end:
            continue
        picked.append((anime_id, title, str(external_id)))
        if len(picked) >= top:
            break
    return picked


def _get_with_retry(client, url: str, headers: dict, attempts: int = 3):
    """代理链路偶发 SSL EOF / 读超时，单次失败重试几次再算失败。"""
    import time

    last: object = "unknown"
    for attempt in range(attempts):
        try:
            resp = client.get(url, headers=headers)
            if resp.status_code < 500:
                return resp
            last = f"HTTP {resp.status_code}"
        except Exception as exc:  # noqa: BLE001 - 重试后仍失败才向上抛
            last = f"{type(exc).__name__}: {exc}"
        if attempt < attempts - 1:
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(str(last))


def fetch(top: int = 8, force: bool = False, dry_run: bool = False) -> dict:
    """返回 {'total', 'downloaded', 'skipped', 'failed'}。"""
    import httpx
    from PIL import Image

    stat = {"total": 0, "downloaded": 0, "skipped": 0, "failed": 0}
    if not settings.bangumi_enabled:
        # 测试套件把上游关掉；这里也必须跟着跳过，否则跑测试会真的去联网
        print("Bangumi 未启用，跳过 hero 高清图")
        stat["disabled"] = True
        return stat
    LARGE_DIR.mkdir(parents=True, exist_ok=True)

    db = SessionLocal()
    try:
        candidates = _hero_candidates(db, top)
        stat["total"] = len(candidates)
        print(f"hero 候选 {len(candidates)} 部")
        if dry_run:
            for anime_id, title, ext in candidates:
                mark = "已有" if (LARGE_DIR / f"{anime_id}.jpg").is_file() else "待下载"
                print(f"  {anime_id:4} {title[:24]:26} bgm={ext:8} {mark}")
            return stat

        with httpx.Client(proxy=settings.bangumi_proxy or None, timeout=40,
                          follow_redirects=True) as client:
            for anime_id, title, ext in candidates:
                target = LARGE_DIR / f"{anime_id}.jpg"
                if target.is_file() and target.stat().st_size > 0 and not force:
                    stat["skipped"] += 1
                    continue
                try:
                    meta = _get_with_retry(
                        client,
                        f"{settings.bangumi_base_url}/v0/subjects/{ext}",
                        {"User-Agent": settings.bangumi_user_agent},
                    )
                    if meta.status_code != 200:
                        print(f"  {anime_id} {title[:16]} 详情 HTTP {meta.status_code}")
                        stat["failed"] += 1
                        continue
                    large = ((meta.json() or {}).get("images") or {}).get("large")
                    if not large:
                        print(f"  {anime_id} {title[:16]} 无 large 图")
                        stat["failed"] += 1
                        continue
                    img_resp = _get_with_retry(client, large, {"User-Agent": _BROWSER_UA})
                    if img_resp.status_code >= 400 or not img_resp.content:
                        print(f"  {anime_id} {title[:16]} 图片 HTTP {img_resp.status_code}")
                        stat["failed"] += 1
                        continue
                    image = Image.open(io.BytesIO(img_resp.content)).convert("RGB")
                    if image.width > _TARGET_WIDTH:
                        ratio = _TARGET_WIDTH / image.width
                        image = image.resize(
                            (_TARGET_WIDTH, int(image.height * ratio)), Image.LANCZOS
                        )
                    image.save(target, "JPEG", quality=_QUALITY, optimize=True)
                    stat["downloaded"] += 1
                    print(f"  {anime_id} {title[:16]:18} {image.width}x{image.height} "
                          f"{target.stat().st_size // 1024}KB")
                except Exception as exc:  # noqa: BLE001 - 单张失败不影响整批
                    print(f"  {anime_id} {title[:16]} 失败 {type(exc).__name__}: {exc}")
                    stat["failed"] += 1
        return stat
    finally:
        db.close()
        engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="下载首页 hero 高清封面")
    parser.add_argument("--top", type=int, default=8, help="取当季评分前 N 部，默认 8")
    parser.add_argument("--force", action="store_true", help="已存在也重下")
    parser.add_argument("--dry-run", action="store_true", help="只看候选")
    args = parser.parse_args(argv)

    stat = fetch(top=args.top, force=args.force, dry_run=args.dry_run)
    print(f"共 {stat['total']} 部：新下 {stat['downloaded']} / 已有 {stat['skipped']} / 失败 {stat['failed']}")
    return 0 if not stat["failed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())