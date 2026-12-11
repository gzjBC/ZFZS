"""给已有 star_dream.db 补 animes.broadcast_time 列（幂等）。

用法：
    $env:PYTHONPATH="F:\\science yjs\\work\\ZFJB\\backend"
    & "D:\\software\\anaconda3\\python.exe" backend/db/migrate_broadcast_time.py
"""

from __future__ import annotations

import sys

from db.init_db import DB_FILE, connect

DDL = (
    "ALTER TABLE animes ADD COLUMN broadcast_time TEXT "
    "CHECK (broadcast_time IS NULL OR broadcast_time GLOB '[0-2][0-9]:[0-5][0-9]')"
)


def has_column(conn, table: str, column: str) -> bool:
    return any(row[1] == column for row in conn.execute(f"PRAGMA table_info({table})"))


def main() -> int:
    if not DB_FILE.exists():
        print(f"[FAIL] 数据库不存在：{DB_FILE}")
        return 1
    conn = connect()
    try:
        if has_column(conn, "animes", "broadcast_time"):
            print("[OK]   animes.broadcast_time 已存在，跳过")
        else:
            conn.execute(DDL)
            conn.commit()
            print("[OK]   animes.broadcast_time 已添加")
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())