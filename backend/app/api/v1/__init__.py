"""v1 路由汇总。"""

from __future__ import annotations

from fastapi import APIRouter

from app.api.v1 import (
    ai,
    animes,
    auth,
    calendar,
    home,
    internal,
    me,
    media,
    notifications,
    online,
    system,
    tracks,
)

api_router = APIRouter()

# 顺序：固定路径在前，带路径参数的在后
api_router.include_router(auth.router, tags=["账号与会话"])
api_router.include_router(me.router, tags=["个人中心"])
api_router.include_router(animes.router, tags=["番剧库"])
api_router.include_router(tracks.router, tags=["追番管理"])
api_router.include_router(notifications.router, tags=["更新提醒"])
api_router.include_router(calendar.router, tags=["追番日历"])
api_router.include_router(home.router, tags=["首页与发现"])
api_router.include_router(ai.router, tags=["AI 能力"])
api_router.include_router(system.router, tags=["系统"])
api_router.include_router(internal.router, tags=["内部接口"])
api_router.include_router(media.router, tags=["项目内看番"])
api_router.include_router(online.router, tags=["在线看番"])

__all__ = ["api_router"]
