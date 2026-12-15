"""分片编解码：从「图片掩码流」里切出 MPEG-TS。

部分站点（DM84 线路用到的 hhplayer 上游）把 TS 数据整段塞进一个合法的
PNG/JPEG 文件里当分片，扩展名和 `Content-Type` 都是图片，浏览器放不出来。
播放器自己是在前端做的同一件事：在字节流里按 188 字节包长找三连同步字节，
从第一个命中的位置整体切走（对应其 `pe()`）。

本模块只做这一件确定性的事，不做解密、不解码图片。
"""

from __future__ import annotations

_TS = 188
# PNG / JPEG / GIF / WebP 文件头
_IMAGE_MAGIC = (b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF87a", b"GIF89a", b"RIFF")
_SCAN_BYTES = 4_000_000
_MIN_PACKETS = 32


def looks_masked_image(data: bytes) -> bool:
    return any(data.startswith(magic) for magic in _IMAGE_MAGIC)


def _ts_body(data: bytes, offset: int) -> bytes | None:
    """从 offset 起连续 _TS 对齐的包，返回切片或 None。"""
    body = data[offset:]
    packets = len(body) // _TS
    if packets < _MIN_PACKETS:
        return None
    # 连续 32 包同步字节必须对齐，避免把图片里碰巧出现的 0x47 当成分片起点。
    for index in range(min(packets, _MIN_PACKETS)):
        if body[index * _TS] != 0x47:
            return None
    return body[: packets * _TS]


def carve_ts(data: bytes) -> bytes | None:
    """返回切出的 TS 字节；不像 TS 就返回 None。

    已经是裸 TS（首字节即同步字节）时原样返回，便于调用方统一处理。
    """
    if not data:
        return None
    if data[:1] == b"\x47" and _ts_body(data, 0):
        return _ts_body(data, 0)
    limit = min(len(data), _SCAN_BYTES) - _TS * 3
    if limit <= 1:
        return None
    position = data.find(b"\x47", 1, limit)
    while position != -1:
        if data[position + _TS] == 0x47 and data[position + _TS * 2] == 0x47:
            body = _ts_body(data, position)
            if body:
                return body
        position = data.find(b"\x47", position + 1, limit)
    return None


def needs_carve(content_type: str, head: bytes) -> bool:
    """是否值得尝试切流：图片类型，或内容头是图片魔数。"""
    lowered = (content_type or "").lower()
    return lowered.startswith("image/") or looks_masked_image(head)
