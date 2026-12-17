"""在线看番签名播放令牌、HLS 改写与代理。"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import threading
import time
from datetime import UTC, datetime
from urllib.parse import urljoin

import httpx
from fastapi.responses import Response, StreamingResponse

from app.core import errors
from app.core.config import settings
from app.core.errors import AppError
from app.core.timeutil import to_iso
from app.services import online_net, segment_codec

TOKEN_TTL_SECONDS = 2 * 60 * 60
_MAX_PLAYLIST = 2_000_000
_REDIRECTS = {301, 302, 303, 307, 308}
# 代理并发：每用户 8、全局 32（PRD §8.4）。
_PROXY_GLOBAL = threading.BoundedSemaphore(32)
_PROXY_USERS: dict[int, threading.BoundedSemaphore] = {}
_PROXY_USERS_LOCK = threading.Lock()


def _proxy_enter(user_id: int) -> bool:
    with _PROXY_USERS_LOCK:
        user_sem = _PROXY_USERS.get(user_id)
        if user_sem is None:
            user_sem = threading.BoundedSemaphore(8)
            _PROXY_USERS[user_id] = user_sem
    if not user_sem.acquire(blocking=False):
        return False
    if not _PROXY_GLOBAL.acquire(blocking=False):
        user_sem.release()
        return False
    return True


def _proxy_exit(user_id: int) -> None:
    _PROXY_GLOBAL.release()
    with _PROXY_USERS_LOCK:
        user_sem = _PROXY_USERS.get(user_id)
    if user_sem is not None:
        user_sem.release()


def _sign(data: str) -> str:
    return hmac.new(settings.secret_key.encode(), data.encode(), hashlib.sha256).hexdigest()


def _encode(payload: dict) -> str:
    raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=True).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode(data: str) -> dict:
    raw = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))
    payload = json.loads(raw)
    if not isinstance(payload, dict):
        raise ValueError("payload")
    return payload


def make_token(
    *,
    user_id: int,
    rule_id: int,
    anime_id: int,
    episode_key: str,
    url: str,
    referer: str = "",
    user_agent: str = "",
) -> tuple[str, str]:
    """签发 2 小时令牌；返回 (token, expires_at ISO)。"""
    expires = int(time.time()) + TOKEN_TTL_SECONDS
    payload = {
        "uid": user_id,
        "rid": rule_id,
        "aid": anime_id,
        "ek": episode_key,
        "u": url,
        "r": referer,
        "ua": user_agent[:300],
        "exp": expires,
    }
    data = _encode(payload)
    return data + "." + _sign(data), to_iso(datetime.fromtimestamp(expires, UTC))


def read_token(token: str) -> dict:
    data, _, signature = token.partition(".")
    if not data or not signature or not hmac.compare_digest(signature, _sign(data)):
        raise AppError(errors.ONLINE_PROXY_REJECTED, "播放地址不可用", http_status=403)
    try:
        payload = _decode(data)
        if int(payload["exp"]) < int(time.time()):
            raise AppError(errors.ONLINE_LINK_EXPIRED, "播放地址已过期", http_status=410)
        return payload
    except AppError:
        raise
    except (ValueError, KeyError, TypeError) as exc:
        raise AppError(errors.ONLINE_PROXY_REJECTED, "播放地址不可用", http_status=403) from exc


def verify_user(payload: dict, user_id: int) -> None:
    if int(payload.get("uid", -1)) != user_id:
        raise AppError(errors.ONLINE_PROXY_REJECTED, "播放地址不可用", http_status=403)


def _context(payload: dict) -> dict:
    return {
        "user_id": int(payload["uid"]),
        "rule_id": int(payload["rid"]),
        "anime_id": int(payload["aid"]),
        "episode_key": str(payload["ek"]),
        "referer": str(payload.get("r") or ""),
        "user_agent": str(payload.get("ua") or ""),
    }


def _proxy_uri(uri: str, base: str, payload: dict) -> str:
    absolute = urljoin(base, uri)
    token, _ = make_token(url=absolute, **_context(payload))
    return f"{settings.api_prefix}/online/play/{token}"


def rewrite_playlist(text: str, base: str, payload: dict) -> str:
    """改写子清单、分片、EXT-X-KEY、EXT-X-MAP、EXT-X-MEDIA 的所有 URI。"""
    try:
        online_net.validate_playlist(text, base)
    except online_net.UnsafeURL as exc:
        raise AppError(errors.ONLINE_HLS_INVALID, "播放清单包含不安全地址") from exc
    lines = []
    for line in text.splitlines():
        if line.startswith("#"):
            lines.append(
                online_net.HLS_URI_ATTR.sub(lambda match: f'URI="{_proxy_uri(match.group(2), base, payload)}"', line)
            )
        elif line.strip():
            lines.append(_proxy_uri(line.strip(), base, payload))
        else:
            lines.append(line)
    return "\n".join(lines) + "\n"


def _headers(payload: dict, *, range_header: str | None = None) -> dict[str, str]:
    headers = {
        "User-Agent": str(payload.get("ua") or "") or online_net.DEFAULT_UA,
        "Referer": str(payload.get("r") or ""),
        "Accept": "*/*",
        "Accept-Encoding": "identity",
    }
    if range_header:
        headers["Range"] = range_header
    return headers


async def _request_following(
    client: httpx.AsyncClient, method: str, url: str, headers: dict[str, str], *, follow: int = 3
) -> tuple[httpx.Response, str]:
    current = url
    for hop in range(follow + 1):
        try:
            online_net.validate_url(current)
        except online_net.UnsafeURL as exc:
            raise AppError(errors.ONLINE_PROXY_REJECTED, "上游地址不合法", http_status=403) from exc
        for attempt in range(2):
            try:
                response = await client.send(client.build_request(method, current, headers=headers), stream=True)
            except httpx.TimeoutException as exc:
                raise AppError(errors.ONLINE_SOURCE_UNREACHABLE, "源站响应超时", http_status=504) from exc
            except httpx.HTTPError as exc:
                if not attempt and isinstance(exc, (httpx.NetworkError, httpx.RemoteProtocolError)):
                    continue
                raise AppError(errors.ONLINE_SOURCE_UNREACHABLE, "源站暂时不可用", http_status=502) from exc
            if attempt or response.status_code not in (502, 503, 504):
                break
            await response.aclose()
        if response.status_code in _REDIRECTS:
            location = response.headers.get("location")
            await response.aclose()
            if not location or hop == follow:
                raise AppError(errors.ONLINE_PROXY_REJECTED, "上游重定向过多", http_status=200)
            current = urljoin(current, location)
            continue
        return response, current
    raise AppError(errors.ONLINE_PROXY_REJECTED, "上游重定向过多", http_status=200)


def _upstream_error(status: int) -> AppError:
    if status in (401, 403, 429):
        return AppError(errors.ONLINE_SOURCE_REJECTED, "源站拒绝了请求", http_status=403)
    return AppError(errors.ONLINE_SOURCE_UNREACHABLE, "源站暂时不可用", http_status=502)


_RANGE_RE = re.compile(r"^\s*bytes=(\d*)-(\d*)\s*$", re.I)


def _clamp_range(range_header: str | None, limit: int) -> str:
    """把客户端 Range 收敛成不超过 limit 的有限窗口。

    浏览器播 mp4 时常发 `bytes=0-`（无上界），上游就按整文件回 200，
    几十上百 MB 会被大小上限判死。这里统一改成有限窗口，浏览器再自己续段。
    已经足够小的 Range 原样透传；`bytes=-N`（取尾部）语义特殊，不动。
    """
    match = _RANGE_RE.match(range_header or "")
    if not match:
        return f"bytes=0-{max(limit, 1) - 1}"
    start_text, end_text = match.group(1), match.group(2)
    if not start_text:
        return range_header or ""
    start = int(start_text)
    if end_text and 0 < int(end_text) - start + 1 <= limit:
        return f"bytes={start}-{int(end_text)}"
    return f"bytes={start}-{start + max(limit, 1) - 1}"


async def serve(
    token: str, user_id: int, *, method: str, range_header: str | None
) -> Response:
    """请求令牌后代理上游；支持 HEAD、Range、HLS 改写。"""
    payload = read_token(token)
    verify_user(payload, user_id)
    url = str(payload.get("u") or "")
    if not url:
        raise AppError(errors.ONLINE_PROXY_REJECTED, "播放地址不可用", http_status=403)
    try:
        online_net.validate_url(url)
    except online_net.UnsafeURL as exc:
        raise AppError(errors.ONLINE_PROXY_REJECTED, "播放地址不合法", http_status=403) from exc
    is_mp4 = url.split("?", 1)[0].lower().endswith(".mp4")
    if method != "HEAD" and not online_net.is_hls_url(url) and (range_header or is_mp4):
        # 浏览器播 mp4（尤其移动端 Chrome/Safari）常发 `Range: bytes=0-`（无上界），
        # 上游会按整文件回 200，几十上百 MB 直接被大小上限判死。
        # 收敛成有限窗口后上游回 206，浏览器自己接着要下一段。
        range_header = _clamp_range(range_header, settings.online_proxy_max_bytes)
    if not _proxy_enter(user_id):
        raise AppError(errors.RATE_LIMITED, "播放请求过多，请稍后再试", http_status=429)

    released = False
    client = httpx.AsyncClient(timeout=settings.online_timeout, follow_redirects=False)
    try:
        response, final_url = await _request_following(
            client, method, url, _headers(payload, range_header=range_header)
        )
        if response.status_code >= 400:
            status = response.status_code
            await response.aclose()
            raise _upstream_error(status)

        out = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "Accept-Ranges": "bytes"}
        for key in ("content-type", "content-length", "content-range", "last-modified", "etag"):
            if key in response.headers:
                out[key] = response.headers[key]

        if method == "HEAD":
            status = response.status_code
            await response.aclose()
            await client.aclose()
            _proxy_exit(user_id)
            released = True
            return Response(status_code=status, headers=out)

        content_type = response.headers.get("content-type", "").lower()
        is_hls = online_net.is_hls_url(final_url) or "mpegurl" in content_type
        if is_hls:
            try:
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > _MAX_PLAYLIST:
                        raise AppError(errors.ONLINE_HLS_INVALID, "播放清单超出大小限制")
            finally:
                await response.aclose()
            text = body.decode("utf-8", errors="replace")
            if not text.lstrip().startswith("#EXTM3U"):
                await client.aclose()
                raise AppError(errors.ONLINE_HLS_INVALID, "播放清单格式异常")
            await client.aclose()
            result = Response(
                rewrite_playlist(text, final_url, payload),
                media_type="application/vnd.apple.mpegurl",
                headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
            )
            _proxy_exit(user_id)
            released = True
            return result

        max_bytes = settings.online_proxy_max_bytes
        try:
            declared = int(response.headers.get("content-length") or 0)
        except ValueError:
            declared = 0
        if declared > max_bytes:
            await response.aclose()
            await client.aclose()
            raise AppError(errors.ONLINE_PROXY_REJECTED, "播放资源超出大小限制")

        if segment_codec.needs_carve(content_type, b""):
            # 图片掩码流：必须整段读完再切，不能边读边发。
            try:
                raw = bytearray()
                async for chunk in response.aiter_raw():
                    raw.extend(chunk)
                    if len(raw) > max_bytes:
                        raise AppError(errors.ONLINE_PROXY_REJECTED, "播放资源超出大小限制")
            finally:
                await response.aclose()
                await client.aclose()
            carved = segment_codec.carve_ts(bytes(raw))
            _proxy_exit(user_id)
            released = True
            if carved is None:
                raise AppError(errors.ONLINE_PROXY_REJECTED, "该分片无法解出视频数据")
            headers = {**out, "content-type": "video/mp2t", "X-Masked-Segment": "carved"}
            headers.pop("content-length", None)
            return Response(carved, status_code=200, headers=headers)

        iterator = response.aiter_raw()
        try:
            first = await iterator.__anext__()
        except StopAsyncIteration:
            first = b""

        if segment_codec.needs_carve(content_type, first[:16]):
            # 图片掩码流：必须整段读完再切，不能边读边发。
            try:
                raw = bytearray(first)
                async for chunk in iterator:
                    raw.extend(chunk)
                    if len(raw) > max_bytes:
                        raise AppError(errors.ONLINE_PROXY_REJECTED, "播放资源超出大小限制")
            finally:
                await response.aclose()
                await client.aclose()
            carved = segment_codec.carve_ts(bytes(raw))
            _proxy_exit(user_id)
            released = True
            if carved is None:
                raise AppError(errors.ONLINE_PROXY_REJECTED, "该分片无法解出视频数据")
            headers = {**out, "content-type": "video/mp2t", "X-Masked-Segment": "carved"}
            headers.pop("content-length", None)
            return Response(carved, status_code=200, headers=headers)

        async def stream():
            sent = 0
            try:
                if first:
                    sent += len(first)
                    yield first
                async for chunk in iterator:
                    sent += len(chunk)
                    if sent > max_bytes:
                        break
                    yield chunk
            finally:
                try:
                    await response.aclose()
                    await client.aclose()
                finally:
                    _proxy_exit(user_id)

        return StreamingResponse(stream(), status_code=response.status_code, headers=out)
    except BaseException:
        # StreamingResponse 的生成器会自行关闭；这里只在非流式路径兜底。
        try:
            if not client.is_closed:
                await client.aclose()
        finally:
            if not released:
                _proxy_exit(user_id)
        raise
