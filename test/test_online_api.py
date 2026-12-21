"""在线看番（M7）接口与核心规则测试。"""

from __future__ import annotations

import asyncio
import base64
import sqlite3
from urllib.parse import quote

import httpx
import pytest
from app.core.config import settings
from app.core.errors import AppError
from app.providers import embed_resolver, maccms, rule_engine
from app.services import online, online_net, online_proxy
from app.services.online_net import FetchResult
from conftest import TEST_DB, Client, create_anime, new_user

SEARCH_HTML = """
<html><body>
  <div class="result"><h3><a href="/anime/1">龙脊之上的剑士 第一季</a></h3></div>
  <div class="result"><h3><a href="/anime/2">龙脊之上的剑士 第二季</a></h3></div>
  <div class="result"><h3><a href="/anime/3"></a></h3></div>
</body></html>
"""
ENTRY_HTML = """
<html><body>
  <ul class="tabs"><li>线路2</li><li>线路1</li></ul>
  <div class="road">
    <a href="/ep/1">第1集</a>
    <a href="/ep/2">第2集</a>
    <a href="/ep/1">第1集</a>
  </div>
  <div class="road">
    <a href="/road2/ep/1">第1集</a>
  </div>
</body></html>
"""
EPISODE_HTML = """
<html><body><video src="https://cdn.example/index.m3u8"></video></body></html>
"""
ROAD2_EPISODE_HTML = """
<html><body><video src="https://cdn.example/road2.m3u8"></video></body></html>
"""

RULE = {
    "name": "测试规则",
    "version": "1.0",
    "type": "anime",
    "baseURL": "https://example.invalid",
    "searchURL": "https://example.invalid/search?q=@keyword",
    "searchList": "//div[@class='result']",
    "searchName": ".//h3/a",
    "searchResult": ".//h3/a",
    "chapterRoads": "//div[@class='road']",
    "chapterResult": ".//a",
    "videoURL": {"mode": "xpath", "value": "//video/@src"},
}


def fake_fetch(url, **kwargs):
    if "/search" in url:
        return FetchResult(200, {"content-type": "text/html; charset=utf-8"}, SEARCH_HTML.encode(), url)
    if url.endswith("/anime/1") or url.endswith("/anime/2"):
        return FetchResult(200, {"content-type": "text/html; charset=utf-8"}, ENTRY_HTML.encode(), url)
    if "/road2/ep/1" in url:
        return FetchResult(200, {"content-type": "text/html; charset=utf-8"}, ROAD2_EPISODE_HTML.encode(), url)
    if url.endswith("/ep/1") or url.endswith("/ep/2"):
        return FetchResult(200, {"content-type": "text/html; charset=utf-8"}, EPISODE_HTML.encode(), url)
    if "index.m3u8" in url or "manual.m3u8" in url or "road2.m3u8" in url:
        return FetchResult(
            200, {"content-type": "application/vnd.apple.mpegurl"}, b"#EXTM3U\n#EXTINF:10,\nseg.ts\n", url
        )
    if url.endswith("video.mp4"):
        return FetchResult(200, {"content-type": "video/mp4"}, b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64, url)
    return FetchResult(404, {}, b"", url)


@pytest.fixture
def env(monkeypatch):
    client, user = new_user(prefix="online")
    monkeypatch.setattr(settings, "online_enabled", True)
    monkeypatch.setattr(settings, "online_owner_user_id", user["id"])
    monkeypatch.setattr(settings, "online_view_scope", "owner")
    monkeypatch.setattr(settings, "online_rate_limit", 5000)
    monkeypatch.setattr(settings, "online_chapter_ttl", 600)
    monkeypatch.setattr(settings, "online_resolve_ttl", 300)
    monkeypatch.setattr(online_net, "validate_url", lambda url: url)
    monkeypatch.setattr(online_net, "fetch", fake_fetch)
    return client, user


def _setup(client: Client, *, rule: dict | None = None):
    anime_id = create_anime(
        {
            "title": "在线测试番",
            "status": "airing",
            "total_episodes": 12,
            "current_episodes": 2,
            "broadcast_start_date": "2026-12-01",
        }
    )
    imported = client.ok("POST", "/api/v1/online/rules/import", json={"rules": [rule or RULE]})
    rule_id = imported["items"][0]["id"]
    bound = client.ok(
        "PUT",
        f"/api/v1/online/animes/{anime_id}/binding",
        json={"rule_id": rule_id, "entry_url": "https://example.invalid/anime/1", "entry_title": "在线测试番"},
    )
    return anime_id, rule_id, bound


def test_online_rule_import_validation_and_search(env):
    client, _ = env
    imported = client.ok("POST", "/api/v1/online/rules/import", json={"rules": [RULE]})
    assert imported["imported"] == 1 and imported["failed"] == []
    assert imported["items"][0]["compat"] == "L2"

    bad = {**RULE, "name": "坏规则", "searchURL": "https://example.invalid/search"}
    result = client.ok("POST", "/api/v1/online/rules/import", json={"rules": [bad]})
    assert result["imported"] == 0
    assert result["failed"][0]["field"] == "searchURL"

    rule_id = imported["items"][0]["id"]
    searched = client.ok(
        "POST", f"/api/v1/online/rules/{rule_id}/search", json={"keyword": "龙脊之上的剑士"}
    )
    assert [row["title"] for row in searched["items"]] == ["龙脊之上的剑士 第一季", "龙脊之上的剑士 第二季"]
    tested = client.ok("POST", f"/api/v1/online/rules/{rule_id}/test", json={"keyword": "龙脊"})
    assert "rule_id" not in tested and len(tested["items"]) == 2
    listed = client.ok("GET", "/api/v1/online/rules")
    assert listed["items"][0]["last_test"]["ok"] is True


def test_online_search_tries_series_name_only_for_empty_sequel(env, monkeypatch):
    client, _ = env
    _, rule_id, _ = _setup(client)
    queries = []

    def lookup(rule, keyword):
        queries.append(keyword)
        return [{"title": "示例作品 第二季", "url": "https://example.invalid/2"}] if keyword == "示例作品" else []

    monkeypatch.setattr(rule_engine, "search", lookup)
    result = client.ok("POST", f"/api/v1/online/rules/{rule_id}/search", json={"keyword": "示例作品 第二季"})
    assert queries == ["示例作品 第二季", "示例作品"]
    assert result["items"][0]["title"] == "示例作品 第二季"


def test_online_rule_self_node_xpath_and_search(env):
    """searchName/searchResult 用 "." 指当前节点本身（Kazumi 官方 mutefun 即如此）。"""
    client, _ = env
    rule = {**RULE, "name": "自引用规则", "searchList": "//div[@class='result']//a",
            "searchName": ".", "searchResult": "."}
    imported = client.ok("POST", "/api/v1/online/rules/import", json={"rules": [rule]})
    assert imported["imported"] == 1 and imported["failed"] == []
    rule_id = imported["items"][0]["id"]
    searched = client.ok("POST", f"/api/v1/online/rules/{rule_id}/search", json={"keyword": "龙脊"})
    assert [row["title"] for row in searched["items"]] == ["龙脊之上的剑士 第一季", "龙脊之上的剑士 第二季"]
    assert searched["items"][0]["url"].endswith("/anime/1")


def test_online_rule_api_mode_without_config_is_rejected(env):
    """API 型规则现在走声明式适配层，缺 searchApiConfig 直接判无效。"""
    client, _ = env
    api_rule = {"name": "API 规则", "version": "1", "type": "anime", "searchMode": "api"}
    imported = client.ok("POST", "/api/v1/online/rules/import", json={"rules": [api_rule]})
    assert imported["items"] == []
    assert imported["failed"][0]["field"] == "searchApiConfig"


def test_online_bind_chapters_search_and_view(env):
    client, _ = env
    anime_id, rule_id, bound = _setup(client)
    assert bound["status"] == "ready"
    assert [ep["label"] for ep in bound["episodes"]] == ["第1集", "第2集"]
    assert bound["roads"] == [
        {"index": 0, "name": "线路1", "count": 2},
        {"index": 1, "name": "线路2", "count": 1},
    ]
    view = client.ok("GET", f"/api/v1/online/animes/{anime_id}")
    assert view["status"] == "ready"
    assert view["binding"]["rule_id"] == rule_id
    assert [ep["key"] for ep in view["episodes"]] == ["ep-1", "ep-2"]
    assert view["episodes"][0]["position_ms"] == 0 and view["episodes"][0]["watched"] is False
    detail = client.ok("GET", f"/api/v1/online/rules/{rule_id}")
    assert "config" in detail and "searchURL" in detail["config"]
    road = client.ok("GET", f"/api/v1/online/animes/{anime_id}?road=1")
    assert [ep["key"] for ep in road["episodes"]] == ["ep-1"]


def test_failed_rebind_keeps_previous_entry_and_empty_refresh_keeps_chapters(env, monkeypatch):
    client, _ = env
    anime_id, rule_id, bound = _setup(client)
    path = f"/api/v1/online/animes/{anime_id}"
    assert bound["episodes"][0]["source_page"] == "https://example.invalid/ep/1"
    monkeypatch.setattr(online_net, "fetch", lambda url, **kw: FetchResult(200, {}, b"<html>empty</html>", url))
    client.err("PUT", path + "/binding", code=2204, json={
        "rule_id": rule_id, "entry_url": "https://example.invalid/other", "entry_title": "另一季",
    })
    view = client.ok("GET", path + "?refresh=1")
    assert view["status"] == "stale"
    assert view["binding"]["entry_url"] == bound["binding"]["entry_url"]
    assert view["episodes"] == bound["episodes"]


def test_online_retry_bypasses_cache_and_old_player_cannot_save_to_new_rule(env, monkeypatch):
    client, _ = env
    anime_id, rule_id, _ = _setup(client)
    path = f"/api/v1/online/animes/{anime_id}/episodes/ep-1"
    client.ok("POST", path + "/resolve", json={})
    calls = []

    def fetch(url, **kwargs):
        calls.append(url)
        return fake_fetch(url, **kwargs)

    monkeypatch.setattr(online_net, "fetch", fetch)
    client.ok("POST", path + "/resolve", json={})
    assert not calls
    client.ok("POST", path + "/resolve", json={"refresh": True})
    assert any(url.endswith("/ep/1") for url in calls)
    client.err("PUT", path + "/progress", code=1003, http=409, json={
        "rule_id": rule_id + 1, "position_ms": 30000, "duration_ms": 100000, "revision": 0,
    })
    assert client.ok("GET", f"/api/v1/online/animes/{anime_id}")["episodes"][0]["position_ms"] == 0


def test_online_chapter_road_names(env):
    """chapterRoadNames：线路名按站点 tab 取，避免 DOM 顺序与 tab 顺序不一致（DM84 即如此）。"""
    client, _ = env
    rule = {**RULE, "name": "线路名规则", "chapterRoadNames": "//ul[@class='tabs']/li"}
    imported = client.ok("POST", "/api/v1/online/rules/import", json={"rules": [rule]})
    bad = {**rule, "name": "线路名坏规则", "chapterRoadNames": "li"}
    assert client.ok("POST", "/api/v1/online/rules/import", json={"rules": [bad]})["failed"][0]["field"] == "chapterRoadNames"

    anime_id = create_anime({"title": "线路名番", "status": "airing", "total_episodes": 2})
    client.ok(
        "PUT",
        f"/api/v1/online/animes/{anime_id}/binding",
        json={"rule_id": imported["items"][0]["id"], "entry_url": "https://example.invalid/anime/1", "entry_title": "线路名番"},
    )
    view = client.ok("GET", f"/api/v1/online/animes/{anime_id}")
    assert [road["name"] for road in view["roads"]] == ["线路2", "线路1"]


def test_online_resolve_rule_and_manual(env):
    client, _ = env
    anime_id, rule_id, _ = _setup(client)
    resolved = client.ok(
        "POST", f"/api/v1/online/animes/{anime_id}/episodes/ep-1/resolve", json={}
    )
    assert resolved["play_type"] == "hls"
    assert resolved["resolved_by"] == "rule"
    assert resolved["play_url"].startswith("/api/v1/online/play/")
    payload = online_proxy.read_token(resolved["play_url"].rsplit("/", 1)[-1])
    assert payload["rid"] == rule_id and payload["aid"] == anime_id and payload["ek"] == "ep-1"

    manual = client.ok(
        "POST",
        f"/api/v1/online/animes/{anime_id}/episodes/ep-2/resolve",
        json={"manual_url": "https://cdn.example/manual.m3u8"},
    )
    assert manual["resolved_by"] == "manual" and manual["play_type"] == "hls"


def test_online_road_switch_affects_resolve(env):
    """各线路分集 key 同名（都是 ep-1），切线路后解析必须用当前线路的分集地址。"""
    client, _ = env
    anime_id, _, _ = _setup(client)
    before = client.ok("POST", f"/api/v1/online/animes/{anime_id}/episodes/ep-1/resolve", json={})
    first = online_proxy.read_token(before["play_url"].rsplit("/", 1)[-1])
    assert "index.m3u8" in first["u"]

    switched = client.ok("GET", f"/api/v1/online/animes/{anime_id}?road=1")
    assert switched["binding"]["road_index"] == 1
    after = client.ok("POST", f"/api/v1/online/animes/{anime_id}/episodes/ep-1/resolve", json={})
    second = online_proxy.read_token(after["play_url"].rsplit("/", 1)[-1])
    assert "road2.m3u8" in second["u"]


def test_online_resolve_falls_back_to_next_road(env, monkeypatch):
    """当前线路解析失败时自动换下一条线路，并把线路切过去。"""
    client, _ = env
    anime_id, _, _ = _setup(client)

    def broken_fetch(url, **kwargs):
        if url.endswith("/ep/1") and "/road2/" not in url:
            return FetchResult(500, {}, b"", url)
        return fake_fetch(url, **kwargs)

    monkeypatch.setattr(online_net, "fetch", broken_fetch)
    data = client.ok("POST", f"/api/v1/online/animes/{anime_id}/episodes/ep-1/resolve", json={})
    assert data["fallback"] == {"from": 0, "to": 1, "from_name": "线路1", "to_name": "线路2"}
    token = online_proxy.read_token(data["play_url"].rsplit("/", 1)[-1])
    assert "road2.m3u8" in token["u"]
    view = client.ok("GET", f"/api/v1/online/animes/{anime_id}")
    assert view["binding"]["road_index"] == 1
    again = client.ok("POST", f"/api/v1/online/animes/{anime_id}/episodes/ep-1/resolve", json={})
    assert "fallback" not in again
    assert again["play_url"] == data["play_url"]

    # 两条线路都拿不到时才报错，并且说明试过几条线（换一部番避开上一步的解析缓存）。
    dead_anime, _, _ = _setup(client)

    def dead_fetch(url, **kwargs):
        if url.endswith("/ep/1"):
            return FetchResult(500, {}, b"", url)
        return fake_fetch(url, **kwargs)

    monkeypatch.setattr(online_net, "fetch", dead_fetch)
    failed = client.err(
        "POST",
        f"/api/v1/online/animes/{dead_anime}/episodes/ep-1/resolve",
        code=2202,
        json={},
    )
    assert "已自动尝试 2 条线路" in failed["message"]


MACCMS_PAGE = """<script>var player_aaaa={"flag":"play","encrypt":1,"from":"cyfunB",
"url":"%68%74%74%70%73%3A%2F%2Foss.example%2F01.m3u8"}</script>"""


def test_maccms_candidates_follow_parse_interface(monkeypatch):
    """苹果 CMS：URL 编码的地址交给站点解析接口，从解析页里取 m3u8。"""
    monkeypatch.setattr(online_net, "validate_url", lambda url: url)
    """苹果 CMS：URL 编码的地址交给站点解析接口，从解析页里取 m3u8。"""

    def fetch(url, headers=None):
        if "playerconfig.js" in url:
            body = (
                'MacPlayerConfig.player_list={"cyfunB":{"show":"B1","ps":"1",'
                '"parse":"https://player.example/?url="}};'
            )
            return FetchResult(200, {"content-type": "text/javascript"}, body.encode(), url)
        if url.startswith("https://player.example/?url="):
            body = '<script>var u="https://cdn.example/real.m3u8";</script>'
            return FetchResult(200, {"content-type": "text/html"}, body.encode(), url)
        return FetchResult(404, {}, b"", url)

    found = maccms.candidates(MACCMS_PAGE, "https://www.cyfz.org/vodplay/1-1-1.html", {}, fetch=fetch)
    # encrypt=1 的解码地址是真地址，必须排在解析页嗅到的地址前面
    assert found[0] == ("https://oss.example/01.m3u8", "maccms:direct")
    assert ("https://cdn.example/real.m3u8", "maccms:parse") in found

    def offline(url, headers=None):
        raise online_net.UpstreamError("连不上")

    # 解析接口不可用时不崩，退回 URL 解码后的直链（encrypt=1 本身就是明文地址）。
    assert maccms.candidates(MACCMS_PAGE, "https://www.cyfz.org/vodplay/1-1-1.html", {}, fetch=offline) == [
        ("https://oss.example/01.m3u8", "maccms:direct")
    ]

    direct = (
        '<script>var player_aaaa={"flag":"play","encrypt":1,"from":"X_1",'
        '"url":"%68%74%74%70%73%3A%2F%2Fcdn.example%2F02.m3u8"}</script>'
    )
    config = 'MacPlayerConfig.player_list={"X_1":{"show":"X.1","ps":"0","parse":""}};'

    def plain(url, headers=None):
        return FetchResult(200, {"content-type": "text/javascript"}, config.encode(), url)

    assert maccms.candidates(direct, "https://www.moonci.com/anime/272/play/1-1.html", {}, fetch=plain) == [
        ("https://cdn.example/02.m3u8", "maccms:direct")
    ]


def test_maccms_parse_page_drops_cross_site_ad_mp4(monkeypatch):
    """解析页里的跨域 mp4 多半是贴片广告：宁可这条线路失败，也不能播错内容。"""
    monkeypatch.setattr(online_net, "validate_url", lambda url: url)
    page_html = (
        '<script>var player_aaaa={"flag":"play","encrypt":2,"from":"cyfunC",'
        '"url":"%s"}</script>' % quote("https://www.cyfz.org/vodplay/abc/def", safe=":/")
    )
    config = 'MacPlayerConfig.player_list={"cyfunC":{"show":"C","ps":"1","parse":"https://player.example/ec.php?url="}};'
    ad = "https://consumer.huawei.com/content/dam/huawei-cbg-site/cn/mkt/pdp/phones/mate50-pro/video/tvc-video.mp4"
    real = "https://v.cdn-other.example/2026/jojo/ep1/index.m3u8"

    def fetch(url, headers=None):
        if "playerconfig.js" in url:
            return FetchResult(200, {"content-type": "text/javascript"}, config.encode(), url)
        if url.startswith("https://player.example/ec.php"):
            body = '<div><video src="%s"></video><script>var h="%s";</script></div>' % (ad, real)
            return FetchResult(200, {"content-type": "text/html"}, body.encode(), url)
        return FetchResult(404, {}, b"", url)

    found = maccms.candidates(page_html, "https://www.cyfz.org/vodplay/1-1-1.html", {}, fetch=fetch)
    urls = [url for url, _source in found]
    assert ad not in urls
    assert (real, "maccms:parse") in found


def test_maccms_parse_page_only_ads_yields_no_media(monkeypatch):
    """解析页里只有广告时，不把广告当候选。"""
    monkeypatch.setattr(online_net, "validate_url", lambda url: url)
    page_html = (
        '<script>var player_aaaa={"flag":"play","encrypt":1,"from":"cyfunC",'
        '"url":"%68%74%74%70%73%3A%2F%2Fwww.cyfz.org%2Fvodplay%2Fabc"}</script>'
    )
    config = 'MacPlayerConfig.player_list={"cyfunC":{"show":"C","ps":"1","parse":"https://player.example/ec.php?url="}};'
    ad = "https://consumer.huawei.com/content/dam/huawei-cbg-site/cn/mkt/pdp/phones/mate50-pro/video/tvc-video.mp4"

    def fetch(url, headers=None):
        if "playerconfig.js" in url:
            return FetchResult(200, {"content-type": "text/javascript"}, config.encode(), url)
        if url.startswith("https://player.example/ec.php"):
            body = '<script>var ad="%s";</script>' % ad
            return FetchResult(200, {"content-type": "text/html"}, body.encode(), url)
        return FetchResult(404, {}, b"", url)

    found = maccms.candidates(page_html, "https://www.cyfz.org/vodplay/1-1-1.html", {}, fetch=fetch)
    assert all(url != ad for url, _source in found)


def test_maccms_netdisk_id_is_not_a_direct_candidate(monkeypatch):
    """网盘线路把文件 ID 放在 url 里（tos-cn-i-xxx/uuid），拼成页面地址只会 404。"""
    monkeypatch.setattr(online_net, "validate_url", lambda url: url)
    page_html = (
        '<script>var player_aaaa={"flag":"play","encrypt":1,"from":"cyfunW",'
        '"url":"%74%6F%73%2D%63%6E%2D%69%2D%34%68%62%6B%66%74%34%34%62%6D%2F%38%66%38%35"}'
        "</script>"
    )
    config = 'MacPlayerConfig.player_list={"cyfunW":{"show":"W1","ps":"1","parse":"https://player.example/ec.php?url="}};'

    def fetch(url, headers=None):
        if "playerconfig.js" in url:
            return FetchResult(200, {"content-type": "text/javascript"}, config.encode(), url)
        return FetchResult(404, {}, b"", url)

    found = maccms.candidates(page_html, "https://www.cyfz.org/vodplay/1-1-1.html", {}, fetch=fetch)
    assert all(source != "maccms:direct" for _url, source in found)


def _encrypt2_page(target: str, from_key: str = "ndx") -> str:
    """造一条 encrypt=2 + base64(escape(明文)) 的播放页，形态与 7sefun 一致。"""
    encoded = base64.b64encode(quote(target, safe=":/").encode("utf-8")).decode("ascii")
    return (
        '<script>var player_aaaa={"flag":"play","encrypt":2,"from":"%s",'
        '"url":"%s"}</script>' % (from_key, encoded)
    )


def test_maccms_encrypt2_base64_recovers_direct_media():
    """encrypt=2 也可能是 base64(escape(明文))：能还原就直接当直链，不再绕解析接口。"""
    media = "https://mao6.example/d/file/abc/第01集.mp4"
    page = _encrypt2_page(media)

    def offline(url, headers=None):
        raise online_net.UpstreamError("连不上")

    assert maccms.decode_encrypted(quote(media, safe=":/")) == ""  # 不是 base64 就别乱还原
    assert maccms.candidates(page, "https://www.7sefun.top/vodplay/1-2-1.html", {}, fetch=offline) == [
        (media, "maccms:direct")
    ]


def test_maccms_encrypt2_dead_second_page_yields_nothing():
    """base64 解出的是二级播放页且已 404：不要把它当候选，交给上层换线路。"""
    page = _encrypt2_page("https://www.lmm85.com/play/7817_1_1.html", from_key="lmm")

    def not_found(url, headers=None):
        return FetchResult(404, {}, b"", url)

    assert maccms.candidates(page, "https://www.7sefun.top/vodplay/1-1-1.html", {}, fetch=not_found) == []


SEFUN_SEARCH_HTML = """
<html><body><div class="videos">
  <div class="video anim"><div class="video-time">10集全</div>
    <a class="video-wrapper" href="/voddetail/26976.html"><img src="/a.jpg" alt="x"></a>
    <div class="video-by">葬送的芙莉莲 第二季</div>
    <div class="video-name"></div></div>
  <div class="video anim"><div class="video-time">28集全</div>
    <a class="video-wrapper" href="/voddetail/32644.html"><img src="/b.jpg" alt="y"></a>
    <div class="video-by">葬送的芙莉莲</div>
    <div class="video-name"></div></div>
</div></body></html>
"""


def test_online_search_reads_card_title_from_block(monkeypatch):
    """搜索卡片标题在 div.video-by 里（链接本身没有文本），不能取成空标题或重复。"""
    rule = {
        "baseURL": "https://www.7sefun.top",
        "searchURL": "https://www.7sefun.top/vodsearch/@keyword----------1---.html",
        "searchList": "//div[contains(@class,'video') and contains(@class,'anim')]",
        "searchName": ".//div[contains(@class,'video-by')][1]",
        "searchResult": ".//a[contains(@href,'/voddetail/')][1]",
    }

    def fetch(url, **kwargs):
        return FetchResult(200, {}, SEFUN_SEARCH_HTML.encode("utf-8"), url)

    monkeypatch.setattr(online_net, "fetch", fetch)
    items = rule_engine.search(rule, "芙莉莲")
    assert [item["title"] for item in items] == ["葬送的芙莉莲 第二季", "葬送的芙莉莲"]
    assert [item["url"] for item in items] == [
        "https://www.7sefun.top/voddetail/26976.html",
        "https://www.7sefun.top/voddetail/32644.html",
    ]


def test_online_progress_lock_unbind_and_track_untouched(env):
    client, user = env
    anime_id, rule_id, _ = _setup(client)
    track = client.ok("POST", "/api/v1/tracks", json={"anime_id": anime_id, "status": "wanted"})
    saved = client.ok(
        "PUT",
        f"/api/v1/online/animes/{anime_id}/episodes/ep-1/progress",
        json={"position_ms": 4000, "duration_ms": 10000, "revision": 0},
    )
    assert saved == {"position_ms": 4000, "duration_ms": 10000, "revision": 1}
    client.err(
        "PUT",
        f"/api/v1/online/animes/{anime_id}/episodes/ep-1/progress",
        code=1003,
        http=409,
        json={"position_ms": 2000, "revision": 0},
    )
    view = client.ok("GET", f"/api/v1/online/animes/{anime_id}")
    assert view["episodes"][0]["position_ms"] == 4000
    actual = client.ok("GET", f"/api/v1/tracks/{track['id']}")
    assert actual["watched_episodes"] == 0 and actual["status"] == "wanted"

    client.ok("DELETE", f"/api/v1/online/animes/{anime_id}/binding")
    unbound = client.ok("GET", f"/api/v1/online/animes/{anime_id}")
    assert unbound["status"] == "unbound" and unbound["binding"] is None
    with sqlite3.connect(TEST_DB) as db:
        count = db.execute(
            "SELECT COUNT(*) FROM online_progress WHERE user_id=? AND rule_id=? AND anime_id=?",
            (user["id"], rule_id, anime_id),
        ).fetchone()[0]
    assert count == 0


def test_online_permissions(env):
    client, _ = env
    anime_id, rule_id, _ = _setup(client)
    outsider, _ = new_user(prefix="outsider")
    outsider.err("GET", "/api/v1/online/rules", code=1002, http=404)
    outsider.err("GET", f"/api/v1/online/animes/{anime_id}", code=1002, http=404)
    outsider.err("POST", f"/api/v1/online/animes/{anime_id}/episodes/ep-1/resolve", code=1002, http=404, json={})
    Client().err("GET", f"/api/v1/online/animes/{anime_id}", code=1100, http=401)


def test_online_scope_all_shares_owner_rules(env, monkeypatch):
    client, owner = env
    anime_id, rule_id, _ = _setup(client)
    viewer, _ = new_user(prefix="viewer")
    viewer.err("GET", "/api/v1/online/rules", code=1002, http=404)

    monkeypatch.setattr(settings, "online_view_scope", "all")
    rules = viewer.ok("GET", "/api/v1/online/rules")
    assert rules["total"] == 1
    assert rules["items"][0]["id"] == rule_id
    auto = viewer.ok("POST", "/api/v1/online/search-all", json={"keyword": "龙脊"})
    assert any(row["rule_id"] == rule_id for row in auto["items"])

    bound = viewer.ok(
        "PUT",
        f"/api/v1/online/animes/{anime_id}/binding",
        json={"rule_id": rule_id, "entry_url": "https://example.invalid/anime/1", "entry_title": "在线测试番"},
    )
    assert bound["binding"]["rule_id"] == rule_id
    view = viewer.ok("GET", f"/api/v1/online/animes/{anime_id}")
    assert view["status"] == "ready"
    resolved = viewer.ok("POST", f"/api/v1/online/animes/{anime_id}/episodes/ep-1/resolve", json={})
    assert resolved["play_type"] == "hls"
    viewer.err("POST", "/api/v1/online/rules/import", code=1002, http=404, json={"rules": [RULE]})


def test_online_rule_disable_and_delete_cascade(env):
    client, _ = env
    anime_id, rule_id, _ = _setup(client)
    client.ok("PATCH", f"/api/v1/online/rules/{rule_id}", json={"enabled": False})
    client.err("POST", f"/api/v1/online/rules/{rule_id}/search", code=2201, json={"keyword": "x"})
    client.err("POST", f"/api/v1/online/animes/{anime_id}/episodes/ep-1/resolve", code=2201, json={})
    client.ok("PATCH", f"/api/v1/online/rules/{rule_id}", json={"enabled": True})
    client.ok("DELETE", f"/api/v1/online/rules/{rule_id}")
    view = client.ok("GET", f"/api/v1/online/animes/{anime_id}")
    assert view["status"] == "unbound"


def test_online_ssrf_token_and_playlist_rewrite(monkeypatch):
    for bad in ("http://127.0.0.1/", "http://10.0.0.1/", "http://localhost/", "file:///etc/passwd"):
        with pytest.raises(online_net.UnsafeURL):
            online_net.validate_url(bad)

    token, _ = online_proxy.make_token(
        user_id=1, rule_id=2, anime_id=3, episode_key="ep-1", url="https://cdn.example/a.m3u8"
    )
    payload = online_proxy.read_token(token)
    assert payload["uid"] == 1
    with pytest.raises(AppError) as exc:
        online_proxy.verify_user(payload, 2)
    assert exc.value.code == 2205
    with pytest.raises(AppError) as exc:
        online_proxy.read_token(token + "x")
    assert exc.value.code == 2205

    monkeypatch.setattr(online_net, "validate_url", lambda url: url)
    playlist = (
        '#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI="key.bin"\n'
        '#EXT-X-MAP:URI="init.mp4"\n#EXTINF:10,\nseg.ts\n'
    )
    rewritten = online_proxy.rewrite_playlist(playlist, "https://cdn.example/a/b.m3u8", payload)
    assert "key.bin" not in rewritten and "init.mp4" not in rewritten and "seg.ts" not in rewritten
    assert rewritten.count("/api/v1/online/play/") == 3


def test_playlist_probe_checks_all_origins_and_deduplicates_dns(monkeypatch):
    origins = []

    def check(url):
        origins.append(url)
        if "bad.invalid" in url:
            raise online_net.UnsafeURL("blocked")

    body = b'#EXTM3U\n#EXTINF:5,\na.ts\n#EXTINF:5,\nb.ts\n#EXT-X-KEY:METHOD=AES-128,URI="https://bad.invalid/key"'
    monkeypatch.setattr(online_net, "validate_url", check)
    monkeypatch.setattr(online_net, "fetch", lambda url, **kw: FetchResult(200, {}, body, url))
    with pytest.raises(online_net.UnsafeURL):
        rule_engine.probe("https://cdn.example/index.m3u8", RULE)
    assert origins == ["https://cdn.example/a.ts", "https://bad.invalid/key"]


def test_online_proxy_retries_transient_segment_errors_only(monkeypatch):
    statuses = [503, 200, 403]

    def handler(request):
        assert "range" not in request.headers
        return httpx.Response(statuses.pop(0), stream=httpx.ByteStream(b"segment"))

    async def check():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            for status in (200, 403):
                response, _ = await online_proxy._request_following(client, "GET", "https://cdn.example/a.ts", {})
                assert response.status_code == status
                await response.aclose()

    monkeypatch.setattr(online_net, "validate_url", lambda url: url)
    asyncio.run(check())
    assert not statuses


def test_online_proxy_serves_hls_and_mp4(monkeypatch):
    from app.services import online_proxy

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith(".m3u8"):
            body = b'#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI="key.bin"\n#EXTINF:10,\nseg.ts\n'
            return httpx.Response(
                200,
                headers={"content-type": "application/vnd.apple.mpegurl"},
                stream=httpx.ByteStream(body),
            )
        return httpx.Response(
            206,
            headers={"content-type": "video/mp4", "content-range": "bytes 0-9/100"},
            stream=httpx.ByteStream(b"0123456789"),
        )

    real = httpx.AsyncClient
    monkeypatch.setattr(
        online_proxy.httpx, "AsyncClient",
        lambda *args, **kwargs: real(*args, transport=httpx.MockTransport(handler), **kwargs),
    )
    monkeypatch.setattr(online_net, "validate_url", lambda url: url)

    token, _ = online_proxy.make_token(
        user_id=1, rule_id=2, anime_id=3, episode_key="ep-1", url="https://cdn.example/a.m3u8"
    )
    playlist = asyncio.run(online_proxy.serve(token, 1, method="GET", range_header=None))
    body = playlist.body.decode()
    assert "seg.ts" not in body and "key.bin" not in body
    assert body.count("/api/v1/online/play/") == 2
    ranged_playlist = asyncio.run(
        online_proxy.serve(token, 1, method="GET", range_header="bytes=0-10")
    )
    assert ranged_playlist.status_code == 200
    assert "/api/v1/online/play/" in ranged_playlist.body.decode()

    token, _ = online_proxy.make_token(
        user_id=1, rule_id=2, anime_id=3, episode_key="ep-1", url="https://cdn.example/a.mp4"
    )
    media = asyncio.run(online_proxy.serve(token, 1, method="GET", range_header="bytes=0-9"))

    async def collect():
        return b"".join([chunk async for chunk in media.body_iterator])

    assert media.status_code == 206
    assert asyncio.run(collect()) == b"0123456789"


def test_online_proxy_clamps_open_range_for_mp4(monkeypatch):
    """浏览器只顾 `bytes=0-` 时要收敛成有限窗口，否则上游整文件回 200 会被大小上限判死。"""
    from app.services import online_proxy

    limit = settings.online_proxy_max_bytes
    assert online_proxy._clamp_range(None, limit) == "bytes=0-%d" % (limit - 1)
    assert online_proxy._clamp_range("bytes=0-", limit) == "bytes=0-%d" % (limit - 1)
    assert online_proxy._clamp_range("bytes=0-99", limit) == "bytes=0-99"
    assert online_proxy._clamp_range("bytes=%d-" % limit, limit) == "bytes=%d-%d" % (limit, limit * 2 - 1)
    assert online_proxy._clamp_range("bytes=-500", limit) == "bytes=-500"

    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["range"] = request.headers.get("range")
        return httpx.Response(
            206,
            headers={"content-type": "video/mp4", "content-range": "bytes 0-1023/5000000"},
            stream=httpx.ByteStream(b"x" * 1024),
        )

    real = httpx.AsyncClient
    monkeypatch.setattr(
        online_proxy.httpx, "AsyncClient",
        lambda *args, **kwargs: real(*args, transport=httpx.MockTransport(handler), **kwargs),
    )
    monkeypatch.setattr(online_net, "validate_url", lambda url: url)
    token, _ = online_proxy.make_token(
        user_id=1, rule_id=2, anime_id=3, episode_key="ep-1", url="https://cdn.example/big.mp4"
    )
    media = asyncio.run(online_proxy.serve(token, 1, method="GET", range_header="bytes=0-"))
    assert media.status_code in (200, 206)
    assert seen["range"] == "bytes=0-%d" % (limit - 1)


def _ts_stream(count=64):
    """构造一串同步字节对齐的假 TS 包。"""
    packet = b"\x47" + b"\x00" * 187
    return packet * count


def test_online_probe_measures_highest_variant_and_flags_slow(env, monkeypatch):
    client, _ = env
    anime_id, rule_id, _bound = _setup(client)

    master = (
        b"#EXTM3U\n"
        b"#EXT-X-STREAM-INF:BANDWIDTH=3000000,RESOLUTION=1920x1080\nhi.m3u8\n"
        b"#EXT-X-STREAM-INF:BANDWIDTH=800000,RESOLUTION=640x360\nlo.m3u8\n"
    )
    media = b"#EXTM3U\n#EXTINF:6.0,\nseg1.ts\n#EXTINF:6.0,\nseg2.ts\n"
    variants: list[str] = []

    def fetch(url, **kwargs):
        if url.endswith("master.m3u8"):
            return FetchResult(200, {"content-type": "application/vnd.apple.mpegurl"}, master, url)
        if url.endswith("lo.m3u8") or url.endswith("hi.m3u8"):
            variants.append(url)
            return FetchResult(200, {"content-type": "application/vnd.apple.mpegurl"}, media, url)
        if url.endswith("/ep/1"):
            return FetchResult(
                200,
                {"content-type": "text/html; charset=utf-8"},
                b'<html><body><video src="https://cdn.example/master.m3u8"></video></body></html>',
                url,
            )
        return fake_fetch(url, **kwargs)

    monkeypatch.setattr(online_net, "fetch", fetch)
    measured: dict[str, str] = {}

    def measure(url, **kwargs):
        measured["url"] = url
        return online_net.SpeedResult(
            True, mbps=1.2, latency_ms=120, bytes_read=600_000, total_bytes=1_000_000, status=206
        )

    monkeypatch.setattr(online_net, "measure", measure)

    probed = client.ok(
        "POST",
        "/api/v1/online/probe",
        json={
            "anime_id": anime_id,
            "items": [
                {"rule_id": rule_id, "url": "https://example.invalid/anime/1", "title": "在线测试番"}
            ],
        },
    )
    row = probed["results"][0]
    assert row["ok"] is True and row["kind"] == "hls" and row["rule_id"] == rule_id
    # 1MB / 6s ≈ 1.33 Mbps 码率，实测 1.2 Mbps → 比值 0.9，判为卡源。
    assert abs(row["bitrate_mbps"] - 1.33) < 0.02
    assert abs(row["ratio"] - 0.9) < 0.05
    assert row["verdict"] == "slow"
    # 测的是最高码率变体的第二片：播放器稳定后会升到最高档。
    assert measured["url"] == "https://cdn.example/seg2.ts"
    assert any(url.endswith("hi.m3u8") for url in variants)
    assert not any(url.endswith("lo.m3u8") for url in variants)


def test_online_verdict_needs_both_ratio_and_throughput():
    # 低码率清单（0.38 Mbps 的分片 + 15 倍余量）不能算流畅，绝对吞吐也要够。
    assert online._verdict(5.9, 15.0) == "smooth"
    assert online._verdict(1.2, 15.0) == "slow"
    assert online._verdict(2.0, 1.4) == "ok"
    assert online._verdict(3.0, 2.6) == "smooth"
    assert online._verdict(1.4, 2.6) == "slow"
    # mp4 直链没有码率，只看实测吞吐。
    assert online._verdict(10.8, None) == "ok"
    assert online._verdict(0.8, None) == "slow"


def test_online_probe_isolates_disabled_rule(env, monkeypatch):
    client, _ = env
    anime_id, rule_id, _bound = _setup(client)
    client.ok("PATCH", f"/api/v1/online/rules/{rule_id}", json={"enabled": False})
    calls: list[str] = []

    def measure(url, **kwargs):
        calls.append(url)
        raise AssertionError("停用的规则不应该产生任何测速请求")

    monkeypatch.setattr(online_net, "measure", measure)

    probed = client.ok(
        "POST",
        "/api/v1/online/probe",
        json={
            "anime_id": anime_id,
            "items": [
                {"rule_id": rule_id, "url": "https://example.invalid/anime/1", "title": "在线测试番"}
            ],
        },
    )
    row = probed["results"][0]
    assert row["ok"] is False and row["error"] == "规则不可用"
    assert row["verdict"] == "unknown"
    assert calls == []


def test_online_probe_rejects_image_obfuscated_playlist(monkeypatch):
    """分片伪装成 .png 且切不出 TS 的线路要拒掉，而不是让前端黑屏。"""
    from app.providers import rule_engine

    def fetch(url, **kwargs):
        if url.endswith("obf.m3u8"):
            return FetchResult(200, {"content-type": "application/vnd.apple.mpegurl"},
                               b"#EXTM3U\n#EXTINF:4.6,\nhttps://cdn.example/a/seg.png?x=1\n", url)
        if "seg.png" in url:
            return FetchResult(200, {"content-type": "image/png"}, b"\x89PNG\r\n\x1a\n" + b"\x00" * 4096, url)
        if url.endswith("masked.m3u8"):
            return FetchResult(200, {"content-type": "application/vnd.apple.mpegurl"},
                               b"#EXTM3U\n#EXTINF:4.6,\nhttps://cdn.example/a/masked.png\n", url)
        if "masked.png" in url:
            body = b"\x89PNG\r\n\x1a\n" + b"\x00" * 113 + _ts_stream()
            return FetchResult(200, {"content-type": "image/png"}, body, url)
        if url.endswith("ok.m3u8"):
            return FetchResult(200, {"content-type": "application/vnd.apple.mpegurl"},
                               b"#EXTM3U\n#EXTINF:4.6,\nseg.ts\n", url)
        if url.endswith("master.m3u8"):
            return FetchResult(200, {"content-type": "application/vnd.apple.mpegurl"},
                               b"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=800000\n3000k/hls/mixed.m3u8\n", url)
        return FetchResult(200, {"content-type": "video/mp2t"}, b"\x47" + b"\x00" * 64, url)

    monkeypatch.setattr(online_net, "validate_url", lambda url: url)
    monkeypatch.setattr(online_net, "fetch", fetch)
    rule = {"baseURL": "https://cdn.example/"}
    with pytest.raises(online_net.UpstreamError) as exc:
        rule_engine.probe("https://cdn.example/obf.m3u8", rule)
    assert "图片混淆" in str(exc.value)
    # 图片里藏着真 TS 的掩码流：能切出来就算可播
    assert rule_engine.probe("https://cdn.example/masked.m3u8", rule) == "hls"
    assert rule_engine.probe("https://cdn.example/ok.m3u8", rule) == "hls"
    assert rule_engine.probe("https://cdn.example/master.m3u8", rule) == "hls"


def test_segment_codec_carve_ts():
    """掩码分片切流：裸 TS 原样返回，图片里藏 TS 按 188 包长切出，纯图片返回 None。"""
    from app.services import segment_codec

    raw = _ts_stream(64)
    assert segment_codec.carve_ts(raw) == raw

    junk = b"\x89PNG\r\n\x1a\n" + b"\x00\x01\x02" * 37
    masked = junk + raw
    carved = segment_codec.carve_ts(masked)
    assert carved is not None
    assert carved[:188] == raw[:188]
    assert len(carved) % 188 == 0

    assert segment_codec.carve_ts(b"\x89PNG\r\n\x1a\n" + b"\x00" * 8192) is None
    assert segment_codec.carve_ts(b"") is None
    assert segment_codec.needs_carve("image/png", b"") is True
    assert segment_codec.needs_carve("video/mp2t", b"\x47abc") is False


EMBED_ENTRY_HTML = """
<html><body>
  <div class="road"><a href="/ep/embed-1">1</a><a href="/ep/embed-2">2</a></div>
</body></html>
"""
EMBED_EPISODE_HTML = """
<html><body><iframe src="https://player.example/?url=ABC" width="100%"></iframe></body></html>
"""
EMBED_PLAYER_HTML = """
<html><body><script>window.__HHJX_BOOTSTRAP__={"url":"ABC","t":1797308552,"key":"k123","ts_key":"x"};</script></body></html>
"""
EMBED_PARSE_JSON = '{"code":200,"msg":"成功","url":"https://cdn.example/embed-signed.m3u8?sign=1"}'
EMBED_RULE = {
    **RULE,
    "name": "嵌入式规则",
    "chapterResult": ".//a",
    "videoURL": None,
}


def test_embed_public_https_exception_is_scoped(monkeypatch):
    monkeypatch.setattr(settings, "online_embed_https_hosts", "player.example:8443")
    monkeypatch.setattr(online_net.socket, "getaddrinfo", lambda *a, **kw: [(0, 0, 0, "", ("8.8.8.8", 8443))])
    url = "https://player.example:8443/watch"
    assert online_net.validate_url(url, embed=True) == url
    with pytest.raises(online_net.UnsafeURL):
        online_net.validate_url(url)
    for other in ("http://player.example:8443", "https://other.example:8443",
                  "https://player.example:8444", "https://player.example:bad",
                  "https://user@player.example:8443", "https://player.example:0"):
        with pytest.raises(online_net.UnsafeURL):
            online_net.validate_url(other, embed=True)
    monkeypatch.setattr(online_net.socket, "getaddrinfo", lambda *a, **kw: [(0, 0, 0, "", ("127.0.0.1", 8443))])
    with pytest.raises(online_net.UnsafeURL):
        online_net.validate_url(url, embed=True)


def test_embed_literal_media_only(monkeypatch):
    def fetch(url, **kwargs):
        assert kwargs["embed"] and url.endswith("?id=1&line=3")
        return FetchResult(200, {}, page.encode(), url)

    monkeypatch.setattr(online_net, "fetch", fetch)
    frame = '<iframe src="https://player.example:8443/?id=1&amp;line=3"></iframe>'
    page = """<script>var Vurl = 'https://cdn.example/real.m3u8?t=1';</script>"""
    assert embed_resolver.candidates(frame, "https://example.org/", {}) == [
        ("https://cdn.example/real.m3u8?t=1", "embed:literal")
    ]
    for page in ('var Vurl = "opaque";', 'var Vurl = "javascript:bad.mp4";',
                 'var Vurl = "https://cdn.example/demo.mp4" + token;'):
        assert not embed_resolver.candidates(frame, "https://example.org/", {})


def test_online_embed_iframe_resolve(env, monkeypatch):
    """分集页没有 m3u8、只有第三方播放器 iframe 时，走 iframe 二次解析拿签名地址。"""
    client, _ = env
    parse_payloads: list[dict] = []

    def fetch(url, **kwargs):
        if url.endswith("/api/parse"):
            parse_payloads.append(kwargs.get("json_body") or {})
            return FetchResult(200, {"content-type": "application/json"}, EMBED_PARSE_JSON.encode(), url)
        if url.endswith("/anime/embed"):
            return FetchResult(200, {"content-type": "text/html"}, EMBED_ENTRY_HTML.encode(), url)
        if "/ep/embed-" in url:
            return FetchResult(200, {"content-type": "text/html"}, EMBED_EPISODE_HTML.encode(), url)
        if "player.example" in url:
            return FetchResult(200, {"content-type": "text/html"}, EMBED_PLAYER_HTML.encode(), url)
        if "embed-signed.m3u8" in url:
            return FetchResult(200, {"content-type": "application/vnd.apple.mpegurl"},
                               b"#EXTM3U\n#EXTINF:10,\nseg.ts\n", url)
        return fake_fetch(url, **kwargs)

    monkeypatch.setattr(online_net, "fetch", fetch)
    anime_id = create_anime({"title": "嵌入式番", "status": "airing", "total_episodes": 2})
    imported = client.ok("POST", "/api/v1/online/rules/import", json={"rules": [EMBED_RULE]})
    rule_id = imported["items"][0]["id"]
    client.ok(
        "PUT",
        f"/api/v1/online/animes/{anime_id}/binding",
        json={"rule_id": rule_id, "entry_url": "https://example.invalid/anime/embed", "entry_title": "嵌入式番"},
    )
    resolved = client.ok("POST", f"/api/v1/online/animes/{anime_id}/episodes/ep-1/resolve", json={})
    assert resolved["play_type"] == "hls"
    assert resolved["resolved_by"] == "embed:hhplayer"
    assert parse_payloads == [{"url": "ABC", "t": 1797308552, "key": "k123", "client_fallback": False}]


def test_online_embed_extract_and_failures(monkeypatch):
    """iframe 去重与跳过非法协议；解析接口返回非 200 时静默跳过。"""
    page = (
        '<iframe src="/e/1"></iframe><iframe src="/e/1"></iframe>'
        '<iframe src="javascript:void(0)"></iframe><iframe data-src="https://p.example/e/2"></iframe>'
    )
    assert embed_resolver.extract_embeds(page, "https://site.example/v/1") == [
        "https://site.example/e/1",
        "https://p.example/e/2",
    ]

    def fetch(url, **kwargs):
        if url.endswith("/api/parse"):
            return FetchResult(200, {"content-type": "application/json"}, b'{"code":400,"msg":"url \xe8\xa7\xa3\xe5\xaf\x86\xe5\xa4\xb1\xe8\xb4\xa5"}', url)
        if "p.example" in url:
            return FetchResult(200, {"content-type": "text/html"}, EMBED_PLAYER_HTML.encode(), url)
        return FetchResult(404, {}, b"", url)

    monkeypatch.setattr(online_net, "fetch", fetch)
    rule = {"baseURL": "https://site.example/"}
    assert embed_resolver.candidates(page.encode(), "https://site.example/v/1", rule) == []


def test_rank_score_prefers_matching_season():
    """聚合排序：季号对得上的候选要压过正传。"""
    from app.services import title_match

    assert title_match.season_of("葬送的芙莉莲 第二季") == 2
    assert title_match.season_of("葬送的芙莉莲") == 1
    assert title_match.season_of("Mushoku Tensei Season 3") == 3
    assert title_match.season_of("Bookworm S2") == 2
    sequel = title_match.rank_score("葬送的芙莉莲 第二季", "葬送的芙莉莲 第二季")
    first = title_match.rank_score("葬送的芙莉莲 第二季", "葬送的芙莉莲")
    assert sequel == 1.0 and sequel - first >= 0.3
    # 反向：不带季号搜索时，正传要压过第二季
    assert title_match.rank_score("葬送的芙莉莲", "葬送的芙莉莲") > title_match.rank_score(
        "葬送的芙莉莲", "葬送的芙莉莲 第二季"
    )


def _two_rules():
    return [
        {**RULE, "name": "站点甲", "baseURL": "https://a.invalid", "searchURL": "https://a.invalid/search?q=@keyword"},
        {**RULE, "name": "站点乙", "baseURL": "https://b.invalid", "searchURL": "https://b.invalid/search?q=@keyword"},
    ]


def test_online_search_all_merges_rules_and_ranks(env, monkeypatch):
    """一次请求跑完全部规则：结果按标题匹配度合并，季号对得上的排最前。"""
    client, _ = env
    imported = client.ok("POST", "/api/v1/online/rules/import", json={"rules": _two_rules()})
    assert imported["imported"] == 2

    def lookup(rule, keyword):
        if rule["name"] == "站点甲":
            return [
                {"title": "龙脊之上的剑士 第一季", "url": "https://a.invalid/anime/1"},
                {"title": "龙脊之上的剑士 第二季", "url": "https://a.invalid/anime/2"},
            ]
        return [{"title": "无关作品", "url": "https://b.invalid/anime/9"}]

    monkeypatch.setattr(rule_engine, "search", lookup)
    data = client.ok("POST", "/api/v1/online/search-all", json={"keyword": "龙脊之上的剑士 第二季"})
    assert len(data["groups"]) == 2 and all(group["ok"] for group in data["groups"])
    assert [row["title"] for row in data["items"]][0] == "龙脊之上的剑士 第二季"
    assert data["items"][0]["score"] > data["items"][1]["score"]
    assert {row["rule_name"] for row in data["items"]} == {"站点甲", "站点乙"}

    limited = client.ok(
        "POST", "/api/v1/online/search-all", json={"keyword": "龙脊之上的剑士", "limit": 1}
    )
    assert all(group["count"] <= 2 for group in limited["groups"])
    assert max(len(group["items"]) for group in limited["groups"]) == 1


def test_online_search_all_isolates_failures_and_skips_disabled(env, monkeypatch):
    """单站出错只在该分组标错误；停用规则不参与；L3 规则直接标注不支持。"""
    client, _ = env
    imported = client.ok("POST", "/api/v1/online/rules/import", json={"rules": _two_rules()})
    ids = {item["name"]: item["id"] for item in imported["items"]}

    def lookup(rule, keyword):
        if rule["name"] == "站点乙":
            raise online_net.UpstreamError("超时", timeout=True)
        return [{"title": "龙脊之上的剑士", "url": "https://a.invalid/anime/1"}]

    monkeypatch.setattr(rule_engine, "search", lookup)
    data = client.ok("POST", "/api/v1/online/search-all", json={"keyword": "龙脊之上的剑士"})
    groups = {group["rule_name"]: group for group in data["groups"]}
    assert groups["站点甲"]["ok"] is True and groups["站点甲"]["items"]
    assert groups["站点乙"]["ok"] is False and groups["站点乙"]["error"]
    assert [row["rule_name"] for row in data["items"]] == ["站点甲"]

    client.ok("PATCH", f"/api/v1/online/rules/{ids['站点乙']}", json={"enabled": False})
    data = client.ok("POST", "/api/v1/online/search-all", json={"keyword": "龙脊之上的剑士"})
    assert [group["rule_name"] for group in data["groups"]] == ["站点甲"]


