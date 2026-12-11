"""初始化追番助手 SQLite 数据库。

用法（在项目根目录）：
    python backend/db/init_db.py            # 不存在则创建；已存在则跳过
    python backend/db/init_db.py --force    # 删除后重建（仅开发环境）

依据：开发文档/数据库设计.md v1.1 附录 A
输出：backend/star_dream.db（含 -wal / -shm）
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

DB_DIR = Path(__file__).resolve().parent
BACKEND_DIR = DB_DIR.parent
SCHEMA_FILE = DB_DIR / "schema.sql"
DB_FILE = BACKEND_DIR / "star_dream.db"

# 文档 §3.3：每次建连都要执行（journal_mode 是持久化设置，其余是连接级）
CONNECT_PRAGMAS = (
    "PRAGMA journal_mode = WAL;",
    "PRAGMA foreign_keys = ON;",
    "PRAGMA busy_timeout = 5000;",
    "PRAGMA synchronous = NORMAL;",
)


def connect(db_path: Path = DB_FILE) -> sqlite3.Connection:
    """建立连接并套用文档 §3.3 的连接初始化 PRAGMA。"""
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    for pragma in CONNECT_PRAGMAS:
        conn.execute(pragma)
    return conn


def table_names(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute(
        "SELECT name FROM sqlite_master "
        "WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
    ).fetchall()
    return [r["name"] for r in rows]


def index_names(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute(
        "SELECT name FROM sqlite_master "
        "WHERE type = 'index' AND name NOT LIKE 'sqlite_%' ORDER BY name"
    ).fetchall()
    return [r["name"] for r in rows]


def create_database(force: bool = False) -> int:
    if not SCHEMA_FILE.exists():
        print(f"[FAIL] 找不到建表脚本：{SCHEMA_FILE}")
        return 1

    if DB_FILE.exists():
        if not force:
            print(f"[SKIP] 数据库已存在：{DB_FILE}")
            with connect() as conn:
                print(f"       现有 {len(table_names(conn))} 张表 / {len(index_names(conn))} 个索引")
            print("       需要重建请加 --force")
            return 0
        for suffix in ("", "-wal", "-shm"):
            Path(str(DB_FILE) + suffix).unlink(missing_ok=True)
        print(f"[INFO] 已删除旧库：{DB_FILE.name}")

    sql = SCHEMA_FILE.read_text(encoding="utf-8")
    conn = connect()
    try:
        conn.executescript(sql)
        conn.commit()
        tables = table_names(conn)
        indexes = index_names(conn)
        print(f"[OK]   已创建 {DB_FILE}")
        print(f"       表 {len(tables)} 张：{', '.join(tables)}")
        print(f"       索引 {len(indexes)} 个")
        print(f"       外键约束 = {conn.execute('PRAGMA foreign_keys').fetchone()[0]}")
        print(f"       日志模式 = {conn.execute('PRAGMA journal_mode').fetchone()[0]}")
    finally:
        conn.close()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="初始化追番助手数据库")
    parser.add_argument("--force", action="store_true", help="删除已有库文件后重建（开发环境专用）")
    args = parser.parse_args()
    return create_database(force=args.force)


if __name__ == "__main__":
    sys.exit(main())