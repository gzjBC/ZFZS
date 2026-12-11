"""测试基座。

本机限制说明：当前执行环境的 Winsock 异常（WinError 10038）导致无法创建 socket，
因此不能启动 uvicorn 或使用 TestClient（它需要事件循环）。这里改为
**直接驱动 services / repositories 层**做业务规则测试；路由层由
``test_router_contract.py`` 通过导入 app 后检查路由表来保证 33 条接口齐全。
"""

from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import types
from pathlib import Path

# --- 让 asyncio / fastapi 能在本机被导入（不创建事件循环，只做静态校验用） ---
_stub = types.ModuleType("_overlapped")
_stub.__getattr__ = lambda name: type(name, (object,), {})
sys.modules.setdefault("_overlapped", _stub)

BACKEND_DIR = Path(__file__).resolve().parents[1]
TEST_DB = Path(tempfile.gettempdir()) / "zf_test_suite.db"

for suffix in ("", "-wal", "-shm"):
    candidate = Path(str(TEST_DB) + suffix)
    if candidate.exists():
        candidate.unlink()

os.environ["DB_PATH"] = str(TEST_DB)
os.environ.setdefault("SECRET_KEY", "test-secret-key")
os.environ.setdefault("AI_ENABLED", "false")
# 测试不得依赖本地 .env 的数据源开关：强制关掉，避免真去请求上游
os.environ["BANGUMI_ENABLED"] = "false"
os.environ["BANGUMI_TOKEN"] = ""
os.environ["BANGUMI_FULL_KEYWORDS"] = ""
os.environ.setdefault("LOG_LEVEL", "WARNING")

SCHEMA = (BACKEND_DIR / "db" / "schema.sql").read_text(encoding="utf-8")
_conn = sqlite3.connect(TEST_DB)
_conn.executescript(SCHEMA)
_conn.commit()
_conn.close()

import pytest  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app.core.db import SessionLocal  # noqa: E402
from app.models.entities import (  # noqa: E402
    AiGeneration,
    Anime,
    AnimeExternalId,
    AnimeTag,
    Notification,
    SyncJob,
    Tag,
    TrackLog,
    User,
    UserSetting,
    UserTrack,
    WeeklyHotSnapshot,
)

TABLES = [
    TrackLog,
    Notification,
    UserTrack,
    UserSetting,
    AnimeTag,
    AnimeExternalId,
    WeeklyHotSnapshot,
    SyncJob,
    AiGeneration,
    Tag,
    Anime,
    User,
]


@pytest.fixture()
def db():
    session = SessionLocal()
    try:
        yield session
    finally:
        session.rollback()
        session.close()


@pytest.fixture(autouse=True)
def _clean_db():
    session = SessionLocal()
    try:
        for model in TABLES:  # 已按外键依赖倒序，先子后父
            session.execute(text(f"DELETE FROM {model.__tablename__}"))
        session.commit()
    finally:
        session.close()
    yield


@pytest.fixture()
def user_a(db):
    from app.core.security import hash_password

    user = User(
        username="sakura",
        username_norm="sakura",
        email="sakura@example.com",
        email_norm="sakura@example.com",
        password_hash=hash_password("123456"),
        credential_version=0,
        created_at="2026-12-01T00:00:00Z",
        updated_at="2026-12-01T00:00:00Z",
    )
    db.add(user)
    db.commit()
    return user


@pytest.fixture()
def user_b(db):
    from app.core.security import hash_password

    user = User(
        username="kagura",
        username_norm="kagura",
        email="kagura@example.com",
        email_norm="kagura@example.com",
        password_hash=hash_password("123456"),
        credential_version=0,
        created_at="2026-12-01T00:00:00Z",
        updated_at="2026-12-01T00:00:00Z",
    )
    db.add(user)
    db.commit()
    return user


def make_anime(db, **overrides) -> Anime:
    data = {
        "title": "钢铁纪元",
        "title_orig": "Steel Era",
        "title_norm": "钢铁纪元 steel era",
        "cover_url": "https://example.com/c.jpg",
        "synopsis": "少年驾驶机甲守护城市。",
        "score": 8.6,
        "type": "tv",
        "broadcast_year": 2026,
        "status": "airing",
        "broadcast_start_date": "2026-10-05",
        "season": "2026Q4",
        "broadcast_weekday": 1,
        "total_episodes": 12,
        "current_episodes": 3,
        "source": "manual",
        "is_available": 1,
        "created_at": "2026-10-01T00:00:00Z",
        "updated_at": "2026-10-01T00:00:00Z",
    }
    data.update(overrides)
    anime = Anime(**data)
    db.add(anime)
    db.commit()
    return anime


@pytest.fixture()
def anime(db):
    return make_anime(db)


def pytest_sessionfinish(session, exitstatus):  # noqa: ARG001
    """跑完删掉临时库，保证不留测试数据。"""
    try:  # 先释放连接池，否则 Windows 上文件仍被占用删不掉
        from app.core.db import engine

        engine.dispose()
    except Exception:  # noqa: BLE001 - 清理阶段不因引擎状态失败
        pass
    for suffix in ("", "-wal", "-shm"):
        candidate = Path(str(TEST_DB) + suffix)
        if candidate.exists():
            try:
                candidate.unlink()
            except OSError:  # 文件仍被占用时留给下次启动前的清理
                pass