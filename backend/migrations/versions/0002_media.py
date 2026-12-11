"""个人媒体库、剧集和续播记录。"""

from alembic import op

revision = "0002_media"
down_revision = "0001_initial"
branch_labels = None
depends_on = None

DDL = """CREATE TABLE media_sources (
  id INTEGER PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  anime_id INTEGER NOT NULL REFERENCES animes(id) ON DELETE CASCADE,
  mikan_id INTEGER NOT NULL CHECK (mikan_id > 0),
  releases_json TEXT,
  fetched_at TEXT,
  attempted_at TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  UNIQUE (user_id, anime_id)
);
CREATE INDEX idx_media_sources_user_created ON media_sources(user_id, created_at);

CREATE TABLE media_episodes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  anime_id INTEGER NOT NULL REFERENCES animes(id) ON DELETE CASCADE,
  episode_no INTEGER NOT NULL CHECK (episode_no > 0),
  file_key TEXT NOT NULL,
  file_size INTEGER NOT NULL CHECK (file_size > 0),
  mtime_ns INTEGER NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  UNIQUE (user_id, anime_id, episode_no),
  UNIQUE (user_id, file_key)
);
CREATE INDEX idx_media_episodes_user_created ON media_episodes(user_id, created_at);

CREATE TABLE media_progress (
  id INTEGER PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  episode_id INTEGER NOT NULL REFERENCES media_episodes(id) ON DELETE CASCADE,
  position_ms INTEGER NOT NULL CHECK (position_ms >= 0),
  revision INTEGER NOT NULL CHECK (revision > 0),
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  UNIQUE (user_id, episode_id)
);
CREATE INDEX idx_media_progress_user_created ON media_progress(user_id, created_at);"""


def upgrade() -> None:
    for statement in DDL.split(";"):
        if statement.strip():
            op.execute(statement.strip())


def downgrade() -> None:
    for table in ("media_progress", "media_episodes", "media_sources"):
        op.drop_table(table)
