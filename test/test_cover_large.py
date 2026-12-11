"""cover_large 字段：只有真存在高清封面时才下发地址。

背景（2026-12-11 用户报「图片怎么是这个不是番剧对应的封面」）：首页 hero 原来在前端
按路径规则拼 `/static/covers/large/<id>.jpg`，但高清图只补过 8 部，其余每部都在首屏
先打一次必定 404 的请求；而 404 又会走全局图片兜底，用一部演示番的封面顶上，于是
三张卡显示成同一张不相干的图。改成后端确认文件存在才给地址。
"""

import pytest

from app.schemas import dto
from app.schemas.dto import anime_brief, cover_large_url, scan_large_covers


@pytest.fixture(autouse=True)
def _reset_cache():
    dto._LARGE_COVER_IDS = None
    yield
    dto._LARGE_COVER_IDS = None


def test_scan_only_digit_jpg(tmp_path):
    folder = tmp_path / "large"
    folder.mkdir()
    (folder / "7.jpg").write_bytes(b"x")
    (folder / "8.JPG").write_bytes(b"x")
    (folder / "9.png").write_bytes(b"x")
    (folder / "cover-a.jpg").write_bytes(b"x")
    assert scan_large_covers(folder) == {7, 8}


def test_scan_missing_dir_returns_empty(tmp_path):
    assert scan_large_covers(tmp_path / "not-here") == set()


def test_cover_large_url_none_when_absent(monkeypatch):
    monkeypatch.setattr(dto, "_LARGE_COVER_IDS", set())
    assert cover_large_url(12345) is None


def test_cover_large_url_when_present(monkeypatch):
    monkeypatch.setattr(dto, "_LARGE_COVER_IDS", {18985})
    assert cover_large_url(18985) == "/static/covers/large/18985.jpg"
    assert cover_large_url(18986) is None


def test_anime_brief_carries_field(monkeypatch):
    monkeypatch.setattr(dto, "_LARGE_COVER_IDS", set())

    class _A:
        id = 424242
        title = "测试番"
        title_orig = None
        cover_url = "/static/covers/424242.jpg"
        type = "tv"
        status = "airing"
        total_episodes = 12
        current_episodes = 3
        broadcast_start_date = "2026-10-01"
        broadcast_weekday = 4
        broadcast_time = "13:00"
        score = None

    data = anime_brief(_A())
    assert data["cover_large"] is None
    assert data["cover_url"] == "/static/covers/424242.jpg"