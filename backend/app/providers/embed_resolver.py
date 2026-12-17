"""嵌入播放器二次解析。

分集页里常常没有 ``m3u8`` / ``mp4``，而是一个 ``<iframe>`` 指向第三方播放器页，
由该前端再向后端换一次带签名的播放地址（地址本身不出现在任何 HTML 里）。
本模块对这类「可确定性复现」的嵌入协议做服务端解析：只发 HTTP 请求，
不执行页面 JS，也不模拟浏览器。

要新增站点支持，往 ``_ADAPTERS`` 里加一个适配器即可（见 ``_HhPlayer``）。
"""

from __future__ import annotations

import json
import re
from html import unescape
from urllib.parse import urljoin, urlsplit

from app.services import online_net

_MAX_EMBEDS = 3
_IFRAME = re.compile(r"<iframe\b[^>]*>", re.I)
_SRC_ATTRS = ("src", "data-src", "data-url")
_SKIP_PREFIX = ("about:", "blob:", "data:", "javascript:")


class _Adapter:
    """一个嵌入播放器协议的识别与解析。"""

    name = ""

    def detect(self, html: str) -> bool:  # pragma: no cover - 由子类实现
        raise NotImplementedError

    def resolve(self, embed_url: str, html: str, headers: dict[str, str]) -> str:  # pragma: no cover
        raise NotImplementedError


class _HhPlayer(_Adapter):
    """``hhplayer`` 系列播放器：页面内联 BOOTSTRAP，向同源 ``/api/parse`` 换签名地址。

    协议：``window.__HHJX_BOOTSTRAP__={"url","t","key",...}``，
    再 POST ``{Origin}/api/parse`` 提交 ``{url,t,key,client_fallback}``，
    成功返回 ``{"code":200,"url":"http://.../playlist/xxx.m3u8?expires=&sign="}``。
    """

    name = "hhplayer"
    _BOOT = re.compile(r"__HHJX_BOOTSTRAP__\s*=\s*(\{.*?\})\s*;", re.S)

    def detect(self, html: str) -> bool:
        return "__HHJX_BOOTSTRAP__" in html

    def resolve(self, embed_url: str, html: str, headers: dict[str, str]) -> str:
        match = self._BOOT.search(html)
        if not match:
            return ""
        try:
            boot = json.loads(match.group(1))
        except ValueError:
            return ""
        if not isinstance(boot, dict):
            return ""
        cipher = boot.get("url")
        issued = boot.get("t")
        key = boot.get("key")
        if not isinstance(cipher, str) or not cipher or issued is None or not isinstance(key, str) or not key:
            return ""
        parts = urlsplit(embed_url)
        origin = f"{parts.scheme}://{parts.netloc}"
        payload = {"url": cipher, "t": issued, "key": key, "client_fallback": False}
        result = online_net.fetch(
            origin + "/api/parse",
            method="POST",
            headers={
                **headers,
                "Content-Type": "application/json",
                "Origin": origin,
                "Referer": embed_url,
            },
            json_body=payload,
        )
        if result.status >= 400:
            return ""
        try:
            data = json.loads(online_net.decode_bytes(result.content))
        except ValueError:
            return ""
        if not isinstance(data, dict) or data.get("code") != 200:
            return ""
        url = data.get("url")
        return url.strip() if isinstance(url, str) else ""


class _LiteralMedia(_Adapter):
    """仅识别播放器直接提供的媒体常量，不执行脚本或计算表达式。"""

    name = "literal"
    _URL = re.compile(r"""\b(?:var|let|const)\s+Vurl\s*=\s*(['"])(https?://[^'"\s]+)\1\s*;""", re.I)

    def detect(self, html: str) -> bool:
        return self._URL.search(html) is not None

    def resolve(self, embed_url: str, html: str, headers: dict[str, str]) -> str:
        match = self._URL.search(html)
        if not match:
            return ""
        url = match[2]
        return url if urlsplit(url).path.lower().endswith((".m3u8", ".mp4")) else ""


_ADAPTERS: tuple[type[_Adapter], ...] = (_HhPlayer, _LiteralMedia)


def extract_embeds(content: bytes | str, page_url: str) -> list[str]:
    """页面里的 iframe 地址（去重、只保留 http/https 绝对地址）。"""
    text = online_net.decode_bytes(content) if isinstance(content, bytes) else content
    found: list[str] = []
    seen: set[str] = set()
    for tag in _IFRAME.findall(text):
        for attr in _SRC_ATTRS:
            match = re.search(rf'\b{attr}\s*=\s*["\']([^"\']+)["\']', tag, re.I)
            if not match:
                continue
            value = unescape(match.group(1)).strip()
            if not value or value.lower().startswith(_SKIP_PREFIX):
                break
            absolute = urljoin(page_url, value)
            if urlsplit(absolute).scheme not in ("http", "https") or absolute in seen:
                break
            seen.add(absolute)
            found.append(absolute)
            break
    return found


def resolve(embed_url: str, headers: dict[str, str]) -> tuple[str, str]:
    """解析单个嵌入页，返回 (媒体地址, 适配器名)；识别不了返回 ("", "")。"""
    page = online_net.fetch(embed_url, headers=headers, embed=True)
    if page.status >= 400:
        return "", ""
    html = online_net.decode_bytes(page.content)
    for adapter in _ADAPTERS:
        instance = adapter()
        if not instance.detect(html):
            continue
        return instance.resolve(embed_url, html, headers), instance.name
    return "", ""


def candidates(content: bytes | str, page_url: str, rule: dict) -> list[tuple[str, str]]:
    """分集页静态抓不到地址时的兜底：跟进 iframe 拿签名播放地址。

    返回 ``[(地址, 来源)]``，来源形如 ``embed:hhplayer``；任一环节失败都跳过该 iframe。
    """
    headers = online_net.default_headers(rule)
    result: list[tuple[str, str]] = []
    for embed_url in extract_embeds(content, page_url)[:_MAX_EMBEDS]:
        try:
            url, name = resolve(embed_url, headers)
        except (online_net.UpstreamError, online_net.UnsafeURL, ValueError):
            continue
        if url:
            result.append((url, f"embed:{name}"))
    return result
