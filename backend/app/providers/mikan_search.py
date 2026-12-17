"""从蜜柑公开搜索页读取候选及可核验的作品标识。"""

import re
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass, replace
from html.parser import HTMLParser

import httpx

from app.core.config import settings
from app.services.title_match import series_keyword

_SUBJECT_PATH = re.compile(r"/Home/Bangumi/([1-9][0-9]{0,8})/?", re.I)
_COVER_MONTH = re.compile(r"/images/Bangumi/([0-9]{6})/")
_BANGUMI_LINK = re.compile(
    r'Bangumi番组计划链接[：:][^<]*(?:<br\s*/?>\s*)?<a\b[^>]*\bhref=["\']'
    r'https?://(?:bgm\.tv|bangumi\.tv|chii\.in)/subject/([1-9][0-9]{0,8})/?["\']',
    re.I,
)
_FEED_TITLE = re.compile(r"<channel(?:\s[^>]*)?>[^<]*<title>(.*?)</title>", re.S)


@dataclass(frozen=True, slots=True)
class Candidate:
    mikan_id: int
    title: str
    cover_month: str = ""
    bangumi_id: str = ""


class _SearchResults(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.items: dict[int, Candidate] = {}
        self.current_id = None
        self.cover_month = ""
        self.title: list[str] = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "a":
            href = attrs.get("href") or ""
            match = _SUBJECT_PATH.fullmatch(href)
            self.current_id = int(match[1]) if match else None
            self.cover_month = ""
            self.title = []
        elif self.current_id is not None:
            cover = _COVER_MONTH.search(attrs.get("data-src") or attrs.get("src") or "")
            if cover:
                self.cover_month = cover[1]

    def handle_data(self, data):
        if self.current_id is not None and data.strip():
            self.title.append(data.strip())

    def handle_endtag(self, tag):
        if tag != "a" or self.current_id is None:
            return
        title = " ".join(self.title)[:200]
        if title:
            self.items.setdefault(self.current_id, Candidate(self.current_id, title, self.cover_month))
        self.current_id = None


def _prefix(path: str, limit: int, params: dict | None = None) -> str:
    url = settings.mikan_base_url.rstrip("/") + path
    data = bytearray()
    with httpx.stream(
        "GET",
        url,
        params=params,
        timeout=settings.mikan_timeout,
        follow_redirects=False,
        headers={"User-Agent": "ZFJB/1.0 (Mikan catalog reader)"},
    ) as response:
        response.raise_for_status()
        for chunk in response.iter_bytes(chunk_size=16_384):
            data.extend(chunk[: limit - len(data)])
            if len(data) >= limit:
                break
    return data.decode("utf-8-sig", errors="replace")


def search(titles: list[str]) -> list[Candidate]:
    last_error = None
    succeeded = False
    # 有些站内索引只收录系列名。原名和译名均无结果时，再用系列名补查一次。
    queries = list(titles)
    for name in reversed(titles):
        base = series_keyword(name)
        if base not in queries:
            queries.append(base)
            break
    for title in queries:
        try:
            html = _prefix("/Home/Search", 1_000_000, {"searchstr": title})
        except httpx.HTTPError as exc:
            last_error = exc
            continue
        succeeded = True
        parser = _SearchResults()
        parser.feed(html)
        if parser.items:
            return list(parser.items.values())
    if not succeeded and last_error is not None:
        raise last_error
    return []


def _with_bangumi_id(candidate: Candidate) -> Candidate:
    try:
        html = _prefix(f"/Home/Bangumi/{candidate.mikan_id}", 131_072)
    except httpx.HTTPError:
        return candidate
    match = _BANGUMI_LINK.search(html)
    return replace(candidate, bangumi_id=match[1]) if match else candidate


def verify_candidates(candidates: list[Candidate], timeout: float) -> list[Candidate]:
    """在剩余时间内核验全组候选。超时交由用户从原始列表中选择。"""
    if not candidates or timeout <= 0:
        return []
    pool = ThreadPoolExecutor(max_workers=4)
    try:
        futures = [pool.submit(_with_bangumi_id, row) for row in candidates]
        _, pending = wait(futures, timeout=timeout)
        return [] if pending else [future.result() for future in futures]
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


def feed_title(mikan_id: int) -> str:
    """读取公开订阅标题，供旧番详情页不可用时核验。"""
    from html import unescape

    xml = _prefix("/RSS/Bangumi", 32_768, {"bangumiId": mikan_id})
    match = _FEED_TITLE.search(xml)
    return unescape(match[1]).removeprefix("Mikan Project - ").strip() if match else ""
