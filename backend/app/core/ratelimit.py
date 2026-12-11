"""进程内滑动窗口限流（注册/登录 10 次/分钟/IP、AI 20 次/分钟/用户）。

单进程足够（本期 uvicorn 单 worker）；多 worker 部署时替换为 Redis 实现即可，
调用方无需改动（保持 check() 契约）。
"""

from __future__ import annotations

import threading
import time
from collections import defaultdict, deque

from app.core.errors import RATE_LIMITED, AppError


class SlidingWindowLimiter:
    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def hit(self, key: str, limit: int, window_seconds: int = 60) -> bool:
        """记录一次，返回是否放行。"""
        now = time.monotonic()
        with self._lock:
            bucket = self._hits[key]
            while bucket and now - bucket[0] > window_seconds:
                bucket.popleft()
            if len(bucket) >= limit:
                return False
            bucket.append(now)
            return True

    def reset(self, key: str | None = None) -> None:
        with self._lock:
            if key is None:
                self._hits.clear()
            else:
                self._hits.pop(key, None)


limiter = SlidingWindowLimiter()


def enforce(key: str, limit: int, window_seconds: int = 60) -> None:
    if limit <= 0:
        return
    if not limiter.hit(key, limit, window_seconds):
        raise AppError(RATE_LIMITED, "操作过于频繁，请稍后再试")