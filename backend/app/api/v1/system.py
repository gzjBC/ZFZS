"""系统接口：API-31 健康检查（前端 boot() 用它探测后端是否就绪，必须快速返回）。"""

from __future__ import annotations

from fastapi import APIRouter
from sqlalchemy import text

from app.core.db import SessionLocal
from app.core.errors import ok
from app.core.timeutil import now_iso

router = APIRouter()


@router.get("/health")
def health():
    db_status = "ok"
    session = SessionLocal()
    try:
        session.execute(text("SELECT 1"))
    except Exception:  # noqa: BLE001 - 健康检查只报告状态
        db_status = "error"
    finally:
        session.close()
    return ok({"status": "ok", "db": db_status, "time": now_iso()})