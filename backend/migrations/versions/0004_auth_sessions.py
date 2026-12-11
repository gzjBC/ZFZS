"""会话表：refresh token 落库（只存 sha256），支持多设备与吊销。"""

from alembic import op

revision = "0004_auth_sessions"
down_revision = "0003_user_ai"
branch_labels = None
depends_on = None

DDL = """CREATE TABLE auth_sessions (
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
);
CREATE INDEX idx_auth_sessions_user ON auth_sessions(user_id, expires_at DESC);"""


def upgrade() -> None:
    for statement in DDL.split(";"):
        if statement.strip():
            op.execute(statement.strip())


def downgrade() -> None:
    op.drop_index("idx_auth_sessions_user", table_name="auth_sessions")
    op.drop_table("auth_sessions")