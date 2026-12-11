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
from pathlib import Path, PurePosixPath

from app.core.config import BACKEND_DIR, settings

_BOX = struct.Struct(">I4s")
_WIDE_SIZE = struct.Struct(">Q")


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


def is_finalized(path: Path, info: os.stat_result) -> bool:
    """检查 MP4 顶层容器。跳过缺少索引或字节不完整的下载。"""
    if path.suffix.lower() != ".mp4":
        return False
    offset = 0
    boxes = set()
    try:
        with path.open("rb") as stream:
            while offset < info.st_size:
                stream.seek(offset)
                size, kind = _BOX.unpack(stream.read(_BOX.size))
                header = _BOX.size
                if size == 1:
                    size = _WIDE_SIZE.unpack(stream.read(_WIDE_SIZE.size))[0]
                    header += _WIDE_SIZE.size
                if size < header or offset + size > info.st_size:
                    return False
                if size > header:
                    boxes.add(kind)
                offset += size
            latest = os.fstat(stream.fileno())
        return {b"ftyp", b"moov", b"mdat"} <= boxes and (latest.st_size, latest.st_mtime_ns) == (
            info.st_size,
            info.st_mtime_ns,
        )
    except (OSError, struct.error):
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
