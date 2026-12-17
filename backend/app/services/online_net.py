"""在线看番上游访问：SSRF 校验、受限抓取与编码识别。"""

from __future__ import annotations

import ipaddress
import re
import socket
from dataclasses import dataclass
from time import monotonic
from urllib.parse import urljoin, urlsplit

import httpx

from app.core.config import settings

DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
_ALLOWED_PORTS = {80, 443}
_REDIRECTS = {301, 302, 303, 307, 308}
# is_global 未覆盖的共享/特殊网段，显式拒绝。
_BLOCKED_NETWORKS = (
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("192.0.0.0/24"),
    ipaddress.ip_network("198.18.0.0/15"),
)
_META_CHARSET = re.compile(rb'<meta[^>]+charset=["\']?\s*([\w-]+)', re.I)
_HEADER_CHARSET = re.compile(r"charset=([\w-]+)", re.I)


class UnsafeURL(ValueError):
    """URL 不满足协议 / 端口 / 公网地址要求。"""


class UpstreamError(Exception):
    """上游请求失败；status=0 表示超时或连接失败。"""

    def __init__(self, message: str, *, status: int = 0, timeout: bool = False) -> None:
        self.status = status
        self.timeout = timeout
        super().__init__(message)


@dataclass(slots=True)
class FetchResult:
    status: int
    headers: dict[str, str]
    content: bytes
    url: str


def validate_url(url: str, *, embed: bool = False) -> str:
    """默认只允许 80/443。嵌入页可单独配置 HTTPS 主机与端口，仍须全部解析到公网。"""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError as exc:
        raise UnsafeURL("地址格式不合法") from exc
    if parts.scheme not in ("http", "https"):
        raise UnsafeURL("只支持 http/https 地址")
    if not parts.hostname or parts.username is not None or parts.password is not None or "\\" in parts.netloc:
        raise UnsafeURL("地址缺少主机或包含用户信息")
    if port is None:
        port = 443 if parts.scheme == "https" else 80
    if port not in _ALLOWED_PORTS:
        allowed = {item.strip().lower() for item in settings.online_embed_https_hosts.split(",")}
        if not (embed and parts.scheme == "https" and port and f"{parts.hostname}:{port}" in allowed):
            raise UnsafeURL("只允许 80/443 端口")
    try:
        infos = socket.getaddrinfo(parts.hostname, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, OSError) as exc:
        raise UnsafeURL("域名无法解析") from exc
    if not infos:
        raise UnsafeURL("域名无法解析")
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        if not ip.is_global or any(ip in network for network in _BLOCKED_NETWORKS):
            raise UnsafeURL("只允许公网地址")
    return url


def fetch(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    data: dict[str, str] | None = None,
    json_body: object | None = None,
    timeout: float | None = None,
    max_bytes: int = 2_000_000,
    follow: int = 3,
    truncate: bool = False,
    embed: bool = False,
) -> FetchResult:
    """带 SSRF 校验的同步抓取；重定向逐跳重新校验，响应体有上限。

    ``json_body`` 用于 JSON POST（部分播放器解析接口只收 JSON），与 ``data`` 互斥。
    ``truncate`` 为真时超限就截断返回（探活用），否则按错误处理。
    """
    deadline = timeout if timeout is not None else settings.online_timeout
    current = url
    try:
        with httpx.Client(timeout=deadline, follow_redirects=False) as client:
            for hop in range(follow + 1):
                validate_url(current, embed=embed)
                with client.stream(
                    method, current, headers=headers, data=data, json=json_body
                ) as response:
                    if response.status_code in _REDIRECTS:
                        location = response.headers.get("location")
                        if not location or hop == follow:
                            raise UpstreamError("重定向次数过多", status=response.status_code)
                        current = urljoin(str(response.url), location)
                        continue
                    content = bytearray()
                    for chunk in response.iter_bytes():
                        content.extend(chunk)
                        if len(content) > max_bytes:
                            if truncate:
                                del content[max_bytes:]
                                break
                            raise UpstreamError("响应体超出限制", status=response.status_code)
                    return FetchResult(
                        response.status_code,
                        {key.lower(): value for key, value in response.headers.items()},
                        bytes(content),
                        str(response.url),
                    )
    except httpx.TimeoutException as exc:
        raise UpstreamError("上游响应超时", timeout=True) from exc
    except httpx.HTTPError as exc:
        raise UpstreamError(f"上游请求失败：{exc}") from exc
    raise UpstreamError("重定向次数过多")


@dataclass(slots=True)
class SpeedResult:
    """一次只读测速的结果；mbps 是从首字节起算的实测吞吐。"""

    ok: bool
    mbps: float = 0.0
    latency_ms: int = 0
    bytes_read: int = 0
    total_bytes: int = 0
    status: int = 0
    error: str = ""


def _payload_size(headers: httpx.Headers) -> int:
    """取响应代表的对象总大小：优先 Content-Range 的 total，其次 Content-Length。"""
    content_range = headers.get("content-range", "")
    if "/" in content_range:
        tail = content_range.rsplit("/", 1)[1].strip()
        if tail.isdigit():
            return int(tail)
    length = headers.get("content-length", "").strip()
    return int(length) if length.isdigit() else 0


def measure(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    budget_bytes: int = 600_000,
    timeout: float = 8.0,
    follow: int = 3,
) -> SpeedResult:
    """只读测速：读完预算字节就断开，返回首字节延迟与吞吐。

    不做整段下载，目的是用很小的流量判断这条源在当前网络下够不够播，
    所以结果用于排序和淘汰，不作为带宽承诺。
    """
    current = url
    started = monotonic()
    try:
        with httpx.Client(timeout=timeout, follow_redirects=False) as client:
            for hop in range(follow + 1):
                validate_url(current)
                request_headers = dict(headers or {})
                request_headers["Range"] = f"bytes=0-{budget_bytes - 1}"
                with client.stream("GET", current, headers=request_headers) as response:
                    if response.status_code in _REDIRECTS:
                        location = response.headers.get("location")
                        if not location or hop == follow:
                            return SpeedResult(False, status=response.status_code, error="重定向次数过多")
                        current = urljoin(str(response.url), location)
                        continue
                    if response.status_code >= 400:
                        return SpeedResult(
                            False, status=response.status_code, error=f"HTTP {response.status_code}"
                        )
                    first_at: float | None = None
                    whole = _payload_size(response.headers)
                    total = 0
                    for chunk in response.iter_bytes():
                        if first_at is None:
                            first_at = monotonic()
                        total += len(chunk)
                        if total >= budget_bytes or monotonic() - started > timeout:
                            break
                    finished = monotonic()
                    if first_at is None or total == 0:
                        return SpeedResult(False, status=response.status_code, error="没有收到数据")
                    window = max(finished - first_at, 0.05)
                    return SpeedResult(
                        True,
                        mbps=round(total * 8 / window / 1_000_000, 2),
                        latency_ms=int((first_at - started) * 1000),
                        bytes_read=total,
                        total_bytes=whole,
                        status=response.status_code,
                    )
    except httpx.TimeoutException:
        return SpeedResult(False, error="测速超时")
    except UnsafeURL as exc:
        return SpeedResult(False, error=str(exc))
    except httpx.HTTPError as exc:
        return SpeedResult(False, error=f"测速失败：{exc}")
    return SpeedResult(False, error="重定向次数过多")


def decode_bytes(content: bytes) -> str:
    """无响应头时按 meta 判断编码；UTF-8 失败回退 GB18030。"""
    candidates: list[str] = []
    meta = _META_CHARSET.search(content[:4096])
    if meta:
        candidates.append(meta.group(1).decode("ascii", errors="ignore"))
    for charset in candidates:
        try:
            return content.decode(charset)
        except (LookupError, UnicodeDecodeError):
            continue
    try:
        return content.decode("utf-8-sig")
    except UnicodeDecodeError:
        return content.decode("gb18030", errors="replace")


def decode_text(result: FetchResult) -> str:
    """按响应头 / meta 判断编码；UTF-8 失败回退 GB18030。"""
    content = result.content
    candidates: list[str] = []
    header_type = result.headers.get("content-type", "")
    match = _HEADER_CHARSET.search(header_type)
    if match:
        candidates.append(match.group(1))
    meta = _META_CHARSET.search(content[:4096])
    if meta:
        candidates.append(meta.group(1).decode("ascii", errors="ignore"))
    for charset in candidates:
        try:
            return content.decode(charset)
        except (LookupError, UnicodeDecodeError):
            continue
    try:
        return content.decode("utf-8-sig")
    except UnicodeDecodeError:
        return content.decode("gb18030", errors="replace")


def default_headers(rule: dict) -> dict[str, str]:
    user_agent = str(rule.get("userAgent") or "").strip() or DEFAULT_UA
    referer = str(rule.get("referer") or "").strip() or str(rule.get("baseURL") or "")
    return {
        "User-Agent": user_agent,
        "Referer": referer,
        "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.6",
    }


def is_hls_url(url: str) -> bool:
    return urlsplit(url).path.lower().endswith(".m3u8")


HLS_URI_ATTR = re.compile(r"""URI=(["'])(.*?)\1""")


def validate_playlist(text: str, base: str) -> None:
    """探活与转发采用同一检查。只在本次清单内合并同源 DNS 查询，实际请求仍逐跳校验。"""
    checked = set()
    for line in text.splitlines():
        if not line.strip():
            continue
        refs = (m[2] for m in HLS_URI_ATTR.finditer(line)) if line.startswith("#") else [line.strip()]
        for ref in refs:
            try:
                absolute = urljoin(base, ref)
                parsed = urlsplit(absolute)
            except ValueError as exc:
                raise UnsafeURL("播放清单地址不合法") from exc
            origin = (parsed.scheme, parsed.netloc)
            if origin not in checked:
                validate_url(absolute)
                checked.add(origin)
