"""Kazumi 规则（XPath 子集）与视频地址提取。

规则格式来自 Kazumi 的 XPath 模式；``videoURL`` / ``videoURLs`` 是本项目扩展。
本模块只做解析与校验，不做任何代码执行或页面脚本模拟。
"""

from __future__ import annotations

import hashlib
import re
from html import unescape
from urllib.parse import parse_qs, parse_qsl, quote, unquote, urljoin, urlsplit, urlunsplit

from lxml import etree
from lxml import html as lxml_html

from app.core.config import settings
from app.providers import maccms
from app.services import online_net, segment_codec
from app.services.episode_numbers import identify

_XPATH_FIELDS = ("searchList", "searchName", "searchResult", "chapterRoads", "chapterResult")
_REQUIRED = ("name", "version", "baseURL", "searchURL", *_XPATH_FIELDS)
_SNIFF = re.compile(r"https?://[^\"'\\\s<>]+?\.(?:m3u8|mp4)(?:\?[^\"'\\\s<>]*)?", re.I)
_MAX_SEARCH = 30
_MAX_EPISODES = 500
_MAX_CANDIDATES = 10


class RuleError(ValueError):
    """规则字段不合法；field 指出出错字段，便于导入报告定位。"""

    def __init__(self, message: str, field: str = "") -> None:
        self.field = field
        super().__init__(message)


def _xpath_ok(expr: object) -> bool:
    if not isinstance(expr, str) or not expr.strip():
        return False
    text = expr.strip()
    # "." 表示「当前节点自身」，Kazumi 官方仓库有用例（如 mutefun 的 searchResult），
    # 引擎侧 context.xpath(".") 会返回节点本身，取值逻辑无需特殊处理。
    if not (
        text.startswith("//")
        or text.startswith(".//")
        or text.startswith("./")
        or text == "."
    ):
        return False
    try:
        etree.XPath(text)
    except etree.XPathError:
        return False
    return True


def _video_urls(data: dict) -> list[dict]:
    raw = data.get("videoURLs")
    if raw is None:
        raw = data.get("videoURL")
    if raw is None:
        return []
    values = raw if isinstance(raw, list) else [raw]
    result = []
    for item in values:
        if not isinstance(item, dict):
            raise RuleError("videoURL 必须是对象", "videoURL")
        mode = str(item.get("mode") or "").strip().lower()
        value = item.get("value")
        if mode not in ("xpath", "regex") or not isinstance(value, str) or not value.strip():
            raise RuleError("videoURL 的 mode 只能是 xpath/regex 且 value 非空", "videoURL")
        if mode == "xpath":
            if len(value) > 2048 or not _xpath_ok(value):
                raise RuleError("videoURL XPath 不合法或过长", "videoURL")
        else:
            if len(value) > 1024:
                raise RuleError("videoURL 正则过长", "videoURL")
            try:
                re.compile(value, re.I)
            except re.error as exc:
                raise RuleError(f"videoURL 正则不合法：{exc}", "videoURL") from exc
        result.append({"mode": mode, "value": value.strip()})
    return result


def _http_url(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise RuleError(f"{field} 不能为空", field)
    text = value.strip()
    try:
        parts = urlsplit(text)
    except ValueError as exc:
        raise RuleError(f"{field} 不是合法地址", field) from exc
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise RuleError(f"{field} 必须是 http/https 绝对地址", field)
    return text


def _check_search_api(data: dict) -> None:
    """校验 searchApiConfig：请求地址、列表路径与字段路径必须齐全。"""
    config = data.get("searchApiConfig")
    if not isinstance(config, dict):
        raise RuleError("searchMode=api 时必须提供 searchApiConfig", "searchApiConfig")
    request = config.get("request")
    if not isinstance(request, dict):
        raise RuleError("searchApiConfig.request 缺失", "searchApiConfig")
    url = str(request.get("url") or "").strip()
    if "@keyword" not in url and "@keyword" not in str(request.get("query") or "") and "@keyword" not in str(request.get("body") or ""):
        raise RuleError("搜索请求必须包含 @keyword", "searchApiConfig")
    _http_url(url, "searchApiConfig")
    for field in ("listPath", "namePath", "sourcePath"):
        if not str(config.get(field) or "").strip():
            raise RuleError(f"searchApiConfig.{field} 不能为空", "searchApiConfig")
    template = str(config.get("sourceTemplate") or "").strip()
    if template:
        _http_url(template.replace("@source", "1"), "searchApiConfig")


def _check_chapter_api(data: dict) -> None:
    """校验 chapterApiConfig：请求、格式、分集页模板。"""
    config = data.get("chapterApiConfig")
    if not isinstance(config, dict):
        raise RuleError("chapterMode=api 时必须提供 chapterApiConfig", "chapterApiConfig")
    request = config.get("request")
    if not isinstance(request, dict):
        raise RuleError("chapterApiConfig.request 缺失", "chapterApiConfig")
    _http_url(str(request.get("url") or "").strip(), "chapterApiConfig")
    fmt = str(config.get("format") or "delimited").lower()
    if fmt not in ("delimited", "nested"):
        raise RuleError("chapterApiConfig.format 只支持 delimited / nested", "chapterApiConfig")
    if fmt == "delimited":
        for field in ("roadNamesPath", "roadEpisodesPath"):
            if not str(config.get(field) or "").strip():
                raise RuleError(f"chapterApiConfig.{field} 不能为空", "chapterApiConfig")
    elif not str(config.get("episodesPath") or "").strip():
        raise RuleError("chapterApiConfig.episodesPath 不能为空", "chapterApiConfig")
    page = config.get("episodePage")
    if not isinstance(page, dict) or not str(page.get("url") or "").strip():
        raise RuleError("chapterApiConfig.episodePage.url 不能为空", "chapterApiConfig")
    _http_url(str(page.get("url") or "").strip(), "chapterApiConfig")


def prepare(data: object) -> tuple[dict, str]:
    """校验一份 Kazumi 规则，返回 (规范化规则, 兼容等级 L1/L2/L3)。"""
    if not isinstance(data, dict):
        raise RuleError("规则必须是 JSON 对象")
    name = data.get("name")
    version = data.get("version")
    if not isinstance(name, str) or not (1 <= len(name.strip()) <= 100):
        raise RuleError("name 必填且不超过 100 字符", "name")
    if not isinstance(version, (str, int, float)) or not (1 <= len(str(version).strip()) <= 40):
        raise RuleError("version 必填且不超过 40 字符", "version")
    raw_type = str(data.get("type") or "anime").strip().lower()
    if raw_type != "anime":
        raise RuleError("type 只支持 anime", "type")
    search_mode = str(data.get("searchMode") or "xpath").lower()
    chapter_mode = str(data.get("chapterMode") or "xpath").lower()
    base_url = str(data.get("baseURL") or "").strip()
    if base_url:
        base_url = _http_url(base_url, "baseURL")
    elif search_mode == "xpath" and chapter_mode == "xpath":
        raise RuleError("baseURL 不能为空", "baseURL")
    domain = urlsplit(base_url).hostname or "" if base_url else ""

    video_urls = _video_urls(data)
    if search_mode == "api":
        _check_search_api(data)
    if chapter_mode == "api":
        _check_chapter_api(data)
    if search_mode != "xpath" or chapter_mode != "xpath":
        return _normalized(data, name.strip(), str(version).strip(), base_url, domain, video_urls), "L1"

    for field in _REQUIRED:
        if field in ("name", "version", "baseURL"):
            continue
        if field == "searchURL":
            continue
        if not _xpath_ok(data.get(field)):
            raise RuleError(f"{field} XPath 不合法（需以 //、.// 或 . 开头）", field)
    # 可选：线路名（站点 tab 的顺序常与分集 ul 的 DOM 顺序不一致，如 DM84）。
    road_names = data.get("chapterRoadNames")
    if road_names is not None and road_names != "" and not _xpath_ok(road_names):
        raise RuleError("chapterRoadNames XPath 不合法（需以 //、.// 或 . 开头）", "chapterRoadNames")
    search_url = str(data.get("searchURL") or "").strip()
    if "@keyword" not in search_url:
        raise RuleError("searchURL 必须包含 @keyword", "searchURL")
    _http_url(search_url, "searchURL")
    compat = "L2" if video_urls else "L1"
    return _normalized(data, name.strip(), str(version).strip(), base_url, domain, video_urls), compat


def _normalized(
    data: dict, name: str, version: str, base_url: str, domain: str, video_urls: list[dict]
) -> dict:
    return {
        "name": name,
        "version": version,
        "type": "anime",
        "baseURL": base_url,
        "domain": domain,
        "searchURL": str(data.get("searchURL") or "").strip(),
        "searchMode": str(data.get("searchMode") or "xpath").lower(),
        "chapterMode": str(data.get("chapterMode") or "xpath").lower(),
        "usePost": bool(data.get("usePost")),
        "referer": str(data.get("referer") or ""),
        "userAgent": str(data.get("userAgent") or ""),
        "searchList": str(data.get("searchList") or ""),
        "searchName": str(data.get("searchName") or ""),
        "searchResult": str(data.get("searchResult") or ""),
        "chapterRoads": str(data.get("chapterRoads") or ""),
        "chapterResult": str(data.get("chapterResult") or ""),
        "chapterRoadNames": str(data.get("chapterRoadNames") or ""),
        "videoURLs": video_urls,
        "raw": data,
    }


def compat_of(data: object) -> str:
    """从已存规则配置重新判定兼容等级（不抛异常，坏规则按 L3 处理）。"""
    try:
        _, compat = prepare(data)
        return compat
    except RuleError:
        return "L3"


def _document(content: bytes | str) -> lxml_html.HtmlElement:
    if isinstance(content, bytes):
        content = online_net.decode_bytes(content)
    try:
        return lxml_html.fromstring(content)
    except (etree.ParserError, ValueError) as exc:
        raise online_net.UpstreamError("页面解析失败") from exc


def _nodes(context, expression: str) -> list:
    try:
        return list(context.xpath(expression))
    except (etree.XPathError, TypeError):
        raise RuleError(f"XPath 执行失败：{expression}") from None


def _text(node) -> str:
    if isinstance(node, str):
        return node.strip()
    try:
        return " ".join((node.text_content() or "").split())
    except AttributeError:
        return str(node).strip()


def _href(node) -> str:
    if isinstance(node, str):
        return node.strip()
    for attr in ("href", "src", "data-src", "data-url"):
        value = node.get(attr)
        if value:
            return value.strip()
    return ""


def _search_request(rule: dict, keyword: str) -> tuple[str, str, dict | None]:
    url = rule["searchURL"].replace("@keyword", quote(keyword, safe=""))
    method = "POST" if rule.get("usePost") else "GET"
    if method == "GET":
        return method, url, None
    parts = urlsplit(url)
    data = {key: values[0] for key, values in parse_qs(parts.query).items() if values}
    target = urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
    return method, target, data


def search(rule: dict, keyword: str) -> list[dict]:
    """按规则搜索，返回 [{title, url}]（最多 30 条）。"""
    method, url, data = _search_request(rule, keyword)
    result = online_net.fetch(url, method=method, headers=online_net.default_headers(rule), data=data)
    if result.status >= 400:
        raise online_net.UpstreamError("搜索请求失败", status=result.status)
    document = _document(online_net.decode_text(result))
    items = []
    for node in _nodes(document, rule["searchList"])[:_MAX_SEARCH]:
        names = _nodes(node, rule["searchName"])
        links = _nodes(node, rule["searchResult"])
        title = _text(names[0]) if names else ""
        href = _href(links[0]) if links else ""
        if not title or not href:
            continue
        items.append({"title": title[:200], "url": urljoin(result.url, href)})
    return items[:_MAX_SEARCH]


def _episode(label: str, url: str, used: set[str]) -> dict:
    """构造一条分集；集号能识别就用 ep-N，否则按 URL 哈希，保证 key 在本线路内唯一。"""
    number, collection = identify(label)
    key = f"ep-{number}" if number and not collection else ""
    if not key or key in used:
        key = "h-" + hashlib.sha1(url.encode("utf-8")).hexdigest()[:12]
    while key in used:
        key += "x"
    used.add(key)
    return {
        "key": key,
        "label": label[:200],
        "episode_no": number if not collection else None,
        "url": url,
    }


def chapters(rule: dict, entry_url: str) -> dict:
    """解析条目页分集；返回 {"roads": [{index,name,episodes:[{key,label,episode_no,url}]}]}。"""
    result = online_net.fetch(entry_url, headers=online_net.default_headers(rule))
    if result.status >= 400:
        raise online_net.UpstreamError("条目页请求失败", status=result.status)
    document = _document(online_net.decode_text(result))
    labels: list[str] = []
    if rule.get("chapterRoadNames"):
        labels = [_text(node) for node in _nodes(document, rule["chapterRoadNames"])]
    roads = []
    for _index, road in enumerate(_nodes(document, rule["chapterRoads"])):
        episodes = []
        used: set[str] = set()
        seen_urls: set[str] = set()
        for node in _nodes(road, rule["chapterResult"])[:_MAX_EPISODES]:
            href = _href(node)
            if not href:
                continue
            url = urljoin(result.url, href)
            if url in seen_urls:
                continue
            seen_urls.add(url)
            label = _text(node) or f"第{len(episodes) + 1}集"
            episodes.append(_episode(label, url, used))
        if episodes:
            index = len(roads)
            label = labels[index] if index < len(labels) else ""
            roads.append(
                {"index": index, "name": label[:40] or f"线路{index + 1}", "episodes": episodes}
            )
    return {"roads": roads}


def _xpath_video(document, expression: str) -> list[str]:
    values = []
    for node in _nodes(document, expression)[:_MAX_CANDIDATES]:
        if isinstance(node, str):
            values.append(node.strip())
            continue
        for attr in ("src", "href", "data-src", "data-url", "data-video"):
            value = node.get(attr)
            if value:
                values.append(value.strip())
                break
        else:
            text = _text(node)
            if text:
                values.append(text)
    return values


def _wrapped_media(page_url: str) -> list[str]:
    """播放器页把真地址塞在自己的查询串里，例如 `atom.php?url=https%3A%2F%2F...01.mp4`。

    只认解码后确实以 .mp4/.m3u8 结尾的参数，避免把解析接口的密文当地址。
    """
    found: list[str] = []
    for _key, value in parse_qsl(urlsplit(page_url).query, keep_blank_values=True):
        candidate = unquote(value).strip()
        if candidate.lower().split("?", 1)[0].endswith((".mp4", ".m3u8")) and candidate not in found:
            found.append(candidate)
    return found


def extract_video_candidates(rule: dict, content: bytes, page_url: str) -> list[tuple[str, str]]:
    """返回 [(绝对地址, 来源)]，来源 rule/sniff；按规则扩展、整页嗅探排序。"""
    text = online_net.decode_bytes(content)
    document = _document(text)
    found: list[tuple[str, str]] = []
    seen: set[str] = set()

    def add(value: str, source: str) -> None:
        value = value.strip().strip("\"'")
        if not value or value.startswith(("data:", "blob:", "javascript:")):
            return
        absolute = urljoin(page_url, value)
        if urlsplit(absolute).scheme not in ("http", "https"):
            return
        if absolute in seen:
            return
        seen.add(absolute)
        found.append((absolute, source))

    for extractor in rule.get("videoURLs") or []:
        if extractor["mode"] == "xpath":
            for value in _xpath_video(document, extractor["value"]):
                add(value, "rule")
        else:
            for match in re.findall(extractor["value"], text, re.I)[:_MAX_CANDIDATES]:
                if isinstance(match, tuple):
                    match = next((item for item in match if item), "")
                add(match, "rule")

    normalized = text.replace("\\/", "/")
    for match in _SNIFF.findall(normalized)[:_MAX_CANDIDATES]:
        add(unescape(match), "sniff")
    # 苹果 CMS 家族：地址藏在 player_aaaa 里且常被 URL 编码，正则嗅不到。
    for value, source in maccms.candidates(text, page_url, rule):
        add(value, source)
    for value in _wrapped_media(page_url):
        add(value, "wrapped")
    return found[:20]


def _first_segment_url(playlist: str) -> str:
    for line in playlist.splitlines():
        item = line.strip()
        if item and not item.startswith("#"):
            return item
    return ""


_IMAGE_MAGIC = (b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF8", b"RIFF")


def _segment_playable(url: str, headers: dict[str, str]) -> bool:
    """嗅一个分片，判断代理能不能把它变成可播媒体。

    图片掩码流（TS 藏在 PNG/JPEG 里）由 `segment_codec.carve_ts` 现场切流，
    切得出来就算可播；请求失败或判断不了时按可信处理。
    """
    try:
        result = online_net.fetch(url, headers={**headers, "Range": "bytes=0-1023"}, max_bytes=4096)
    except (online_net.UpstreamError, online_net.UnsafeURL):
        return True
    if result.status >= 400:
        return True
    head = result.content[:16]
    if not segment_codec.looks_masked_image(head) and not any(head.startswith(m) for m in _IMAGE_MAGIC):
        return True
    # 是图片：需要整段才能切，单独再取一次（限流由上层并发控制兜着）。
    try:
        whole = online_net.fetch(url, headers=headers, max_bytes=settings.online_proxy_max_bytes)
    except (online_net.UpstreamError, online_net.UnsafeURL):
        return True
    return segment_codec.carve_ts(whole.content) is not None


def probe(url: str, rule: dict) -> str:
    """校验候选媒体地址：返回 hls/mp4，失败抛 UpstreamError；不通过则返回空串。"""
    headers = online_net.default_headers(rule)
    hls_url = online_net.is_hls_url(url)
    if hls_url:
        result = online_net.fetch(url, headers=headers, max_bytes=2_000_000)
        if result.status >= 400:
            raise online_net.UpstreamError("播放地址请求失败", status=result.status)
        if not result.content.lstrip().startswith(b"#EXTM3U"):
            raise online_net.UpstreamError("不是有效的 HLS 清单")
        playlist = online_net.decode_bytes(result.content)
        online_net.validate_playlist(playlist, result.url)
        meta_list = "#EXT-X-STREAM-INF" in playlist or "#EXT-X-KEY" in playlist
        segment = "" if meta_list else _first_segment_url(playlist)
        if segment and not _segment_playable(urljoin(result.url, segment), headers):
            raise online_net.UpstreamError("该线路为图片混淆流，无法切出视频数据")
        return "hls"
    # 部分源站不认 Range，会直接回整个文件：探活只要头部，超限截断即可。
    headers = {**headers, "Range": "bytes=0-65535"}
    result = online_net.fetch(url, headers=headers, max_bytes=128_000, truncate=True)
    if result.status >= 400:
        raise online_net.UpstreamError("播放地址请求失败", status=result.status)
    content_type = result.headers.get("content-type", "").lower()
    if result.content.lstrip().startswith(b"#EXTM3U"):
        online_net.validate_playlist(online_net.decode_bytes(result.content), result.url)
        return "hls"
    if content_type.startswith("video/") or content_type == "application/octet-stream":
        return "mp4"
    if b"ftyp" in result.content[:64] or b"moov" in result.content[:4096]:
        return "mp4"
    return ""
