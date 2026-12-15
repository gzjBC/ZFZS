"""数据库连接：SQLAlchemy 2.0（同步）+ SQLite。

建连即套 PRAGMA：WAL / foreign_keys=ON / busy_timeout=5000（CLAUDE.md §6）。
库文件默认 ``backend/star_dream.db``，由 backend/db/init_db.py 按 schema.sql 建表。
"""

from __future__ import annotations

from collections.abc import Iterator

from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import settings
from app.core.title_search import title_matches

engine = create_engine(
    settings.database_url,
    echo=settings.sql_echo,
    future=True,
    connect_args={"check_same_thread": False, "timeout": 10},
)


@event.listens_for(engine, "connect")
def _set_sqlite_pragma(dbapi_connection, _connection_record) -> None:
    dbapi_connection.create_function("title_matches", 3, title_matches, deterministic=True)
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.execute("PRAGMA busy_timeout=5000")
    cursor.execute("PRAGMA synchronous=NORMAL")
    cursor.close()


SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, future=True)


def get_db() -> Iterator[Session]:
    """FastAPI 依赖：每次请求一个 Session。"""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def session_scope() -> Session:
    """脚本/测试用：调用方负责 close。"""
    return SessionLocal()
