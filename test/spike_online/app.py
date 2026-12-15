r"""在线看番技术验证：签名令牌 + HLS 改写 + MP4 Range 代理。

仅用于本地 spike，不是生产代码；验证完可整目录删除。
运行：
    cd test/spike_online
    ..\..\backend\.venv\Scripts\python.exe -m uvicorn app:app --host 127.0.0.1 --port 8123
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import socket
import time
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, Response, StreamingResponse

SECRET = os.environ.get("SPIKE_SECRET", "").encode() or secrets.token_hex(32).encode()
TTL_SECONDS = 3600
ROOT = Path(__file__).resolve().parent
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
_URI_ATTR = re.compile(r"URI=([\"'])(.*?)\1")

app = FastAPI(title="online-watch-spike")


def _sign(data: str) -> str:
    return hmac.new(SECRET, data.encode(), hashlib.sha256).hexdigest()


def _encode(payload: dict) -> str:
    raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode(data: str) -> dict:
    raw = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))
    payload = json.loads(raw)
    if not isinstance(payload, dict):
        raise TypeError("payload")
    return payload


def make_token(url: str, referer: str = "") -> str:
    data = _encode({"u": url, "r": referer, "e": int(time.time()) + TTL_SECONDS})
    return data + "." + _sign(data)


def _public_url(url: str) -> str:
    """拒绝非 http(s)、非标准端口、私网/回环/保留地址，防 SSRF。"""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise HTTPException(status_code=403, detail="scheme")
    if not parts.hostname or parts.username or parts.password:
        raise HTTPException(status_code=403, detail="host")
    port = parts.port or (443 if parts.scheme == "https" else 80)
    if port not in (80, 443):
        raise HTTPException(status_code=403, detail="port")
    try:
        infos = socket.getaddrinfo(parts.hostname, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, OSError) as exc:
        raise HTTPException(status_code=403, detail="dns") from exc
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        if not ip.is_global:
            raise HTTPException(status_code=403, detail=f"non-public address: {ip}")
    return url


def read_token(token: str) -> dict:
    data, _, sig = token.partition(".")
    if not data or not sig or not hmac.compare_digest(sig, _sign(data)):
        raise HTTPException(status_code=403, detail="bad token")
    try:
        payload = _decode(data)
        if int(payload["e"]) < int(time.time()):
            raise HTTPException(status_code=410, detail="expired")
        _public_url(str(payload["u"]))
        return payload
    except HTTPException:
        raise
    except (ValueError, KeyError, TypeError) as exc:
        raise HTTPException(status_code=403, detail="bad payload") from exc


def _proxy_uri(uri: str, base: str) -> str:
    absolute = urljoin(base, uri)
    _public_url(absolute)
    return "/api/v1/spike/play/" + make_token(absolute)


def rewrite_playlist(text: str, base: str) -> str:
    """改写清单里所有 URI：子清单、分片、EXT-X-KEY、EXT-X-MAP、EXT-X-MEDIA。"""
    lines = []
    for line in text.splitlines():
        if line.startswith("#"):
            lines.append(_URI_ATTR.sub(lambda m: f'URI="{_proxy_uri(m.group(2), base)}"', line))
        elif line.strip():
            lines.append(_proxy_uri(line.strip(), base))
        else:
            lines.append(line)
    return "\n".join(lines) + "\n"


@app.get("/", response_class=HTMLResponse)
def index() -> HTMLResponse:
    return HTMLResponse((ROOT / "index.html").read_text(encoding="utf-8"))


@app.get("/hls.min.js")
def hls_js() -> FileResponse:
    return FileResponse(ROOT / "hls.min.js", media_type="text/javascript")


@app.get("/api/v1/spike/token")
def token(url: str, referer: str = "") -> dict:
    _public_url(url)
    return {"token": make_token(url, referer), "expires_in": TTL_SECONDS}


@app.api_route("/api/v1/spike/play/{token}", methods=["GET", "HEAD"])
async def play(token: str, request: Request):
    payload = read_token(token)
    url = str(payload["u"])
    method = "HEAD" if request.method == "HEAD" else "GET"
    headers = {
        "User-Agent": UA,
        "Accept": "*/*",
        "Accept-Encoding": "identity",
        "Referer": str(payload.get("r") or ""),
    }
    range_header = request.headers.get("range")
    if range_header:
        headers["Range"] = range_header

    client = httpx.AsyncClient(timeout=httpx.Timeout(20.0, connect=8.0), follow_redirects=False)
    try:
        upstream = await client.send(client.build_request(method, url, headers=headers), stream=True)
    except httpx.HTTPError as exc:
        await client.aclose()
        raise HTTPException(status_code=502, detail=f"upstream: {exc}") from exc

    out = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "Accept-Ranges": "bytes"}
    for key in ("content-type", "content-length", "content-range", "last-modified", "etag"):
        if key in upstream.headers:
            out[key] = upstream.headers[key]

    if upstream.status_code >= 400:
        status = upstream.status_code
        await upstream.aclose()
        await client.aclose()
        raise HTTPException(status_code=502, detail=f"upstream status {status}")

    if method == "HEAD":
        status = upstream.status_code
        await upstream.aclose()
        await client.aclose()
        return Response(status_code=status, headers=out)

    ctype = upstream.headers.get("content-type", "").lower()
    looks_hls = urlsplit(url).path.lower().endswith(".m3u8") or "mpegurl" in ctype
    if looks_hls and not range_header:
        try:
            body = await upstream.aread()
        finally:
            await upstream.aclose()
            await client.aclose()
        text = body.decode("utf-8", errors="replace")
        if not text.lstrip().startswith("#EXTM3U"):
            raise HTTPException(status_code=502, detail="not a playlist")
        return Response(
            rewrite_playlist(text, url),
            media_type="application/vnd.apple.mpegurl",
            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
        )

    async def stream():
        try:
            async for chunk in upstream.aiter_raw():
                yield chunk
        finally:
            await upstream.aclose()
            await client.aclose()

    return StreamingResponse(stream(), status_code=upstream.status_code, headers=out)
