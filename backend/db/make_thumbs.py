"""按 400px 原封面生成列表用缩略图（240px 宽），减少列表页流量。

为什么要单独一档：列表卡实际只显示 100~160px 宽，2x 屏也只要 240px；
拿 400px 原图（平均 49KB）去填 100px 的格子，一屏 40 张就多传 1.3MB。

产物：backend/static/covers/thumb/<id>.jpg（渐进式 JPEG，quality 78）
用法：
    $env:PYTHONPATH="F:\\science yjs\\work\\ZFJB\\backend"
    & "D:\\software\\anaconda3\\python.exe" backend/db/make_thumbs.py [--force] [--dry-run]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from PIL import Image

COVER_DIR = Path(__file__).resolve().parents[1] / "static" / "covers"
THUMB_DIR = COVER_DIR / "thumb"
WIDTH = 240
QUALITY = 78


def build(force: bool = False, dry_run: bool = False, quiet: bool = False) -> dict:
    """为缺少缩略图（或原图更新过）的封面补生成，返回统计。"""
    stats = {"total": 0, "built": 0, "skipped": 0, "failed": 0, "saved_bytes": 0}
    if not COVER_DIR.is_dir():
        return stats

    sources = [p for p in COVER_DIR.glob("*.jpg") if p.is_file()]
    stats["total"] = len(sources)
    if not sources:
        return stats

    if not dry_run:
        THUMB_DIR.mkdir(parents=True, exist_ok=True)

    for src in sources:
        dst = THUMB_DIR / src.name
        # 原图没变就不重做（比对 mtime），避免每天全量重压
        if not force and dst.exists() and dst.stat().st_mtime >= src.stat().st_mtime:
            stats["skipped"] += 1
            continue
        if dry_run:
            stats["built"] += 1
            continue
        try:
            with Image.open(src) as im:
                im = im.convert("RGB")
                if im.width > WIDTH:
                    height = round(im.height * WIDTH / im.width)
                    im = im.resize((WIDTH, height), Image.LANCZOS)
                im.save(dst, "JPEG", quality=QUALITY, optimize=True, progressive=True)
            stats["built"] += 1
            stats["saved_bytes"] += max(0, src.stat().st_size - dst.stat().st_size)
        except Exception as exc:  # noqa: BLE001 - 单张坏图不该中断整批
            stats["failed"] += 1
            if not quiet:
                print(f"[WARN] {src.name} 生成失败：{type(exc).__name__} {exc}")

    if not quiet:
        print(
            f"[OK]   缩略图：共 {stats['total']} 张 / 新建 {stats['built']} / "
            f"跳过 {stats['skipped']} / 失败 {stats['failed']} / "
            f"省下 {stats['saved_bytes'] / 1024:.0f} KB"
        )
    return stats


def main() -> int:
    parser = argparse.ArgumentParser(description="生成列表用封面缩略图")
    parser.add_argument("--force", action="store_true", help="忽略 mtime，全部重新生成")
    parser.add_argument("--dry-run", action="store_true", help="只统计不落盘")
    args = parser.parse_args()
    stats = build(force=args.force, dry_run=args.dry_run)
    return 1 if stats["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())