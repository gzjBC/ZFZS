"""苹果 CMS（maccms）播放页适配：从 player_aaaa + playerconfig.js 还原真正播放地址。

这类站点的分集页不直接给 m3u8，而是：

    <script>var player_aaaa={"encrypt":1,"from":"cyfunB","url":"%68%74%74%70..."}</script>

- `encrypt=1`：`url` 是整段 URL 编码的明文（unescape 即可）；
- `encrypt=2`：`url` 多数是密文，必须原样交给站点的解析接口；但换皮站常把它写成
  `base64(escape(明文))`，这种可以直接还原成真地址（见 `decode_encrypted`）；
- 是否要走解析接口由 `MacPlayerConfig.player_list[from].parse` 决定：
  `parse` 为空（或 `/`）时直接用 url，否则拼成 `<parse><urlencoded url>`。

解析接口返回的是一个播放器页面，m3u8 就写在里面，所以这里顺带嗅一层。
非标端口的解析接口（例如 `:8585`）会被 `online_net` 的端口策略拒绝，按不可用跳过。
"""

from __future__ import annotations

import base64
import binascii
import json
import re
from urllib.parse import quote, unquote, urljoin, urlsplit

from app.services import online_net

_MAX_TEXT = 4_000_000
_PLAYER_RE = re.compile(r"var\s+player_aaaa\s*=\s*(\{.*?\})\s*;?\s*</script>", re.S)
_LIST_KEY = "MacPlayerConfig.player_list"
_SNIFF = re.compile(r"https?://[^\"'\\\s<>]+?\.(?:m3u8|mp4)(?:\?[^\"'\\\s<>]*)?", re.I)
_PLAYLIST_KEYS = ("m3u8", "mp4")
# 解析页模板里自带的演示流，不是这一集的地址。
_DEMO_HOSTS = ("test-streams.mux.dev", "bitdash", "bitmovin", "dash.akamaized.net", "demo.unified-streaming")
# 解析页常带贴片广告，这些词出现在 URL 里基本不是正片。
_AD_HINTS = ("/mkt/", "/ads/", "/advert", "tvc", "banner", "promo", "trailer", "preview", "guanggao")


def supports(html: str) -> bool:
    """判断是不是苹果 CMS 播放页。"""
    return "player_aaaa" in html or _LIST_KEY in html


def _balanced(text: str, start: int) -> str:
    """从 text[start]（必须是 `{`）开始取配平的 JSON 片段，跳过字符串内括号。"""
    depth = 0
    in_string = False
    escaped = False
    for index in range(start, len(text)):
        char = text[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return text[start:index + 1]
    return ""


def player_data(html: str) -> dict:
    """取出 player_aaaa 的字典；没有就返回空字典。"""
    match = _PLAYER_RE.search(html)
    if not match:
        return {}
    try:
        data = json.loads(match.group(1))
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def player_list(config: str) -> dict:
    """从 playerconfig.js 里取出 player_list（线路 key -> {show, parse, ...}）。"""
    index = config.find(_LIST_KEY)
    if index < 0:
        return {}
    brace = config.find("{", index)
    if brace < 0:
        return {}
    raw = _balanced(config, brace)
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _config_url(page_url: str) -> str:
    return urljoin(page_url, "/static/js/playerconfig.js")


def decode_encrypted(raw_url: str) -> str:
    """还原 `encrypt=2` 里 `base64(escape(明文地址))` 这种写法。

    真密文（站点私钥加密）会解码失败或得到不以 http 开头的乱码，返回空串，
    由调用方继续走解析接口，行为与旧版一致。
    """
    text = unquote(str(raw_url or "")).strip()
    if not text:
        return ""
    try:
        plain = base64.b64decode(text + "=" * (-len(text) % 4), validate=True)
    except (binascii.Error, ValueError):
        return ""
    restored = unquote(plain.decode("utf-8", "ignore")).strip()
    return restored if restored.startswith(("http://", "https://")) else ""


def _is_media(value: str) -> bool:
    path = urlsplit(value).path.lower()
    return path.endswith((".m3u8", ".mp4"))


def _looks_like_address(value: str) -> bool:
    """判断 encrypt 明文是否真的是「地址」。

    网盘点播线路会把网盘文件 ID 塞进 url（如 `tos-cn-i-xxx/8f85...`），
    拼成页面地址必然 404，不该当候选浪费一次探测。
    """
    text = value.strip()
    return text.startswith(("http://", "https://", "//", "/", "./", "../"))


def _sniff_media(text: str) -> list[str]:
    """从解析页里嗅出可播地址，保持出现顺序去重（跳过播放器自带的演示流）。"""
    found: list[str] = []
    for match in _SNIFF.findall(text.replace("\\/", "/")):
        item = unquote(match)
        lowered = item.lower()
        host = (urlsplit(item).hostname or "").lower()
        if any(demo in host for demo in _DEMO_HOSTS):
            continue
        if any(key in lowered for key in _PLAYLIST_KEYS) and item not in found:
            found.append(item)
    return found


def _looks_like_ad(url: str) -> bool:
    lowered = url.lower()
    return any(hint in lowered for hint in _AD_HINTS)


def _same_site(url: str, *hosts: str) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    if not host:
        return False
    return any(host == base or host.endswith("." + base) for base in hosts if base)


def _usable_parse_media(url: str, page_url: str, parser_url: str) -> bool:
    """解析页里的媒体能否当这一集的正片。

    贴片广告几乎都是跨域 mp4（如 consumer.huawei.com/.../tvc-video.mp4），
    而正片即使跨域也多为 m3u8。所以跨域 mp4 和带广告特征的地址一律不采纳：
    宁可这条线路解析失败让上层换源，也不要播出错误的内容。
    """
    if _looks_like_ad(url):
        return False
    if urlsplit(url).path.lower().endswith(".m3u8"):
        return True
    return _same_site(url, urlsplit(page_url).hostname or "", urlsplit(parser_url).hostname or "")


def candidates(
    html: str,
    page_url: str,
    rule: dict,
    *,
    fetch=None,
) -> list[tuple[str, str]]:
    """返回 [(播放地址, 来源)]；来源取 `maccms:direct` / `maccms:parse`。

    `fetch(url, headers)` 可注入，默认用 `online_net.fetch`，方便测试。
    """
    if not supports(html) or len(html) > _MAX_TEXT:
        return []
    data = player_data(html)
    raw_url = str(data.get("url") or "").strip()
    if not raw_url:
        return []
    encrypt = str(data.get("encrypt") or "1")
    # encrypt=2 是密文，只对解析接口有意义；encrypt=1 直接 unquote。
    media_url = unquote(raw_url) if encrypt in ("1", "") else raw_url
    if not media_url:
        return []
    fetch = fetch or online_net.fetch
    headers = online_net.default_headers(rule)

    resolved: list[tuple[str, str]] = []
    seen: set[str] = set()

    def add(value: str, source: str) -> None:
        value = value.strip()
        if not value or value in seen:
            return
        seen.add(value)
        resolved.append((value, source))

    config: dict = {}
    from_key = str(data.get("from") or "")
    try:
        config = player_list(online_net.decode_text(fetch(_config_url(page_url), headers=headers)))
    except (online_net.UpstreamError, online_net.UnsafeURL):
        config = {}
    entry = config.get(from_key) or {}
    parse = str(entry.get("parse") or "").strip()

    # encrypt=1 的 url 就是明文真地址，优先级最高；解析接口只作补充。
    if encrypt in ("1", ""):
        if _looks_like_address(media_url):
            add(media_url, "maccms:direct")
    else:
        # encrypt=2 里有一部分只是 base64 包过的明文，能还原就不必绕解析接口。
        plain = decode_encrypted(raw_url)
        if plain:
            if _is_media(plain):
                add(plain, "maccms:direct")
            else:
                try:
                    page = fetch(plain, headers=headers)
                except (online_net.UpstreamError, online_net.UnsafeURL):
                    page = None
                if page is not None:
                    for item in _sniff_media(online_net.decode_text(page)):
                        if _looks_like_ad(item):
                            continue
                        add(item, "maccms:direct")

    if not parse or parse == "/":
        # 线路自己给直链：真 m3u8 直接可用，嵌套播放页交给上层继续挖。
        return resolved

    target = parse + quote(media_url, safe="")
    try:
        online_net.validate_url(target)
    except online_net.UnsafeURL:
        # 解析接口在非标端口（如 :8585），当前策略不放行，按不可用处理。
        return resolved
    try:
        page = fetch(target, headers=headers)
    except (online_net.UpstreamError, online_net.UnsafeURL):
        return resolved
    text = online_net.decode_text(page)
    for item in _sniff_media(text):
        if not _usable_parse_media(item, page.url, target):
            continue
        add(item, "maccms:parse")
    add(target, "maccms:parse")
    return resolved
