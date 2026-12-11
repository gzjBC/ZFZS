"""把 Bangumi 封面图下载到 backend/static/covers，并把 cover_url 改成本地路径。

背景：Bangumi 的图床 ``lain.bgm.tv`` 在国内直连不可达（实测 ConnectTimeout），
前端直接引用会出现「一片黑卡片」。后端走代理把图下到本地一次，之后秒开。

用法（在 backend 目录下）：
    python db/download_covers.py --dry-run     # 只看要下多少张
    python db/download_covers.py               # 真下（默认 r/400 缩略图，约 40KB/张）
    python db/download_covers.py --size 800    # 换更大尺寸
    python db/download_covers.py --force       # 已下载过的也重下

说明
----
- 只处理 ``cover_url`` 指向 lain.bgm.tv 且本地还没有文件的记录；
- 下载成功才改 ``cover_url`` 为 ``/static/covers/<anime_id>.jpg``，失败保持原样（不会写坏）；
- 单张失败只记 warning，不中断。
"""

from __future__ import annotations

import argparse
import sys
import time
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

COVER_DIR = BACKEND_DIR / "static" / "covers"
_CDN_PREFIX = "https://lain.bgm.tv"
# 图床对非浏览器 UA 直接回 403（实测 urllib 默认 UA 与项目 UA 都可能被拦），
# 这里固定用桌面 Chrome UA 取图；只影响图片请求，不影响 Bangumi API 的 UA 规范。
_BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)


def _shrink(url: str, size: int | None) -> str:
    """把原图 URL 换成指定宽度的缩略图（原图 500KB，r/400 只有 43KB）。"""
    if not size:
        return url
    if "/pic/cover/" in url and "/r/" not in url:
        return url.replace(_CDN_PREFIX + "/pic/cover/", f"{_CDN_PREFIX}/r/{size}/pic/cover/")
    return url


def download_all(size: int = 400, force: bool = False, dry_run: bool = False,
                 quiet: bool = False, workers: int = 8) -> dict:
    """把库里 cover_url 还指向外网的番剧封面下到本地，并改写为 /static/covers/<id>.jpg。

    返回 ``{"total", "downloaded", "failed", "relinked"}``。幂等：已下载过的只改路径。
    同步脚本（sync_season.py）在写库后会直接调用它，避免新同步的番出现黑卡片。

    全量收录 1.9 万部后待下载量到万级，串行要跑两三个小时，所以改成多线程：
    httpx.Client 内部连接池是线程安全的，worker 只负责「下载 + 落盘」，
    改写 cover_url 统一回主线程做，避免 SQLAlchemy Session 跨线程。
    """
    import httpx
    from concurrent.futures import ThreadPoolExecutor, as_completed
    from sqlalchemy import select

    from app.core.config import settings
    from app.core.db import SessionLocal, engine
    from app.core.timeutil import now_iso
    from app.models.entities import Anime

    say = (lambda *a, **k: None) if quiet else print
    stat = {"total": 0, "downloaded": 0, "failed": 0, "relinked": 0}

    COVER_DIR.mkdir(parents=True, exist_ok=True)
    size = size or None

    db = SessionLocal()
    try:
        rows = db.execute(
            select(Anime.id, Anime.title, Anime.cover_url).where(Anime.cover_url.like("%lain.bgm.tv%"))
        ).all()
        todo = []
        for anime_id, title, cover in rows:
            target = COVER_DIR / f"{anime_id}.jpg"
            exists = target.is_file() and target.stat().st_size > 0 and not force
            todo.append((anime_id, title, cover, target, exists))
        stat["total"] = len(todo)

        say("=" * 62)
        say("下载 Bangumi 封面")
        say("=" * 62)
        say(f"待处理 {len(todo)} 张（已存在 {sum(1 for t in todo if t[4])} 张只需改路径），{workers} 线程")
        if dry_run:
            for anime_id, title, cover, target, exists in todo[:10]:
                say(f"  {anime_id:4} {title[:26]:28} {'已存在' if exists else '待下载'}")
            return stat

        ok = fail = relinked = 0
        headers = {"User-Agent": _BROWSER_UA}
        with httpx.Client(proxy=settings.bangumi_proxy or None, timeout=40, follow_redirects=True,
                          headers=headers) as client:
            def job(item):
                anime_id, _title, cover, target, exists = item
                if exists:
                    return anime_id, True
                url = _shrink(str(cover), size)
                # 并发一高图床会偶发拒绝 / 掐连接（28 线程实测成功率从 99% 掉到 50% 以下），
                # 单张重试一次就能把瞬时失败拉回来。
                for attempt in range(2):
                    try:
                        resp = client.get(url)
                        if resp.status_code < 400 and resp.content:
                            target.write_bytes(resp.content)
                            return anime_id, True
                    except Exception:  # noqa: BLE001 - 单张失败不影响整批
                        pass
                    if attempt == 0:
                        time.sleep(0.5)
                return anime_id, False

            done = 0
            with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
                futures = [pool.submit(job, item) for item in todo]
                for fut in as_completed(futures):
                    anime_id, success = fut.result()
                    done += 1
                    if success:
                        ok += 1
                        # 只改内存对象，commit 统一在下面批量做
                        anime = db.get(Anime, anime_id)
                        if anime is not None:
                            anime.cover_url = f"/static/covers/{anime_id}.jpg"
                            anime.updated_at = now_iso()
                            relinked += 1
                    else:
                        fail += 1
                    if done % 200 == 0:
                        db.commit()
                        say(f"  进度 {done}/{len(todo)}（成功 {ok}，失败 {fail}，{done*100//max(1,len(todo))}%）")
        db.commit()
        say("=" * 62)
        say(f"下载成功 {ok}，失败 {fail}，改路径 {relinked}")
        stat.update(downloaded=ok, failed=fail, relinked=relinked)
        return stat
    finally:
        db.close()
        engine.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(description="下载 Bangumi 封面到本地")
    parser.add_argument("--size", type=int, default=400, help="缩略图宽度，默认 400；传 0 用原图")
    parser.add_argument("--force", action="store_true", help="已存在也重下")
    parser.add_argument("--dry-run", action="store_true", help="只统计不下载")
    parser.add_argument("--workers", type=int, default=8, help="并发线程数，默认 8")
    args = parser.parse_args()
    download_all(size=args.size, force=args.force, dry_run=args.dry_run, workers=args.workers)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())