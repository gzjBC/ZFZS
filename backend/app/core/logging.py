"""日志：每请求记录 request_id、用户、路径、耗时、状态码（CLAUDE.md §7）。

不记录密码、Cookie、token 等敏感信息。
"""

from __future__ import annotations

import logging
import time
import uuid

from app.core.config import settings


def setup_logging() -> None:
    level = getattr(logging, settings.log_level.upper(), logging.INFO)
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)


logger = logging.getLogger("app")


class RequestContextMiddleware:
    """纯 ASGI 中间件：注入 request_id 并输出访问日志。"""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        request_id = uuid.uuid4().hex[:12]
        state = scope.setdefault("state", {})
        state["request_id"] = request_id
        started = time.perf_counter()
        info = {"status": 500}

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                info["status"] = message["status"]
                headers = message.setdefault("headers", [])
                headers.append((b"x-request-id", request_id.encode("ascii")))
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            elapsed_ms = (time.perf_counter() - started) * 1000
            logger.info(
                "rid=%s %s %s -> %s user=%s %.1fms",
                request_id,
                scope.get("method", "-"),
                scope.get("path", "-"),
                info["status"],
                state.get("user_id") or "-",
                elapsed_ms,
            )