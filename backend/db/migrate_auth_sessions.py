"""给已有 star_dream.db 补建 auth_sessions 表（幂等）。

用法：
    $env:PYTHONPATH="F:\\science yjs\\work\\ZFJB\\backend"
    & "D:\\software\\anaconda3\\python.exe" backend/db/migrate_auth_sessions.py
"""

from __future__ import annotations

import sys

from db.init_db import DB_FILE, connect, table_names

DDL = [
    """CREATE TABLE IF NOT EXISTS auth_sessions (
  id INTEGER PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  token_hash TEXT NOT NULL UNIQUE,
  credential_version INTEGER NOT NULL DEFAULT 0,
  user_agent TEXT,
  client_ip TEXT,
  issued_at TEXT NOT NULL,
  expires_at TEXT NOT NULL,
  last_used_at TEXT,
  revoked_at TEXT
)""",
    "CREATE INDEX IF NOT EXISTS idx_auth_sessions_user ON auth_sessions(user_id, expires_at DESC)",
]


def main() -> int:
    if not DB_FILE.exists():
        print(f"[FAIL] 数据库不存在：{DB_FILE}")
        return 1
    conn = connect()
    try:
        before = "auth_sessions" in table_names(conn)
        for statement in DDL:
            conn.execute(statement)
        conn.commit()
        print(f"[OK]   auth_sessions {'已存在，跳过' if before else '已创建'}")
        print(f"       当前共 {len(table_names(conn))} 张表")
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())