"""蜜柑计划公开番剧 RSS 适配器。"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

from app.core.config import settings
from app.core.timeutil import to_iso
from app.services.episode_numbers import identify

MAX_FEED_BYTES = 2_000_000
MAX_RELEASES = 200
_SITES = {"mikanani.me", "mikanime.tv"}


def source_id(value: str) -> int:
    """接受番剧编号、番剧页或公开 RSS 链接。"""
    value = value.strip()
    if re.fullmatch(r"[1-9]\d{0,8}", value, re.ASCII):
        return int(value)
    url = urlsplit(value)
    trusted = _SITES | {urlsplit(settings.mikan_base_url).hostname}
    if url.scheme != "https" or url.hostname not in trusted or url.username or url.password or url.port:
        raise ValueError("请输入蜜柑计划的番剧页、公开 RSS 或番剧编号")
    page = re.fullmatch(r"/Home/Bangumi/([1-9]\d{0,8})/?", url.path, re.ASCII)
    if page and not url.query:
        return int(page[1])
    ids = parse_qs(url.query).get("bangumiId", [])
    if url.path.rstrip("/") == "/RSS/Bangumi" and len(ids) == 1:
        if set(parse_qs(url.query)) == {"bangumiId"} and re.fullmatch(r"[1-9]\d{0,8}", ids[0], re.ASCII):
            return int(ids[0])
    raise ValueError("请输入蜜柑计划的番剧页、公开 RSS 或番剧编号")


def page_url(mikan_id: int) -> str:
    return f"{settings.mikan_base_url.rstrip('/')}/Home/Bangumi/{mikan_id}"


def feed_url(mikan_id: int) -> str:
    return f"{settings.mikan_base_url.rstrip('/')}/RSS/Bangumi?bangumiId={mikan_id}"


def search_url(title: str) -> str:
    return f"{settings.mikan_base_url.rstrip('/')}/Home/Search?{urlencode({'searchstr': title})}"


def _published(value: str) -> str | None:
    try:
        return to_iso(datetime.fromisoformat(value))
    except ValueError:
        try:
            date = parsedate_to_datetime(value)
            return to_iso(date if date.tzinfo else date.replace(tzinfo=UTC))
        except (ValueError, TypeError):
            return None


def parse_feed(content: bytes) -> list[dict]:
    xml = content.decode("utf-8-sig")
    if "<!DOCTYPE" in xml.upper() or "<!ENTITY" in xml.upper():
        raise ValueError("RSS 声明不受支持")
    channel = ET.fromstring(xml).find("channel")
    if channel is None:
        raise ValueError("RSS 格式无效")

    trusted = _SITES | {urlsplit(settings.mikan_base_url).hostname}
    releases = []
    seen = set()
    for item in channel.findall("item"):
        enclosure = item.find("enclosure")
        title = (item.findtext("title") or "").strip()
        link = enclosure.get("url", "") if enclosure is not None else ""
        if not title or not link or link in seen:
            continue
        try:
            url = urlsplit(link)
            valid = (
                url.scheme == "https"
                and url.hostname in trusted
                and not url.username
                and not url.password
                and not url.port
                and url.path.startswith("/Download/")
                and url.path.lower().endswith(".torrent")
            )
        except ValueError:
            continue
        if not valid:
            continue
        seen.add(link)
        release = item.find("{*}torrent")
        release_date = release.findtext("{*}pubDate") if release is not None else None
        date = item.findtext("pubDate") or release_date or ""
        length = enclosure.get("length", "")
        if release is not None:
            length = release.findtext("{*}contentLength") or length
        group = item.findtext("author") or item.findtext("{*}creator")
        if not group:
            match = re.match(r"^\[([^\]]{1,60})\]|^【([^】]{1,60})】", title)
            group = (match[1] or match[2]) if match else None
        episode, collection = identify(title)
        releases.append(
            {
                "title": title[:500],
                "group": group[:100] if group else None,
                "episode_no": episode,
                "collection": collection,
                "size_bytes": int(length) if length and re.fullmatch(r"\d{1,16}", length, re.ASCII) else None,
                "published_at": _published(date),
                "torrent_url": link,
            }
        )
        if len(releases) >= MAX_RELEASES:
            break
    return sorted(releases, key=lambda item: item["published_at"] or "", reverse=True)


def fetch_releases(mikan_id: int) -> list[dict]:
    """拉取限定大小的 RSS，无需账号或私有订阅令牌。"""
    url = f"{settings.mikan_base_url.rstrip('/')}/RSS/Bangumi"
    data = bytearray()
    with httpx.stream(
        "GET",
        url,
        params={"bangumiId": mikan_id},
        timeout=settings.mikan_timeout,
        follow_redirects=False,
        headers={"User-Agent": "ZFJB/1.0 (Mikan RSS reader)"},
    ) as response:
        response.raise_for_status()
        for chunk in response.iter_bytes():
            if len(data) + len(chunk) > MAX_FEED_BYTES:
                raise ValueError("RSS 超出大小限制")
            data.extend(chunk)
    return parse_feed(bytes(data))
