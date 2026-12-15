"""在线看番（M7）：规则、绑定与续播。

三张表均为实例级规则 + 按用户隔离的绑定/进度。与 media_* 三表完全独立。
"""

from alembic import op

revision = "0006_online"
down_revision = "0005_broadcast_time"
branch_labels = None
depends_on = None

DDL = """CREATE TABLE online_rules (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  name TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 100),
  version TEXT NOT NULL CHECK (length(version) BETWEEN 1 AND 40),
  domain TEXT NOT NULL,
  config_json TEXT NOT NULL,
  enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
  last_test_ok INTEGER CHECK (last_test_ok IS NULL OR last_test_ok IN (0, 1)),
  last_test_at TEXT,
  last_test_message TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  UNIQUE (user_id, name)
);
CREATE INDEX idx_online_rules_user_created ON online_rules(user_id, created_at);

CREATE TABLE online_bindings (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  anime_id INTEGER NOT NULL REFERENCES animes(id) ON DELETE CASCADE,
  rule_id INTEGER NOT NULL REFERENCES online_rules(id) ON DELETE CASCADE,
  entry_url TEXT NOT NULL CHECK (length(entry_url) <= 2048),
  entry_title TEXT NOT NULL CHECK (length(entry_title) BETWEEN 1 AND 200),
  road_index INTEGER NOT NULL DEFAULT 0 CHECK (road_index >= 0),
  chapters_json TEXT,
  fetched_at TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  UNIQUE (user_id, anime_id)
);
CREATE INDEX idx_online_bindings_user_created ON online_bindings(user_id, created_at);
CREATE INDEX idx_online_bindings_user_rule ON online_bindings(user_id, rule_id);

CREATE TABLE online_progress (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  rule_id INTEGER NOT NULL REFERENCES online_rules(id) ON DELETE CASCADE,
  anime_id INTEGER NOT NULL REFERENCES animes(id) ON DELETE CASCADE,
  episode_key TEXT NOT NULL,
  episode_label TEXT NOT NULL,
  position_ms INTEGER NOT NULL DEFAULT 0 CHECK (position_ms BETWEEN 0 AND 31536000000),
  duration_ms INTEGER CHECK (duration_ms IS NULL OR duration_ms >= 0),
  revision INTEGER NOT NULL CHECK (revision > 0),
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  UNIQUE (user_id, rule_id, anime_id, episode_key)
);
CREATE INDEX idx_online_progress_user_created ON online_progress(user_id, created_at);
CREATE INDEX idx_online_progress_user_anime ON online_progress(user_id, anime_id);"""


def upgrade() -> None:
    for statement in DDL.split(";"):
        if statement.strip():
            op.execute(statement.strip())


def downgrade() -> None:
    for table in ("online_progress", "online_bindings", "online_rules"):
        op.drop_table(table)
