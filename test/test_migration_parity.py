"""迁移基线一致性：Alembic 建出的库必须与 db/schema.sql 等价。

guard：以后谁改了 schema.sql 却忘了追加迁移，这条用例会立刻失败。
"""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1] / "backend"
SCHEMA = (BACKEND / "db" / "schema.sql").read_text(encoding="utf-8")


def _snapshot(db: Path):
    conn = sqlite3.connect(db)
    try:
        tables = [
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name NOT LIKE 'sqlite_%' AND name <> 'alembic_version' ORDER BY name"
            )
        ]
        indexes = [
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index' "
                "AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )
        ]
        fks = sorted(
            f"{t}:{row[3]}->{row[2]}:{row[6]}"
            for t in tables
            for row in conn.execute(f"PRAGMA foreign_key_list({t})")
        )
        ddl = [
            r[0]
            for r in conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' "
                "AND name NOT LIKE 'sqlite_%' AND name <> 'alembic_version' ORDER BY name"
            )
        ]
        return tables, indexes, fks, ddl
    finally:
        conn.close()


def test_migration_matches_schema_sql():
    tmp = Path(tempfile.mkdtemp(prefix="zf_mig_test_"))
    mig_db, ref_db = tmp / "mig.db", tmp / "ref.db"
    try:
        env = {
            **os.environ,
            "DB_PATH": str(mig_db),
            "PYTHONPATH": str(BACKEND),
            "PYTHONIOENCODING": "utf-8",
        }
        proc = subprocess.run(
            [sys.executable, str(BACKEND / "db" / "migrate.py"), "upgrade", "head"],
            cwd=str(BACKEND),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        assert proc.returncode == 0, f"upgrade 失败：\n{proc.stdout}\n{proc.stderr}"

        ref = sqlite3.connect(ref_db)
        ref.executescript(SCHEMA)
        ref.commit()
        ref.close()

        t1, i1, f1, d1 = _snapshot(mig_db)
        t2, i2, f2, d2 = _snapshot(ref_db)

        assert t1 == t2, f"表不一致 缺={set(t2) - set(t1)} 多={set(t1) - set(t2)}"
        assert i1 == i2, f"索引不一致 缺={set(i2) - set(i1)} 多={set(i1) - set(i2)}"
        assert f1 == f2, "外键不一致"
        assert d1 == d2, "建表语句不一致：schema.sql 改了但迁移没跟上"
        # 基线随 schema 演进更新：0002_media 加入 media_sources / media_episodes /
        # media_progress 三张表（12→15 表、20→23 索引）；0003_user_ai 加入
        # user_ai_configs（15→16 表，不带新索引）；0004_auth_sessions 加入
        # auth_sessions 与会话索引（16→17 表、23→24 索引）；0005 补
        # animes.broadcast_time（不加表/索引）；0006_online 加入
        # online_rules / online_bindings / online_progress（17→20 表、24→29 索引）。
        # 加表/加索引时这里要跟着改，否则说明 schema.sql 与迁移被别人单边改动了。
        assert len(t1) == 20 and len(i1) == 29, f"基线应为 20 表 / 29 索引，实际 {len(t1)} / {len(i1)}"
    finally:
        import shutil

        shutil.rmtree(tmp, ignore_errors=True)


def test_migration_downgrade_is_clean():
    """downgrade base 应能退回空库（SQLite 上验证 DROP 顺序正确）。"""
    tmp = Path(tempfile.mkdtemp(prefix="zf_mig_down_"))
    db = tmp / "down.db"
    try:
        env = {**os.environ, "DB_PATH": str(db), "PYTHONPATH": str(BACKEND),
               "PYTHONIOENCODING": "utf-8"}

        def run(*args: str) -> subprocess.CompletedProcess:
            return subprocess.run(
                [sys.executable, str(BACKEND / "db" / "migrate.py"), *args],
                cwd=str(BACKEND), env=env, capture_output=True, text=True, encoding="utf-8",
            )

        assert run("upgrade", "head").returncode == 0
        assert run("downgrade", "base").returncode == 0

        conn = sqlite3.connect(db)
        try:
            left = [
                r[0]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' "
                    "AND name NOT LIKE 'sqlite_%' AND name <> 'alembic_version'"
                )
            ]
        finally:
            conn.close()
        assert left == [], f"downgrade 后仍有表：{left}"
    finally:
        import shutil

        shutil.rmtree(tmp, ignore_errors=True)