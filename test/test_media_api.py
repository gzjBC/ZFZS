"""项目内看番契约与回归。"""

from __future__ import annotations

import asyncio
import io
import json
import sqlite3
import struct
from functools import cache

import av
import httpx
import pytest
from app.core.config import settings
from app.providers import mikan, mikan_search
from app.services import media
from conftest import TEST_DB, Client, _upsert_with_tags, app, create_anime, new_user


@cache
def _mp4_bytes() -> bytes:
    """生成可解码的 H.264/AAC MP4，供扫描和视频接口共用。"""
    output = io.BytesIO()
    with av.open(output, "w", format="mp4") as container:
        stream = container.add_stream("libx264", rate=2)
        stream.codec_context.width = stream.codec_context.height = 64
        stream.codec_context.pix_fmt = "yuv420p"
        audio = container.add_stream("aac", rate=48000)
        audio.codec_context.layout = "mono"
        for value in range(12):
            frame = av.VideoFrame(64, 64, "yuv420p")
            for plane in frame.planes:
                plane.update(bytes([value * 16]) * plane.buffer_size)
            container.mux(stream.encode(frame))
        container.mux(stream.encode())
        for _ in range(12):
            samples = av.AudioFrame(format="fltp", layout="mono", samples=1024)
            samples.sample_rate = 48000
            samples.planes[0].update(bytes(samples.planes[0].buffer_size))
            container.mux(audio.encode(samples))
        container.mux(audio.encode())
    return output.getvalue()


@pytest.fixture
def library(user, tmp_path, monkeypatch):
    c, owner = user
    monkeypatch.setattr(settings, "media_owner_user_id", owner["id"])
    monkeypatch.setattr(settings, "media_root", str(tmp_path))
    monkeypatch.setattr(settings, "media_view_scope", "owner")
    anime_id = create_anime(
        {
            "title": "媒体测试作品",
            "status": "airing",
            "total_episodes": 12,
            "current_episodes": 8,
            "broadcast_start_date": "2026-12-01",
        }
    )
    return c, anime_id, tmp_path


def _prefix(anime_id):
    return f"/api/v1/media/animes/{anime_id}"


def _attach(client, anime_id, root, filename="媒体测试作品 S01E01.mp4", episode_no=1):
    video = root / filename
    video.write_bytes(_mp4_bytes())
    candidates = client.ok("GET", _prefix(anime_id) + "/candidates")["items"]
    token = next(row["candidate_token"] for row in candidates if row["file_name"] == filename)
    data = client.ok("PUT", _prefix(anime_id) + f"/episodes/{episode_no}", json={"candidate_token": token})
    return video, token, data["id"]


def test_scan_requires_confirmation_and_is_idempotent(library):
    c, anime_id, root = library
    prefix = _prefix(anime_id)
    (root / "媒体测试作品 S01E02.mp4.part").write_bytes(_mp4_bytes())
    (root / "媒体测试作品 S01E02.mp4").write_bytes(_mp4_bytes()[:-4])
    (root / "媒体测试作品 [01-12].mp4").write_bytes(_mp4_bytes())
    (root / "unknown.mp4").write_bytes(_mp4_bytes())
    (root / "媒体测试作品 S01E01.mp4").write_bytes(_mp4_bytes())
    candidates = c.ok("GET", prefix + "/candidates")["items"]
    assert len(candidates) == 3
    assert c.ok("GET", prefix)["episodes"] == []
    assert next(row for row in candidates if row["collection"])["suggested_episode"] is None
    assert next(row for row in candidates if row["file_name"] == "unknown.mp4")["suggested_anime"] is None
    identified = next(row for row in candidates if row["suggested_episode"] == 1)
    token = identified["candidate_token"]
    first = c.ok("PUT", prefix + "/episodes/1", json={"candidate_token": token})
    second = c.ok("PUT", prefix + "/episodes/1", json={"candidate_token": token})
    assert first == second
    assert len(c.ok("GET", prefix)["episodes"]) == 1
    assert str(root) not in str(c.ok("GET", prefix))


def test_scan_skips_preallocated_and_active_downloads(library):
    c, anime_id, root = library
    prefix = _prefix(anime_id)
    complete = _mp4_bytes()
    pos = complete.index(b"mdat")
    end = pos - 4 + struct.unpack_from(">I", complete, pos - 4)[0]
    for name, start in [("empty", pos + 4), ("part", pos + 4 + (end - pos - 4) // 2)]:
        (root / f"{name}.mp4").write_bytes(complete[:start] + bytes(end - start) + complete[end:])
    path = root / "finished.mp4"
    path.write_bytes(complete)
    rows = c.ok("GET", prefix + "/candidates")["items"]
    assert [row["file_name"] for row in rows] == [path.name]
    marker = root / (path.name + ".aria2")
    marker.touch()
    assert c.ok("GET", prefix + "/candidates")["items"] == []
    c.err(
        "PUT",
        prefix + "/episodes/1",
        http=409,
        code=1003,
        json={"candidate_token": rows[0]["candidate_token"]},
    )
    marker.unlink()
    assert len(c.ok("GET", prefix + "/candidates")["items"]) == 1


def test_owner_range_subtitles_and_file_moved(library):
    c, anime_id, root = library
    path, token, episode_id = _attach(c, anime_id, root)
    path.with_suffix(".vtt").write_bytes(b"WEBVTT\n")
    url = f"/api/v1/media/episodes/{episode_id}"
    outsider, _ = new_user()
    outsider.err("GET", _prefix(anime_id) + "/candidates", code=1002, http=404)
    outsider.err("GET", url + "/video", code=1002, http=404)
    outsider.err("PUT", url + "/progress", code=1002, http=404, json={"position_ms": 500, "revision": 1})
    Client().err("GET", url + "/video", code=1100, http=401)
    c.err(
        "PUT", _prefix(anime_id) + "/episodes/2", code=1003, http=409, json={"candidate_token": token + "x"}
    )

    async def check_streams():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://localhost", cookies=c.cookies
        ) as client:
            video = await client.get(url + "/video", headers={"Range": "bytes=0-7"})
            assert video.status_code == 206 and video.content == path.read_bytes()[:8]
            assert video.headers["content-type"] == "video/mp4"
            assert video.headers["content-range"] == f"bytes 0-7/{path.stat().st_size}"
            subtitle = await client.get(url + "/subtitle")
            assert subtitle.status_code == 200 and subtitle.content == b"WEBVTT\n"

    asyncio.run(check_streams())

    path.rename(root / "moved.mp4")
    c.err("GET", url + "/video", code=1002, http=404)
    assert not c.ok("GET", _prefix(anime_id))["episodes"][0]["available"]


def test_scope_all_shares_library_and_keeps_progress(library, monkeypatch):
    c, anime_id, root = library
    path, token, episode_id = _attach(c, anime_id, root)
    c.ok(
        "PUT",
        f"/api/v1/media/episodes/{episode_id}/progress",
        json={"position_ms": 1200, "revision": 1},
    )
    viewer, _ = new_user(prefix="mv")
    monkeypatch.setattr(settings, "media_view_scope", "all")

    view = viewer.ok("GET", _prefix(anime_id))
    assert [item["id"] for item in view["episodes"]] == [episode_id]
    assert view["episodes"][0]["position_ms"] == 0

    viewer.ok("PUT", _prefix(anime_id) + "/source", json={"source": "4132"})
    assert c.ok("GET", _prefix(anime_id))["mikan_id"] == 4132
    saved = viewer.ok(
        "PUT",
        f"/api/v1/media/episodes/{episode_id}/progress",
        json={"position_ms": 3000, "revision": 0},
    )
    assert saved == {"position_ms": 3000, "revision": 1}
    assert viewer.ok("GET", _prefix(anime_id))["episodes"][0]["position_ms"] == 3000
    assert c.ok("GET", _prefix(anime_id))["episodes"][0]["position_ms"] == 1200

    second = root / "媒体测试作品 S01E02.mp4"
    second.write_bytes(_mp4_bytes())
    scan = viewer.ok("GET", _prefix(anime_id) + "/candidates")
    token2 = next(row["candidate_token"] for row in scan["items"] if row["file_name"] == second.name)
    viewer.ok("PUT", _prefix(anime_id) + "/episodes/2", json={"candidate_token": token2})
    assert len(c.ok("GET", _prefix(anime_id))["episodes"]) == 2

    async def check_range():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://localhost", cookies=viewer.cookies
        ) as client:
            video = await client.get(
                f"/api/v1/media/episodes/{episode_id}/video", headers={"Range": "bytes=0-7"}
            )
            assert video.status_code == 206 and video.content == path.read_bytes()[:8]

    asyncio.run(check_range())


def test_resume_is_per_episode_and_does_not_change_track(library):
    c, anime_id, root = library
    track = c.ok("POST", "/api/v1/tracks", json={"anime_id": anime_id, "status": "wanted"})
    _, _, first = _attach(c, anime_id, root)
    _, _, second = _attach(c, anime_id, root, "媒体测试作品 S01E02.mp4", 2)
    url = f"/api/v1/media/episodes/{second}/progress"
    saved = c.ok("PUT", url, json={"position_ms": 4000, "revision": 1})
    assert saved == {"position_ms": 4000, "revision": 2}
    c.err("PUT", url, code=1003, http=409, json={"position_ms": 2000, "revision": 1})
    episodes = c.ok("GET", _prefix(anime_id))["episodes"]
    assert [(item["id"], item["position_ms"]) for item in episodes] == [(first, 0), (second, 4000)]
    actual = c.ok("GET", f"/api/v1/tracks/{track['id']}")
    assert actual["watched_episodes"] == 0 and actual["status"] == "wanted"


def test_reassociate_file_leaves_media_intact_and_resets_offset(library):
    c, anime_id, root = library
    first, _, episode_id = _attach(c, anime_id, root)
    c.ok("PUT", f"/api/v1/media/episodes/{episode_id}/progress", json={"position_ms": 2500, "revision": 1})
    replacement, _, again = _attach(c, anime_id, root, "another.mp4")
    assert episode_id == again
    assert first.is_file() and replacement.is_file()
    episode = c.ok("GET", _prefix(anime_id))["episodes"][0]
    assert episode["position_ms"] == 0 and episode["revision"] == 3


def test_mikan_versions_collection_and_cached_degradation(library, monkeypatch):
    c, anime_id, root = library
    _attach(c, anime_id, root)
    prefix = _prefix(anime_id)
    items = []
    titles = [
        "[Alpha] 示例 S01E01",
        "[Beta] 示例 [01]",
        "[Alpha] 示例 [01-12Fin]",
        "[Beta] 示例 S01E01+02",
        "[Beta] 示例 S01E01-E03",
        "[Beta] 示例 [01+02]",
    ]
    for i, title in enumerate(titles):
        items.append(f"""<item><title>{title}</title>
          <torrent xmlns="https://mikanani.me/0.1/"><pubDate>2026-12-10T12:00:00Z</pubDate></torrent>
          <enclosure type="application/x-bittorrent" length="123456" url="https://mikanani.me/Download/{i}.torrent"/>
        </item>""")
    feed = ("<rss><channel>" + "".join(items) + "</channel></rss>").encode()
    monkeypatch.setattr(mikan, "fetch_releases", lambda _: mikan.parse_feed(feed))
    c.err(
        "PUT",
        prefix + "/source",
        code=1001,
        json={"source": "https://example.com/RSS/Bangumi?bangumiId=4132"},
    )
    c.ok("PUT", prefix + "/source", json={"source": "https://mikanani.me/Home/Bangumi/4132"})
    ready = c.ok("GET", prefix + "/resources")
    assert ready["status"] == "ready"
    assert [(item["episode_no"], item["collection"], item["group"]) for item in ready["items"]] == [
        (1, False, "Alpha"),
        (1, False, "Beta"),
        (None, True, "Alpha"),
        (None, True, "Beta"),
        (None, True, "Beta"),
        (None, True, "Beta"),
    ]
    with sqlite3.connect(TEST_DB) as db:
        old_items = [dict(item) for item in ready["items"]]
        old_items[3].update(collection=False, episode_no=1)
        db.execute(
            "UPDATE media_sources SET releases_json=?, fetched_at='2000-01-01T00:00:00Z', "
            "attempted_at='2000-01-01T00:00:00Z' "
            "WHERE anime_id=?",
            (json.dumps(old_items), anime_id),
        )

    def timeout(_):
        raise httpx.ReadTimeout("mock timed out")

    monkeypatch.setattr(mikan, "fetch_releases", timeout)
    fallback = c.ok("GET", prefix + "/resources")
    assert fallback["status"] == "stale" and fallback["items"] == ready["items"]
    assert c.ok("GET", prefix)["episodes"][0]["available"]


def test_discover_sequel_uses_series_keyword_but_checks_external_id(library, monkeypatch):
    c, _, _ = library
    anime_id = _upsert_with_tags(
        {"title": "续作测试 第二季", "status": "completed", "broadcast_start_date": "2023-09-29"}, [], "750012"
    )
    queries = []

    def page(path, _limit, params=None):
        if path == "/Home/Search":
            queries.append(params["searchstr"])
            if queries[-1] != "续作测试":
                return "<html></html>"
            return '<a href="/Home/Bangumi/10">续作测试</a><a href="/Home/Bangumi/11">续作测试 第二季</a>'
        external = "750012" if path.endswith("/11") else "750011"
        return f'<p>Bangumi番组计划链接：<a href="https://bgm.tv/subject/{external}">Bangumi</a></p>'

    monkeypatch.setattr(mikan_search, "_prefix", page)
    result = c.ok("POST", _prefix(anime_id) + "/source/discover")
    assert queries[-2:] == ["续作测试 第二季", "续作测试"]
    assert result["status"] == "matched" and result["mikan_id"] == 11


def test_discover_binds_exact_external_id_among_seasons(library, monkeypatch):
    c, _, _ = library
    anime_id = _upsert_with_tags(
        {"title": "示例动画", "status": "airing", "broadcast_start_date": "2023-09-29"}, [], "400602"
    )

    def page(path, _limit, _params=None):
        if path == "/Home/Search":
            return "".join(f'<a href="/Home/Bangumi/{num}">示例动画</a>' for num in ids)
        external = "400602" if int(path.split("/")[-1]) in matching else "515759"
        return f'<p>Bangumi番组计划链接：<br /><a href="https://bgm.tv/subject/{external}">Bangumi</a></p>'

    monkeypatch.setattr(mikan_search, "_prefix", page)
    prefix = _prefix(anime_id) + "/source"
    ids = [3816, 3817, 3818, 3819, 3820, 3821, 3141]
    matching = {3816, 3141}
    with monkeypatch.context() as slow_search:
        times = iter([0.0, 26.0])
        slow_search.setattr(media, "monotonic", lambda: next(times))
        timed_out = c.ok("POST", prefix + "/discover")
        assert timed_out["status"] == "choose"
        assert [row["mikan_id"] for row in timed_out["candidates"]] == ids
    ambiguous = c.ok("POST", prefix + "/discover")
    assert ambiguous["status"] == "choose"
    assert [row["mikan_id"] for row in ambiguous["candidates"]] == ids
    matching.remove(3816)
    matched = c.ok("POST", prefix + "/discover")
    assert matched["status"] == "matched" and matched["mikan_id"] == 3141
    c.ok("PUT", prefix, json={"source": "4132"})
    bound = c.ok("POST", prefix + "/discover")
    assert bound["status"] == "bound" and bound["mikan_id"] == 4132


def test_discover_checks_public_feed_for_old_detail_and_leaves_ambiguous_unbound(library, monkeypatch):
    c, anime_id, _ = library
    duplicate = '<a href="/Home/Bangumi/21">媒体测试作品</a>'
    candidate = (
        '<a href="/Home/Bangumi/12"><span data-src="/images/Bangumi/202612/cover.jpg"></span>媒体测试作品</a>'
    )
    search = candidate + duplicate

    def page(path, _limit, _params=None):
        if path == "/Home/Search":
            return search
        if path == "/RSS/Bangumi":
            return "<rss><channel><title>Mikan Project - 媒体测试作品</title></channel>"
        raise httpx.ReadTimeout("fixture detail unavailable")

    monkeypatch.setattr(mikan_search, "_prefix", page)
    path = _prefix(anime_id) + "/source/discover"
    choose = c.ok("POST", path)
    assert choose["status"] == "choose"
    assert {item["mikan_id"] for item in choose["candidates"]} == {12, 21}
    assert c.ok("GET", _prefix(anime_id))["mikan_id"] is None
    search = candidate
    matched = c.ok("POST", path)
    assert matched["status"] == "matched" and matched["mikan_id"] == 12
