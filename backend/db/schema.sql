-- =============================================================
-- 追番助手 · SQLite 建表脚本
-- 依据：开发文档/数据库设计.md v1.1 附录 A（12 表 / 20 索引）
-- 执行：backend/db/init_db.py 会按本文件顺序执行
-- 约定：时间一律 ISO 8601 UTC（YYYY-MM-DDTHH:MM:SSZ），日期 YYYY-MM-DD
-- =============================================================

PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

-- -------------------------------------------------------------
-- 5.1 users 用户表
-- -------------------------------------------------------------
CREATE TABLE users (
  id                 INTEGER PRIMARY KEY,
  username           TEXT    NOT NULL CHECK (length(username) BETWEEN 3 AND 20),
  username_norm      TEXT    NOT NULL,
  email              TEXT    NOT NULL CHECK (length(email) BETWEEN 6 AND 120),
  email_norm         TEXT    NOT NULL,
  password_hash      TEXT    NOT NULL,
  credential_version INTEGER NOT NULL DEFAULT 0,
  last_login_at      TEXT,
  created_at         TEXT    NOT NULL,
  updated_at         TEXT    NOT NULL,
  UNIQUE (username_norm),
  UNIQUE (email_norm)
);

-- -------------------------------------------------------------
-- 5.2 animes 番剧表
-- -------------------------------------------------------------
CREATE TABLE animes (
  id                      INTEGER PRIMARY KEY,
  title                   TEXT    NOT NULL,
  title_orig              TEXT,
  title_norm              TEXT    NOT NULL,
  cover_url               TEXT,
  synopsis                TEXT,
  score                   REAL    CHECK (score IS NULL OR (score >= 0 AND score <= 10)),
  type                    TEXT    NOT NULL DEFAULT 'tv' CHECK (type IN ('tv','movie','ova')),
  broadcast_year          INTEGER CHECK (broadcast_year IS NULL OR (broadcast_year >= 1900 AND broadcast_year <= 2100)),
  status                  TEXT    NOT NULL CHECK (status IN ('upcoming','airing','completed','stalled')),
  broadcast_start_date    TEXT,
  season                  TEXT    CHECK (season IS NULL OR season GLOB '[0-9][0-9][0-9][0-9]Q[1-4]'),
  broadcast_weekday       INTEGER CHECK (broadcast_weekday IS NULL OR broadcast_weekday BETWEEN 1 AND 7),
  broadcast_time          TEXT    CHECK (broadcast_time IS NULL OR broadcast_time GLOB '[0-2][0-9]:[0-5][0-9]'),
  total_episodes          INTEGER CHECK (total_episodes IS NULL OR total_episodes > 0),
  current_episodes        INTEGER NOT NULL DEFAULT 0 CHECK (current_episodes >= 0),
  last_episode_change_at  TEXT,
  source                  TEXT    NOT NULL DEFAULT 'third_party' CHECK (source IN ('third_party','manual')),
  last_synced_at          TEXT,
  is_available            INTEGER NOT NULL DEFAULT 1 CHECK (is_available IN (0,1)),
  created_at              TEXT    NOT NULL,
  updated_at              TEXT    NOT NULL
);
CREATE INDEX idx_animes_season       ON animes(season, status);
CREATE INDEX idx_animes_status_bdate ON animes(status, broadcast_start_date);
CREATE INDEX idx_animes_bdate        ON animes(broadcast_start_date DESC);
CREATE INDEX idx_animes_score        ON animes(score DESC);
CREATE INDEX idx_animes_type         ON animes(type, status);
CREATE INDEX idx_animes_year         ON animes(broadcast_year, status);
CREATE INDEX idx_animes_title_norm   ON animes(title_norm);

-- -------------------------------------------------------------
-- 5.3 user_tracks 追番记录表
-- -------------------------------------------------------------
CREATE TABLE user_tracks (
  id               INTEGER PRIMARY KEY,
  user_id          INTEGER NOT NULL REFERENCES users(id)  ON DELETE CASCADE,
  anime_id         INTEGER NOT NULL REFERENCES animes(id) ON DELETE RESTRICT,
  status           TEXT    NOT NULL CHECK (status IN ('wanted','watching','completed','dropped')),
  watched_episodes INTEGER NOT NULL DEFAULT 0 CHECK (watched_episodes >= 0),
  added_at         TEXT    NOT NULL,
  started_at       TEXT,
  finished_at      TEXT,
  finished_quarter TEXT    CHECK (finished_quarter IS NULL OR finished_quarter GLOB '[0-9][0-9][0-9][0-9]Q[1-4]'),
  dropped_at       TEXT,
  version          INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
  created_at       TEXT    NOT NULL,
  updated_at       TEXT    NOT NULL,
  UNIQUE (user_id, anime_id),
  CHECK (status <> 'completed' OR (finished_at IS NOT NULL AND finished_quarter IS NOT NULL)),
  CHECK (status  = 'completed' OR (finished_at IS NULL     AND finished_quarter IS NULL)),
  CHECK (status <> 'dropped'   OR dropped_at IS NOT NULL),
  CHECK (status  = 'dropped'   OR dropped_at IS NULL),
  CHECK (status <> 'wanted'    OR watched_episodes = 0),
  CHECK (status <> 'watching'  OR watched_episodes >= 1)
);
CREATE INDEX idx_tracks_user_status_updated ON user_tracks(user_id, status, updated_at DESC);
CREATE INDEX idx_tracks_user_finished       ON user_tracks(user_id, finished_quarter, finished_at DESC);
CREATE INDEX idx_tracks_user_added          ON user_tracks(user_id, added_at DESC);
CREATE INDEX idx_tracks_anime_status        ON user_tracks(anime_id, status);
CREATE INDEX idx_tracks_added_at            ON user_tracks(added_at);

-- -------------------------------------------------------------
-- 5.4 notifications 提醒表
-- -------------------------------------------------------------
CREATE TABLE notifications (
  id         INTEGER PRIMARY KEY,
  user_id    INTEGER NOT NULL REFERENCES users(id)  ON DELETE CASCADE,
  anime_id   INTEGER NOT NULL REFERENCES animes(id) ON DELETE CASCADE,
  episode_no INTEGER NOT NULL CHECK (episode_no > 0),
  is_read    INTEGER NOT NULL DEFAULT 0 CHECK (is_read IN (0,1)),
  read_at    TEXT,
  created_at TEXT    NOT NULL,
  updated_at TEXT    NOT NULL,
  UNIQUE (user_id, anime_id, episode_no),
  CHECK (is_read = 0 OR read_at IS NOT NULL)
);
CREATE INDEX idx_notif_unread ON notifications(user_id, is_read, created_at DESC);
CREATE INDEX idx_notif_list   ON notifications(user_id, created_at DESC);

-- -------------------------------------------------------------
-- 5.5 user_settings 用户设置表
-- -------------------------------------------------------------
CREATE TABLE user_settings (
  user_id        INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
  notify_enabled INTEGER NOT NULL DEFAULT 1 CHECK (notify_enabled IN (0,1)),
  created_at     TEXT    NOT NULL,
  updated_at     TEXT    NOT NULL
);

-- -------------------------------------------------------------
-- 5.5b user_ai_configs 用户自带的模型服务配置（每人一行）
-- api_key_enc 存 Fernet 密文，永不回传明文；provider 只表示预设来源，
-- 实际调用走 OpenAI 兼容 /chat/completions，故 base_url / model 为准。
-- -------------------------------------------------------------
CREATE TABLE user_ai_configs (
  user_id     INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
  provider    TEXT    NOT NULL DEFAULT 'deepseek',
  base_url    TEXT    NOT NULL,
  model       TEXT    NOT NULL,
  api_key_enc TEXT    NOT NULL DEFAULT '',
  created_at  TEXT    NOT NULL,
  updated_at  TEXT    NOT NULL
);

-- -------------------------------------------------------------
-- 5.6 tags / anime_tags 标签与关联
-- -------------------------------------------------------------
CREATE TABLE tags (
  id         INTEGER PRIMARY KEY,
  name       TEXT NOT NULL UNIQUE,
  created_at TEXT NOT NULL
);

CREATE TABLE anime_tags (
  anime_id   INTEGER NOT NULL REFERENCES animes(id) ON DELETE CASCADE,
  tag_id     INTEGER NOT NULL REFERENCES tags(id)   ON DELETE CASCADE,
  created_at TEXT    NOT NULL,
  PRIMARY KEY (anime_id, tag_id)
);
CREATE INDEX idx_anime_tags_tag ON anime_tags(tag_id, anime_id);

-- -------------------------------------------------------------
-- 5.7 anime_external_ids 外部 ID 映射
-- -------------------------------------------------------------
CREATE TABLE anime_external_ids (
  id          INTEGER PRIMARY KEY,
  anime_id    INTEGER NOT NULL REFERENCES animes(id) ON DELETE CASCADE,
  provider    TEXT    NOT NULL CHECK (provider IN ('bangumi')),
  external_id TEXT    NOT NULL,
  created_at  TEXT    NOT NULL,
  UNIQUE (provider, external_id)
);
CREATE INDEX idx_ext_anime ON anime_external_ids(anime_id);

-- -------------------------------------------------------------
-- 5.8 sync_jobs 同步任务记录
-- -------------------------------------------------------------
CREATE TABLE sync_jobs (
  id            INTEGER PRIMARY KEY,
  provider      TEXT    NOT NULL,
  job_type      TEXT    NOT NULL CHECK (job_type IN ('full','incremental','manual')),
  status        TEXT    NOT NULL CHECK (status IN ('running','success','partial','failed')),
  fetched_count INTEGER NOT NULL DEFAULT 0,
  updated_count INTEGER NOT NULL DEFAULT 0,
  started_at    TEXT    NOT NULL,
  finished_at   TEXT,
  error_message TEXT,
  created_at    TEXT    NOT NULL
);
CREATE INDEX idx_sync_started ON sync_jobs(started_at DESC);

-- -------------------------------------------------------------
-- 5.9 ai_generations AI 调用与结果缓存
-- -------------------------------------------------------------
CREATE TABLE ai_generations (
  id              INTEGER PRIMARY KEY,
  user_id         INTEGER REFERENCES users(id) ON DELETE SET NULL,
  scene           TEXT    NOT NULL CHECK (scene IN ('synopsis_summary','recommend_reason','chat_search')),
  input_hash      TEXT    NOT NULL,
  prompt_version  TEXT    NOT NULL,
  model           TEXT    NOT NULL,
  request_tokens  INTEGER,
  response_tokens INTEGER,
  latency_ms      INTEGER,
  status          TEXT    NOT NULL CHECK (status IN ('success','failed','timeout')),
  result_text     TEXT,
  error_code      TEXT,
  created_at      TEXT    NOT NULL,
  UNIQUE (scene, prompt_version, input_hash)
);
CREATE INDEX idx_ai_user_time ON ai_generations(user_id, created_at DESC);

-- -------------------------------------------------------------
-- 5.10 weekly_hot_snapshots 热门榜快照
-- -------------------------------------------------------------
CREATE TABLE weekly_hot_snapshots (
  id             INTEGER PRIMARY KEY,
  snapshot_date  TEXT    NOT NULL,
  anime_id       INTEGER NOT NULL REFERENCES animes(id) ON DELETE CASCADE,
  rank_no        INTEGER NOT NULL CHECK (rank_no >= 1),
  track_count_7d INTEGER NOT NULL DEFAULT 0,
  created_at     TEXT    NOT NULL,
  UNIQUE (snapshot_date, anime_id)
);
CREATE INDEX idx_hot_date_rank ON weekly_hot_snapshots(snapshot_date DESC, rank_no);

-- -------------------------------------------------------------
-- 5.11 track_logs 操作留痕
-- -------------------------------------------------------------
CREATE TABLE track_logs (
  id            INTEGER PRIMARY KEY,
  user_id       INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  track_id      INTEGER NOT NULL,
  anime_id      INTEGER NOT NULL,
  action        TEXT    NOT NULL CHECK (action IN ('create','status_change','progress_change','delete')),
  from_status   TEXT,
  to_status     TEXT,
  from_episodes INTEGER,
  to_episodes   INTEGER,
  created_at    TEXT    NOT NULL
);
CREATE INDEX idx_track_logs_user_time ON track_logs(user_id, created_at DESC);

CREATE TABLE media_sources (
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
CREATE INDEX idx_media_progress_user_created ON media_progress(user_id, created_at);

-- 会话：一行 = 一次登录（一个设备）。refresh token 只存 sha256，
-- access token 是无状态签名串不落库。
CREATE TABLE auth_sessions (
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
CREATE INDEX idx_auth_sessions_user ON auth_sessions(user_id, expires_at DESC);

-- 在线看番（M7，0006_online）：实例级规则 + 按用户隔离的绑定/进度
CREATE TABLE online_rules (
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
CREATE INDEX idx_online_progress_user_anime ON online_progress(user_id, anime_id);
