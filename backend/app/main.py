"""FastAPI 应用装配。

- 统一响应 {code, message, data}
- 业务异常 → 对应 HTTP 状态（401/404/409/429/500），body 仍是统一结构
- CORS 仅放行开发期前端（8080）与 file:// 直开（Origin: null）
"""

from __future__ import annotations

import logging
from asyncio import Event, create_task
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.exc import OperationalError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.v1 import api_router
from app.core import errors
from app.core.config import BACKEND_DIR, settings
from app.core.errors import AppError
from app.core.logging import RequestContextMiddleware, setup_logging
from app.core.timeutil import now_iso
from app.services.maintenance import maintain_catalog
from app.services.pinyin_warmup import warm_in_background

logger = logging.getLogger("app.main")
FRONTEND_DIR = BACKEND_DIR.parent / "frontend"

# 静态资源缓存策略
# - 封面/素材：文件名即内容标识（<anime_id>.jpg），内容极少变，给 7 天强缓存，
#   浏览器再次打开页面时直接用本地副本，连 304 往返都省掉。
# - index.html：必须每次重验证（no-cache + ETag），否则改版后用户看不到新页面。
COVER_CACHE = "public, max-age=604800"
ASSET_CACHE = "public, max-age=2592000"
HTML_CACHE = "no-cache"


class CachedStaticFiles(StaticFiles):
    """在 StaticFiles 响应上补 Cache-Control，不改动其流式发送逻辑（无额外中间件开销）。"""

    def __init__(self, *args, cache_control: str = "", **kwargs):
        super().__init__(*args, **kwargs)
        self.cache_control = cache_control

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        if self.cache_control and response.status_code in (200, 304):
            response.headers["Cache-Control"] = self.cache_control
        return response


@asynccontextmanager
async def lifespan(_app: FastAPI):
    stop = Event()
    task = create_task(maintain_catalog(stop)) if settings.maintenance_enabled else None
    create_task(warm_in_background())
    try:
        yield
    finally:
        if task is not None:
            stop.set()
            await task


def create_app() -> FastAPI:
    setup_logging()
    app = FastAPI(
        title=f"{settings.app_name} API",
        version="1.1.0",
        docs_url="/docs" if settings.debug else None,
        redoc_url=None,
        openapi_url="/openapi.json" if settings.debug else None,
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["x-request-id"],
    )
    app.add_middleware(RequestContextMiddleware)

    app.include_router(api_router, prefix=settings.api_prefix)

    # 封面图本地缓存目录：Bangumi 的 lain.bgm.tv 在国内直连不可达，
    # 由 db/download_covers.py 预先下到 static/covers，前端按 /static/covers/*.jpg 引用。
    static_dir = BACKEND_DIR / "static"
    if static_dir.is_dir():
        app.mount(
            "/static",
            CachedStaticFiles(directory=static_dir, cache_control=COVER_CACHE),
            name="static",
        )

    if (FRONTEND_DIR / "index.html").is_file():
        app.mount(
            "/assets",
            CachedStaticFiles(directory=FRONTEND_DIR / "assets", cache_control=ASSET_CACHE),
            name="assets",
        )

        @app.get("/", include_in_schema=False)
        def frontend():
            return FileResponse(FRONTEND_DIR / "index.html", headers={"Cache-Control": HTML_CACHE})

    # 兼容前端/脚本直接探 /health
    @app.get("/health", include_in_schema=False)
    def root_health():
        return errors.ok({"status": "ok", "time": now_iso()})

    @app.exception_handler(AppError)
    async def handle_app_error(request: Request, exc: AppError) -> JSONResponse:
        return JSONResponse(status_code=exc.http_status, content=exc.payload())

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_exception(
        request: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        """路由级 404/405 也要走统一结构，否则前端拿不到 {code,message,data}。"""
        if exc.status_code == 404:
            code, message = errors.NOT_FOUND, "资源不存在"
        elif exc.status_code == 405:
            code, message = errors.INVALID_PARAM, "请求方法不支持"
        elif exc.status_code == 401:
            code, message = errors.UNAUTHORIZED, "请先登录"
        elif exc.status_code == 403:
            code, message = errors.NOT_FOUND, "资源不存在"
        else:
            code, message = errors.INVALID_PARAM, str(exc.detail or "请求不合法")
        return JSONResponse(
            status_code=exc.status_code,
            content={"code": code, "message": message, "data": None},
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        first = exc.errors()[0] if exc.errors() else {}
        field = ".".join(str(p) for p in first.get("loc", []) if p != "body")
        message = f"参数不合法：{field}" if field else "参数不合法"
        return JSONResponse(
            status_code=422,
            content={"code": errors.INVALID_PARAM, "message": message, "data": None},
        )

    @app.exception_handler(OperationalError)
    async def handle_db_error(request: Request, exc: OperationalError) -> JSONResponse:
        logger.exception("数据库操作失败")
        return JSONResponse(
            status_code=500,
            content={
                "code": errors.DB_BUSY,
                "message": errors.MESSAGES[errors.DB_BUSY],
                "data": None,
            },
        )

    @app.exception_handler(Exception)
    async def handle_unexpected(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("未处理的异常：%s %s", request.method, request.url.path)
        return JSONResponse(
            status_code=500,
            content={
                "code": errors.SERVER_ERROR,
                "message": errors.MESSAGES[errors.SERVER_ERROR],
                "data": None,
            },
        )

    return app


app = create_app()
