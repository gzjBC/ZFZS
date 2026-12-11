"""Alembic 环境：连接串从项目配置解析，不写死在 ini 里。

本机限制：任何 import sqlalchemy 都会触发 asyncio → WinError 10038，
所以这里也装一次 ``_overlapped`` 桩（幂等，正常机器上是空操作）。
"""

from __future__ import annotations

import os
import sys
import types
from logging.config import fileConfig
from pathlib import Path

from alembic import context

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

if "_overlapped" not in sys.modules:  # 兜底：直接跑 `alembic` 时也能起来
    _stub = types.ModuleType("_overlapped")
    _stub.__getattr__ = lambda name: type(name, (object,), {})  # noqa: ARG005
    sys.modules["_overlapped"] = _stub

from app.core.config import settings  # noqa: E402

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)


def _database_url() -> str:
    override = os.environ.get("DB_PATH", "").strip()
    if override:
        return f"sqlite:///{Path(override).as_posix()}"
    return settings.database_url


def run_migrations_offline() -> None:
    """生成 SQL 而不连库：python db/migrate.py upgrade head --sql"""
    context.configure(
        url=_database_url(),
        target_metadata=None,  # 迁移全部手写，不依赖模型自动比对
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        render_as_batch=True,  # SQLite 改表需要批处理模式
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    from sqlalchemy import create_engine

    engine = create_engine(_database_url(), future=True)
    with engine.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=None,
            render_as_batch=True,
            compare_type=True,
        )
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()