"""受限目录扫描与已完成视频的确认凭证。"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import os
import stat
import struct
from collections.abc import Iterator
from functools import lru_cache
from pathlib import Path, PurePosixPath
from typing import BinaryIO

import av

from app.core.config import BACKEND_DIR, settings

_BOX = struct.Struct(">I4s")
_WIDE_SIZE = struct.Struct(">Q")
_ZERO_RUN = bytes(32)


def library_root() -> Path | None:
    path = Path(settings.media_root)
    try:
        if not path.is_absolute() or not path.is_dir():
            return None
        root = path.resolve(strict=True)
        public_dirs = (BACKEND_DIR / "static", BACKEND_DIR.parent / "frontend" / "assets")
        for public in public_dirs:
            real = public.resolve()
            if root.is_relative_to(real) or real.is_relative_to(root):
                return None
        return root
    except (OSError, RuntimeError):
        return None


def _linked(path: Path) -> bool:
    info = path.lstat()
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def resolve_file(root: Path, key: str) -> tuple[Path, os.stat_result] | None:
    """只接受媒体根目录下的常规文件，跳过符号链接与 Windows 连接点。"""
    rel = PurePosixPath(key)
    if rel.is_absolute() or not rel.parts or ".." in rel.parts or "\\" in key or ":" in key:
        return None
    path = root
    try:
        for part in rel.parts:
            path = path / part
            if _linked(path):
                return None
        real = path.resolve(strict=True)
        info = real.stat()
        return (real, info) if real.is_relative_to(root) and stat.S_ISREG(info.st_mode) else None
    except (OSError, RuntimeError, ValueError):
        return None


def _complete_boxes(stream: BinaryIO, file_size: int) -> bool:
    offset = 0
    boxes = set()
    while offset < file_size:
        stream.seek(offset)
        size, kind = _BOX.unpack(stream.read(_BOX.size))
        header = _BOX.size
        if size == 1:
            size = _WIDE_SIZE.unpack(stream.read(_WIDE_SIZE.size))[0]
            header += _WIDE_SIZE.size
        elif size == 0:
            size = file_size - offset
        if size < header or offset + size > file_size:
            return False
        if size > header:
            boxes.add(kind)
        offset += size
    return {b"ftyp", b"moov", b"mdat"} <= boxes


def _complete_samples(stream: BinaryIO) -> bool:
    """按轨道索引读取音视频包，忽略容器内合法的对齐填充。"""
    stream.seek(0)
    has_video = False
    suspect_streams = set()
    with av.open(stream, format="mov") as container:
        tracks = (*container.streams.video, *container.streams.audio)
        if not container.streams.video:
            return False
        for packet in container.demux(*tracks):
            if not packet.size:
                continue
            if packet.is_corrupt:
                return False
            track = packet.stream
            has_video |= track.type == "video"
            if track.codec_context and track.codec_context.name in {"h264", "hevc", "aac"}:
                data = bytes(packet)
                contains_zero_run = _ZERO_RUN in data
                if contains_zero_run or len(data) < len(_ZERO_RUN):
                    if not data.strip(b"\x00"):
                        return False
                if contains_zero_run:
                    suspect_streams.add(track.index)
    if not has_video or not suspect_streams:
        return has_video

    # 压缩包里的长零段可能是未写入的分片，也可能是编码器填充。仅在此时解码核验。
    stream.seek(0)
    with av.open(stream, format="mov") as container:
        for index in suspect_streams:
            container.streams[index].codec_context.options = {"err_detect": "explode"}
        decoded = set()
        for packet in container.demux(*(container.streams[index] for index in suspect_streams)):
            for frame in packet.decode():
                if frame.is_corrupt:
                    return False
                decoded.add(packet.stream.index)
    return decoded == suspect_streams


def _identity(info: os.stat_result) -> tuple[int, ...]:
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


@lru_cache(maxsize=1024)
def _complete_video(path: Path, identity: tuple[int, ...]) -> bool:
    with path.open("rb") as stream:
        info = os.fstat(stream.fileno())
        return (
            _identity(info) == identity
            and _complete_boxes(stream, info.st_size)
            and _complete_samples(stream)
            and _identity(os.fstat(stream.fileno())) == identity
        )


def is_finalized(path: Path, info: os.stat_result) -> bool:
    """扫描和确认时均核对下载控制文件与视频状态，重用未变文件的内容检查。"""
    if path.suffix.lower() != ".mp4":
        return False
    marker = path.with_name(path.name + ".aria2")
    try:
        identity = _identity(info)
        return (
            not marker.exists()
            and _complete_video(path, identity)
            and _identity(path.stat()) == identity
            and not marker.exists()
        )
    except (OSError, av.FFmpegError, struct.error, ValueError):
        return False


def _real_directories(current: Path, names: list[str]) -> list[str]:
    result = []
    for name in sorted(names, key=str.casefold):
        try:
            if not name.startswith(".") and not _linked(current / name):
                result.append(name)
        except OSError:
            continue
    return result


def scan(root: Path) -> Iterator[tuple[str, os.stat_result]]:
    for directory, subdirs, files in os.walk(root, followlinks=False):
        current = Path(directory)
        subdirs[:] = _real_directories(current, subdirs)
        for name in sorted(files, key=str.casefold):
            if name.startswith(".") or not name.lower().endswith(".mp4"):
                continue
            if name.lower().endswith((".part.mp4", ".partial.mp4", ".tmp.mp4", ".incomplete.mp4")):
                continue
            key = (current / name).relative_to(root).as_posix()
            located = resolve_file(root, key)
            if located and is_finalized(*located):
                yield key, located[1]


def _signature(root: Path, data: str) -> str:
    message = f"media-candidate\n{root}\n{data}".encode()
    return hmac.new(settings.secret_key.encode(), message, hashlib.sha256).hexdigest()


def candidate_token(root: Path, user_id: int, anime_id: int, key: str, info: os.stat_result) -> str:
    payload = json.dumps([user_id, anime_id, key, info.st_size, info.st_mtime_ns]).encode()
    data = base64.urlsafe_b64encode(payload).decode()
    return f"{data}.{_signature(root, data)}"


def checked_candidate(
    root: Path, user_id: int, anime_id: int, token: str
) -> tuple[str, os.stat_result] | None:
    data, _, signature = token.partition(".")
    if not signature.isascii() or not hmac.compare_digest(signature, _signature(root, data)):
        return None
    try:
        owner, anime, key, size, mtime = json.loads(base64.urlsafe_b64decode(data))
    except (ValueError, TypeError, binascii.Error):
        return None
    if (owner, anime) != (user_id, anime_id):
        return None
    located = resolve_file(root, key)
    if located is None:
        return None
    info = located[1]
    if (info.st_size, info.st_mtime_ns) != (size, mtime) or not is_finalized(*located):
        return None
    return key, info


def subtitle_key(file_key: str) -> str:
    return str(PurePosixPath(file_key).with_suffix(".vtt"))
