"""Alembic 命令行入口（绕开本机 Winsock 异常）。

本机 `import asyncio` 会抛 ``OSError [WinError 10038]``，而 alembic / sqlalchemy
在包初始化阶段就会 import asyncio。这里先注入 ``_overlapped`` 桩再调用 alembic，
用法与官方命令一致：

    python db/migrate.py upgrade head
    python db/migrate.py current
    python db/migrate.py revision --autogenerate -m "add xxx"

连接串来源优先级：环境变量 ``DB_PATH`` > ``app.core.config.settings.db_file``。
"""

from __future__ import annotations

import sys
import types
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]


def _install_overlapped_stub() -> None:
    if "_overlapped" in sys.modules:
        return
    stub = types.ModuleType("_overlapped")
    stub.__getattr__ = lambda name: type(name, (object,), {})  # noqa: ARG005
    sys.modules["_overlapped"] = stub


def main(argv: list[str] | None = None) -> int:
    _install_overlapped_stub()
    if str(BACKEND_DIR) not in sys.path:
        sys.path.insert(0, str(BACKEND_DIR))

    args = list(argv if argv is not None else sys.argv[1:])
    if "-c" not in args and "--config" not in args:
        # 固定 ini 位置，避免必须在 backend/ 下执行
        args = ["-c", str(BACKEND_DIR / "alembic.ini"), *args]

    from alembic.config import CommandLine

    CommandLine(prog="migrate").main(argv=args)
    return 0


if __name__ == "__main__":
    sys.exit(main())