"""一次性校验：Alembic 基线迁移建出的库应与 db/schema.sql 完全等价（跑完即删）。"""

from __future__ import annotations

import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
SCHEMA = (BACKEND / "db" / "schema.sql").read_text(encoding="utf-8")
tmp = Path(tempfile.mkdtemp(prefix="zf_mig_"))
mig_db, ref_db = tmp / "mig.db", tmp / "ref.db"

try:
    env = {**os.environ, "DB_PATH": str(mig_db), "PYTHONPATH": str(BACKEND),
           "PYTHONIOENCODING": "utf-8"}
    proc = subprocess.run(
        [sys.executable, str(BACKEND / "db" / "migrate.py"), "upgrade", "head"],
        cwd=str(BACKEND), env=env, capture_output=True, text=True, encoding="utf-8",
    )
    print("--- migrate upgrade head ---")
    print((proc.stdout or "").strip())
    print((proc.stderr or "").strip())
    print("exit:", proc.returncode)
    if proc.returncode != 0:
        raise SystemExit(1)

    ref = sqlite3.connect(ref_db)
    ref.executescript(SCHEMA)
    ref.commit()
    ref.close()

    def snapshot(db: Path) -> tuple[list[str], list[str], list[str], list[list]]:
        conn = sqlite3.connect(db)
        try:
            tables = [r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name NOT LIKE 'sqlite_%' AND name <> 'alembic_version' ORDER BY name")]
            indexes = [r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index' "
                "AND name NOT LIKE 'sqlite_%' ORDER BY name")]
            fks = sorted(
                f"{t}:{row[3]}->{row[2]}:{row[6]}"
                for t in tables
                for row in conn.execute(f"PRAGMA foreign_key_list({t})")
            )
            ddl = [r[0] for r in conn.execute(
                "SELECT sql FROM sqlite_master WHERE sql IS NOT NULL "
                "AND name NOT LIKE 'sqlite_%' AND name <> 'alembic_version' "
                "AND name NOT IN (SELECT name FROM sqlite_master WHERE type='index' "
                "AND sql LIKE 'CREATE INDEX%') ORDER BY name")]
            return tables, indexes, fks, ddl
        finally:
            conn.close()

    t1, i1, f1, d1 = snapshot(mig_db)
    t2, i2, f2, d2 = snapshot(ref_db)

    print(f"\n迁移库   ：{len(t1)} 表 / {len(i1)} 索引 / {len(f1)} 外键")
    print(f"schema.sql：{len(t2)} 表 / {len(i2)} 索引 / {len(f2)} 外键")
    print("表一致   ：", t1 == t2, "缺:", set(t2) - set(t1), "多:", set(t1) - set(t2))
    print("索引一致 ：", i1 == i2, "缺:", set(i2) - set(i1), "多:", set(i1) - set(i2))
    print("外键一致 ：", f1 == f2)
    print("建表语句一致：", d1 == d2)
    if d1 != d2:
        for a, b in zip(d1, d2):
            if a != b:
                print("差异片段:\n  迁移:", a[:200], "\n  参考:", b[:200])
                break
finally:
    shutil.rmtree(tmp, ignore_errors=True)
    print("\n临时库已删除：", not tmp.exists())