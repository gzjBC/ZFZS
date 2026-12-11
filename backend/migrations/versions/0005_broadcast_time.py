"""animes.broadcast_time：每周几点更新（北京时间 HH:MM）。

Bangumi 只给「放送星期」，没有小时；时间来自 yuc.wiki 番表（见 db/sync_airtimes.py）。
基线 0001 已包含该列（parity 测试要求空库迁移结果与 schema.sql 逐字一致），
本迁移只给升级前就存在的库补列，列已存在时直接跳过。
"""

from alembic import op

revision = "0005_broadcast_time"
down_revision = "0004_auth_sessions"
branch_labels = None
depends_on = None

DDL = (
    "ALTER TABLE animes ADD COLUMN broadcast_time TEXT "
    "CHECK (broadcast_time IS NULL OR broadcast_time GLOB '[0-2][0-9]:[0-5][0-9]')"
)


def _has_column() -> bool:
    rows = op.get_bind().exec_driver_sql("PRAGMA table_info(animes)").fetchall()
    return any(row[1] == "broadcast_time" for row in rows)


def upgrade() -> None:
    if not _has_column():
        op.execute(DDL)


def downgrade() -> None:
    if _has_column():
        with op.batch_alter_table("animes") as batch:
            batch.drop_column("broadcast_time")