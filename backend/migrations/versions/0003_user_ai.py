"""用户自带的模型服务配置（每人一行，Key 存密文）。"""

from alembic import op

revision = "0003_user_ai"
down_revision = "0002_media"
branch_labels = None
depends_on = None

DDL = """CREATE TABLE user_ai_configs (
  user_id     INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
  provider    TEXT    NOT NULL DEFAULT 'deepseek',
  base_url    TEXT    NOT NULL,
  model       TEXT    NOT NULL,
  api_key_enc TEXT    NOT NULL DEFAULT '',
  created_at  TEXT    NOT NULL,
  updated_at  TEXT    NOT NULL
);"""


def upgrade() -> None:
    for statement in DDL.split(";"):
        if statement.strip():
            op.execute(statement.strip())


def downgrade() -> None:
    op.drop_table("user_ai_configs")