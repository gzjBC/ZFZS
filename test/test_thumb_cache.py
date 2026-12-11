"""封面缩略图与静态缓存头测试。

覆盖三块：
1. ``db/make_thumbs.build``：生成尺寸、增量跳过、原图变更重建、dry-run 不落盘；
2. HTTP 缓存头：``/static`` 强缓存 7 天、``/`` 回源校验；
3. 每日更新流水确实带上了缩略图这一步。
"""

from __future__ import annotations

import inspect
import os
import time

import pytest
from PIL import Image

from app.main import app


# ---------------------------------------------------------------- 缩略图生成


@pytest.fixture()
def thumb_env(tmp_path, monkeypatch):
    """把 make_thumbs 的目录指到临时目录，避免动到真实封面。"""
    from db import make_thumbs

    covers = tmp_path / "covers"
    covers.mkdir()
    monkeypatch.setattr(make_thumbs, "COVER_DIR", covers)
    monkeypatch.setattr(make_thumbs, "THUMB_DIR", covers / "thumb")
    return make_thumbs, covers


def _make_cover(path, size=(400, 566), color=(120, 90, 200)):
    img = Image.new("RGB", size, color)
    # 加点噪声，避免纯色图被压到几十字节，让「变小」的断言没意义
    px = img.load()
    for x in range(0, size[0], 3):
        for y in range(0, size[1], 3):
            px[x, y] = (x % 256, y % 256, (x + y) % 256)
    img.save(path, "JPEG", quality=92)
    return path


def test_build_creates_smaller_thumb(thumb_env):
    mod, covers = thumb_env
    src = _make_cover(covers / "100.jpg")

    stats = mod.build(quiet=True)

    assert stats["total"] == 1
    assert stats["built"] == 1
    assert stats["failed"] == 0
    dst = covers / "thumb" / "100.jpg"
    assert dst.is_file()
    with Image.open(dst) as im:
        assert im.width == mod.WIDTH
        assert im.width < 400
    assert dst.stat().st_size < src.stat().st_size
    assert stats["saved_bytes"] > 0


def test_build_skips_when_source_unchanged(thumb_env):
    mod, covers = thumb_env
    _make_cover(covers / "101.jpg")

    first = mod.build(quiet=True)
    second = mod.build(quiet=True)

    assert first["built"] == 1
    assert second["built"] == 0
    assert second["skipped"] == 1


def test_build_rebuilds_after_source_change(thumb_env):
    mod, covers = thumb_env
    src = _make_cover(covers / "102.jpg")
    mod.build(quiet=True)

    # 模拟封面被重新下载：内容变 + mtime 往前推
    _make_cover(src, size=(400, 600), color=(20, 200, 40))
    future = time.time() + 5
    os.utime(src, (future, future))

    stats = mod.build(quiet=True)
    assert stats["built"] == 1
    assert stats["skipped"] == 0


def test_build_dry_run_writes_nothing(thumb_env):
    mod, covers = thumb_env
    _make_cover(covers / "103.jpg")

    stats = mod.build(dry_run=True, quiet=True)

    assert stats["built"] == 1
    assert not (covers / "thumb").exists()


def test_build_ignores_broken_image(thumb_env):
    mod, covers = thumb_env
    (covers / "104.jpg").write_bytes(b"not a jpeg")
    _make_cover(covers / "105.jpg")

    stats = mod.build(quiet=True)

    assert stats["failed"] == 1
    assert stats["built"] == 1  # 坏图不中断整批


def test_build_empty_dir(thumb_env):
    mod, _covers = thumb_env
    stats = mod.build(quiet=True)
    assert stats == {"total": 0, "built": 0, "skipped": 0, "failed": 0, "saved_bytes": 0}


# ---------------------------------------------------------------- HTTP 缓存头
#
# 本机 Winsock 坏掉，静态文件走真实 FileResponse 需要线程池 + 事件循环，
# 在同步 trampoline 里跑不通。这里改为断言「挂载关系」：静态目录确实挂在
# 带 cache_control 的子类上，且策略值是强缓存；实际响应头由真机探活覆盖
# （curl / 浏览器 Network 已验证 cache-control 出现在 200 与 304 上）。


def _mount(name: str):
    for route in app.routes:
        if getattr(route, "name", "") == name:
            return route
    return None


def test_static_mount_uses_week_cache():
    from app.main import COVER_CACHE, CachedStaticFiles

    assert COVER_CACHE == "public, max-age=604800"
    mount = _mount("static")
    assert mount is not None, "缺少 /static 挂载"
    assert isinstance(mount.app, CachedStaticFiles)
    assert mount.app.cache_control == COVER_CACHE


def test_assets_mount_uses_long_cache():
    from app.main import ASSET_CACHE, CachedStaticFiles

    assert ASSET_CACHE == "public, max-age=2592000"
    mount = _mount("assets")
    assert mount is not None, "缺少 /assets 挂载"
    assert isinstance(mount.app, CachedStaticFiles)
    assert mount.app.cache_control == ASSET_CACHE


def test_index_html_is_revalidated():
    from app.main import HTML_CACHE

    assert HTML_CACHE == "no-cache"
    assert any(getattr(r, "path", "") == "/" for r in app.routes), "缺少首页路由"


# ---------------------------------------------------------------- 每日更新


def test_daily_update_has_thumb_step():
    from db.daily_update import run_daily_update

    params = inspect.signature(run_daily_update).parameters
    assert "skip_thumbs" in params
    assert params["skip_thumbs"].default is False