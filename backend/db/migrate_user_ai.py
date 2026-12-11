"""给已有 star_dream.db 补建 user_ai_configs 表（幂等）。

用法：
    $env:PYTHONPATH="F:\\science yjs\\work\\ZFJB\\backend"
    & "D:\\software\\anaconda3\\python.exe" backend/db/migrate_user_ai.py

背景：本项目没用 alembic 管真实库（schema.sql + init_db.py 建库），
新表要么重建库、要么跑这个脚本，二者 DDL 完全一致。
"""

from __future__ import annotations

import sys

from db.init_db import DB_FILE, connect, table_names

DDL = """CREATE TABLE IF NOT EXISTS user_ai_configs (
  user_id     INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
  provider    TEXT    NOT NULL DEFAULT 'deepseek',
  base_url    TEXT    NOT NULL,
  model       TEXT    NOT NULL,
  api_key_enc TEXT    NOT NULL DEFAULT '',
  created_at  TEXT    NOT NULL,
  updated_at  TEXT    NOT NULL
)"""


def main() -> int:
    if not DB_FILE.exists():
        print(f"[FAIL] 数据库不存在：{DB_FILE}")
        return 1
    conn = connect()
    try:
        before = "user_ai_configs" in table_names(conn)
        conn.execute(DDL)
        conn.commit()
        after = "user_ai_configs" in table_names(conn)
        print(f"[OK]   user_ai_configs {'已存在，跳过' if before else '已创建'}")
        print(f"       当前共 {len(table_names(conn))} 张表")
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())