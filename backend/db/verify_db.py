"""数据库结构与约束校验。

用法（项目根目录）：
    python backend/db/verify_db.py

分两部分：
  A. 真实库结构校验——表清单、索引清单、PRAGMA 生效情况
  B. 约束行为校验——把 schema.sql 载入内存库，逐条验证 CHECK / UNIQUE / FK /
     CASCADE / RESTRICT 是否真的拦得住（不改动 star_dream.db 一行数据）

依据：开发文档/数据库设计.md v1.1 §5、附录 A、附录 D
"""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

DB_DIR = Path(__file__).resolve().parent
BACKEND_DIR = DB_DIR.parent
SCHEMA_FILE = DB_DIR / "schema.sql"
DB_FILE = BACKEND_DIR / "star_dream.db"

EXPECTED_TABLES = {
    "users",
    "animes",
    "user_tracks",
    "notifications",
    "user_settings",
    "tags",
    "anime_tags",
    "anime_external_ids",
    "sync_jobs",
    "ai_generations",
    "weekly_hot_snapshots",
    "track_logs",
    "media_sources",
    "media_episodes",
    "media_progress",
}

EXPECTED_INDEXES = {
    "idx_animes_season",
    "idx_animes_status_bdate",
    "idx_animes_bdate",
    "idx_animes_score",
    "idx_animes_type",
    "idx_animes_year",
    "idx_animes_title_norm",
    "idx_tracks_user_status_updated",
    "idx_tracks_user_finished",
    "idx_tracks_user_added",
    "idx_tracks_anime_status",
    "idx_tracks_added_at",
    "idx_notif_unread",
    "idx_notif_list",
    "idx_anime_tags_tag",
    "idx_ext_anime",
    "idx_sync_started",
    "idx_ai_user_time",
    "idx_hot_date_rank",
    "idx_track_logs_user_time",
    "idx_media_sources_user_created",
    "idx_media_episodes_user_created",
    "idx_media_progress_user_created",
}

NOW = "2026-12-08T06:30:00Z"
TODAY = "2026-12-08"

results: list[tuple[bool, str]] = []


def check(ok: bool, label: str, detail: str = "") -> None:
    results.append((ok, label))
    mark = "PASS" if ok else "FAIL"
    print(f"[{mark}] {label}" + (f" — {detail}" if detail and not ok else ""))


def connect(path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    # 关掉 python 的隐式事务，改用 SAVEPOINT 精确控制，
    # 避免某条用例失败时把前面已通过的数据一起回滚
    conn.isolation_level = None
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


# ---------------------------------------------------------------------------
# A. 真实库结构
# ---------------------------------------------------------------------------
def verify_real_db() -> None:
    print("\n=== A. 真实库结构 ===")
    if not DB_FILE.exists():
        check(False, "数据库文件存在", str(DB_FILE))
        return
    check(True, "数据库文件存在", str(DB_FILE))

    conn = connect(DB_FILE)
    try:
        tables = {
            r["name"]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        }
        indexes = {
            r["name"]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index' AND name NOT LIKE 'sqlite_%'"
            )
        }
        missing_t = EXPECTED_TABLES - tables
        extra_t = tables - EXPECTED_TABLES
        check(not missing_t and not extra_t, f"表清单与设计一致（{len(tables)} 张）",
              f"缺 {sorted(missing_t)} 多 {sorted(extra_t)}")

        missing_i = EXPECTED_INDEXES - indexes
        extra_i = indexes - EXPECTED_INDEXES
        check(not missing_i and not extra_i, f"索引清单与设计一致（{len(indexes)} 个）",
              f"缺 {sorted(missing_i)} 多 {sorted(extra_i)}")

        fk = conn.execute("PRAGMA foreign_keys").fetchone()[0]
        check(fk == 1, "foreign_keys 已开启")
        jm = conn.execute("PRAGMA journal_mode").fetchone()[0].lower()
        check(jm == "wal", "journal_mode = WAL", jm)
        bt = conn.execute("PRAGMA busy_timeout").fetchone()[0]
        check(bt == 5000, "busy_timeout = 5000", str(bt))

        # 表为空才说明是干净交付
        for t in sorted(tables):
            n = conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            if n:
                check(False, "库内无业务数据", f"{t} 有 {n} 行")
                break
        else:
            check(True, "库内无业务数据（纯结构）")

        # 外键声明数量（文档要求外键一律显式声明：user_tracks 2、notifications 2、
        # anime_tags 2、user_settings 1、anime_external_ids 1、ai_generations 1、
        # weekly_hot_snapshots 1、track_logs 1、三张媒体表各 2，共 17 条）
        fk_rows = 0
        for t in sorted(tables):
            fk_rows += len(conn.execute(f"PRAGMA foreign_key_list({t})").fetchall())
        check(fk_rows == 17, f"外键声明 {fk_rows} 条（文档口径 17 条）", str(fk_rows))
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# B. 约束行为（内存库）
# ---------------------------------------------------------------------------
class Mem:
    """内存库封装：每个用例用 SAVEPOINT 隔离，只回滚本条语句的影响。"""

    def __init__(self) -> None:
        self.conn = connect(":memory:")
        self.conn.executescript(SCHEMA_FILE.read_text(encoding="utf-8"))

    def ok(self, label: str, sql: str, params: tuple = ()) -> None:
        c = self.conn
        c.execute("SAVEPOINT sp")
        try:
            c.execute(sql, params)
        except sqlite3.Error as e:
            c.execute("ROLLBACK TO sp")
            c.execute("RELEASE sp")
            check(False, label, str(e))
            return
        c.execute("RELEASE sp")
        check(True, label)

    def blocked(self, label: str, sql: str, params: tuple = ()) -> None:
        c = self.conn
        c.execute("SAVEPOINT sp")
        try:
            c.execute(sql, params)
        except sqlite3.IntegrityError:
            c.execute("ROLLBACK TO sp")
            c.execute("RELEASE sp")
            check(True, label)
            return
        c.execute("ROLLBACK TO sp")   # 未被拦截，撤销这次插入，避免污染后续用例
        c.execute("RELEASE sp")
        check(False, label, "未被拦截")

    def query_plan(self, label: str, sql: str, params: tuple, index: str) -> None:
        rows = self.conn.execute("EXPLAIN QUERY PLAN " + sql, params).fetchall()
        detail = " ".join(r["detail"] for r in rows)
        check(index in detail, label, detail)


def seed_base(m: Mem) -> None:
    m.conn.executescript(
        f"""
        INSERT INTO users (id, username, username_norm, email, email_norm,
                           password_hash, created_at, updated_at)
        VALUES (1, 'Sakura', 'sakura', 'sakura@example.com', 'sakura@example.com',
                'argon2$dummy', '{NOW}', '{NOW}');

        INSERT INTO animes (id, title, title_norm, type, broadcast_year, status,
                            broadcast_start_date, season, broadcast_weekday,
                            total_episodes, current_episodes, created_at, updated_at)
        VALUES (1, '钢铁纪元 01', '钢铁纪元01tv', 'tv', 2026, 'airing',
                '2026-10-02', '2026Q4', 5, 12, 9, '{NOW}', '{NOW}'),
               (2, '雨夜的不在场证明', '雨夜的不在场证明tv', 'tv', 2025, 'completed',
                '2025-11-01', '2025Q4', NULL, 11, 11, '{NOW}', '{NOW}');
        """
    )


def verify_constraints() -> None:
    print("\n=== B. 约束行为 ===")
    m = Mem()
    seed_base(m)
    c = m.conn

    # --- users ---
    m.ok("插入用户正常", "INSERT INTO users (id, username, username_norm, email, email_norm, password_hash, created_at, updated_at) VALUES (2,'Kaze','kaze','kaze@example.com','kaze@example.com','h',?,?)", (NOW, NOW))
    m.blocked("用户名长度 < 3 被拦", "INSERT INTO users (username, username_norm, email, email_norm, password_hash, created_at, updated_at) VALUES ('ab','ab','ab@example.com','ab@example.com','h',?,?)", (NOW, NOW))
    m.blocked("用户名长度 > 20 被拦", "INSERT INTO users (username, username_norm, email, email_norm, password_hash, created_at, updated_at) VALUES ('abcdefghijklmnopqrstu','abc','abc@example.com','abc@example.com','h',?,?)", (NOW, NOW))
    m.blocked("username_norm 大小写变体重复被拦", "INSERT INTO users (username, username_norm, email, email_norm, password_hash, created_at, updated_at) VALUES ('SAKURA2','sakura','s2@example.com','s2@example.com','h',?,?)", (NOW, NOW))
    m.blocked("email_norm 重复被拦", "INSERT INTO users (username, username_norm, email, email_norm, password_hash, created_at, updated_at) VALUES ('other','other','Sakura@Example.com','sakura@example.com','h',?,?)", (NOW, NOW))

    # --- animes ---
    m.ok("插入番剧正常（TV / 2026Q4 / airing）", "INSERT INTO animes (id,title,title_norm,type,status,broadcast_start_date,season,broadcast_year,created_at,updated_at) VALUES (3,'测试番','测试番tv','tv','airing','2026-10-05','2026Q4',2026,?,?)", (NOW, NOW))
    m.ok("剧场版 / OVA / 放送日为空：允许", "INSERT INTO animes (id,title,title_norm,type,status,total_episodes,created_at,updated_at) VALUES (4,'测试剧场版','测试剧场版movie','movie','completed',1,?,?)", (NOW, NOW))
    m.ok("season='2027Q1' 合法", "INSERT INTO animes (id,title,title_norm,status,season,created_at,updated_at) VALUES (5,'测试番2','测试番2tv','upcoming','2027Q1',?,?)", (NOW, NOW))
    m.blocked("type 非法值被拦", "INSERT INTO animes (title,title_norm,type,status,created_at,updated_at) VALUES ('x','x','tv_special','airing',?,?)", (NOW, NOW))
    m.blocked("status 非法值被拦", "INSERT INTO animes (title,title_norm,status,created_at,updated_at) VALUES ('x','x','finished',?,?)", (NOW, NOW))
    m.blocked("season='2026Q5' 被 GLOB 拦", "INSERT INTO animes (title,title_norm,status,season,created_at,updated_at) VALUES ('x','x','airing','2026Q5',?,?)", (NOW, NOW))
    m.blocked("total_episodes=0 被拦（禁止用 0 表示未知）", "INSERT INTO animes (title,title_norm,status,total_episodes,created_at,updated_at) VALUES ('x','x','airing',0,?,?)", (NOW, NOW))
    m.blocked("score=11 越界被拦", "INSERT INTO animes (title,title_norm,status,score,created_at,updated_at) VALUES ('x','x','airing',11,?,?)", (NOW, NOW))
    m.blocked("broadcast_weekday=8 被拦", "INSERT INTO animes (title,title_norm,status,broadcast_weekday,created_at,updated_at) VALUES ('x','x','airing',8,?,?)", (NOW, NOW))
    m.blocked("broadcast_year=1899 被拦", "INSERT INTO animes (title,title_norm,status,broadcast_year,created_at,updated_at) VALUES ('x','x','airing',1899,?,?)", (NOW, NOW))

    # --- user_tracks ---
    m.ok("wanted + 0 集：通过", "INSERT INTO user_tracks (id,user_id,anime_id,status,watched_episodes,added_at,created_at,updated_at) VALUES (1,1,1,'wanted',0,?,?,?)", (NOW, NOW, NOW))
    m.blocked("wanted + 3 集：被拦", "INSERT INTO user_tracks (user_id,anime_id,status,watched_episodes,added_at,created_at,updated_at) VALUES (1,2,'wanted',3,?,?,?)", (NOW, NOW, NOW))
    m.blocked("watching + 0 集：被拦", "INSERT INTO user_tracks (user_id,anime_id,status,watched_episodes,added_at,created_at,updated_at) VALUES (1,2,'watching',0,?,?,?)", (NOW, NOW, NOW))
    m.ok("watching + 3 集：通过", "INSERT INTO user_tracks (id,user_id,anime_id,status,watched_episodes,added_at,created_at,updated_at) VALUES (2,1,2,'watching',3,?,?,?)", (NOW, NOW, NOW))
    m.blocked("completed 缺 finished_at/quarter：被拦", "INSERT INTO user_tracks (user_id,anime_id,status,watched_episodes,added_at,created_at,updated_at) VALUES (1,1,'completed',9,?,?,?)", (NOW, NOW, NOW))
    m.ok("completed 完整（总集数未知 + 0 集）：通过", "INSERT INTO user_tracks (id,user_id,anime_id,status,watched_episodes,added_at,finished_at,finished_quarter,created_at,updated_at) VALUES (3,1,3,'completed',0,?,?,'2026Q4',?,?)", (NOW, NOW, NOW, NOW))
    m.ok("completed 完整（总集数已知 + 满集）：通过", "INSERT INTO user_tracks (id,user_id,anime_id,status,watched_episodes,added_at,finished_at,finished_quarter,created_at,updated_at) VALUES (4,1,5,'completed',12,?,?,'2026Q4',?,?)", (NOW, NOW, NOW, NOW))
    m.blocked("非 completed 却带 finished_at：被拦", "INSERT INTO user_tracks (user_id,anime_id,status,watched_episodes,added_at,finished_at,finished_quarter,created_at,updated_at) VALUES (1,1,'watching',2,?,?,'2026Q4',?,?)", (NOW, NOW, NOW, NOW))
    m.blocked("dropped 缺 dropped_at：被拦", "INSERT INTO user_tracks (user_id,anime_id,status,watched_episodes,added_at,created_at,updated_at) VALUES (1,1,'dropped',2,?,?,?)", (NOW, NOW, NOW))
    m.blocked("非 dropped 却带 dropped_at：被拦", "INSERT INTO user_tracks (user_id,anime_id,status,watched_episodes,added_at,dropped_at,created_at,updated_at) VALUES (1,1,'watching',2,?,?,?,?)", (NOW, NOW, NOW, NOW))
    m.blocked("finished_quarter='2026Q5' 被拦", "INSERT INTO user_tracks (user_id,anime_id,status,watched_episodes,added_at,finished_at,finished_quarter,created_at,updated_at) VALUES (1,1,'completed',9,?,?,'2026Q5',?,?)", (NOW, NOW, NOW, NOW))
    m.blocked("version=0 被拦", "INSERT INTO user_tracks (user_id,anime_id,status,watched_episodes,added_at,version,created_at,updated_at) VALUES (1,1,'wanted',0,?,0,?,?)", (NOW, NOW, NOW))
    m.blocked("同一用户重复追同一番被 UNIQUE 拦", "INSERT INTO user_tracks (user_id,anime_id,status,watched_episodes,added_at,created_at,updated_at) VALUES (1,1,'wanted',0,?,?,?)", (NOW, NOW, NOW))

    # --- notifications ---
    m.ok("提醒正常插入", "INSERT INTO notifications (id,user_id,anime_id,episode_no,created_at,updated_at) VALUES (1,1,1,9,?,?)", (NOW, NOW))
    m.blocked("同集重复提醒被三元组唯一键拦", "INSERT INTO notifications (user_id,anime_id,episode_no,created_at,updated_at) VALUES (1,1,9,?,?)", (NOW, NOW))
    m.blocked("episode_no=0 被拦", "INSERT INTO notifications (user_id,anime_id,episode_no,created_at,updated_at) VALUES (1,1,0,?,?)", (NOW, NOW))
    m.blocked("is_read=1 但 read_at 为空被拦", "INSERT INTO notifications (user_id,anime_id,episode_no,is_read,created_at,updated_at) VALUES (1,1,10,1,?,?)", (NOW, NOW))
    m.ok("is_read=1 + read_at 有值：通过", "INSERT INTO notifications (id,user_id,anime_id,episode_no,is_read,read_at,created_at,updated_at) VALUES (2,1,1,10,1,?,?,?)", (NOW, NOW, NOW))

    # --- 其他表 ---
    m.ok("user_settings 默认行插入", "INSERT INTO user_settings (user_id,created_at,updated_at) VALUES (1,?,?)", (NOW, NOW))
    m.blocked("notify_enabled=2 被拦", "INSERT INTO user_settings (user_id,notify_enabled,created_at,updated_at) VALUES (2,2,?,?)", (NOW, NOW))

    m.ok("tag 插入", "INSERT INTO tags (id,name,created_at) VALUES (1,'科幻',?)", (NOW,))
    m.blocked("tag 重名被 UNIQUE 拦", "INSERT INTO tags (name,created_at) VALUES ('科幻',?)", (NOW,))
    m.ok("anime_tags 关联插入", "INSERT INTO anime_tags (anime_id,tag_id,created_at) VALUES (1,1,?)", (NOW,))
    m.blocked("anime_tags 重复主键被拦", "INSERT INTO anime_tags (anime_id,tag_id,created_at) VALUES (1,1,?)", (NOW,))

    m.ok("external_id 插入", "INSERT INTO anime_external_ids (anime_id,provider,external_id,created_at) VALUES (1,'bangumi','400001',?)", (NOW,))
    m.blocked("同 provider+external_id 重复被拦", "INSERT INTO anime_external_ids (anime_id,provider,external_id,created_at) VALUES (2,'bangumi','400001',?)", (NOW,))
    m.blocked("provider 非法值被拦", "INSERT INTO anime_external_ids (anime_id,provider,external_id,created_at) VALUES (1,'mal','x',?)", (NOW,))

    m.ok("sync_job 插入", "INSERT INTO sync_jobs (provider,job_type,status,started_at,created_at) VALUES ('bangumi','full','success',?,?)", (NOW, NOW))
    m.blocked("job_type 非法值被拦", "INSERT INTO sync_jobs (provider,job_type,status,started_at,created_at) VALUES ('bangumi','delta','success',?,?)", (NOW, NOW))

    m.ok("ai_generation 插入", "INSERT INTO ai_generations (user_id,scene,input_hash,prompt_version,model,status,created_at) VALUES (1,'recommend_reason','abc','recommend_reason_v1','deepseek-chat','success',?)", (NOW,))
    m.blocked("同 scene+version+hash 重复被拦（缓存键）", "INSERT INTO ai_generations (user_id,scene,input_hash,prompt_version,model,status,created_at) VALUES (1,'recommend_reason','abc','recommend_reason_v1','deepseek-chat','success',?)", (NOW,))

    m.ok("热门快照插入", "INSERT INTO weekly_hot_snapshots (snapshot_date,anime_id,rank_no,track_count_7d,created_at) VALUES (?,1,1,20,?)", (TODAY, NOW))
    m.blocked("同快照日同番剧重复被拦", "INSERT INTO weekly_hot_snapshots (snapshot_date,anime_id,rank_no,track_count_7d,created_at) VALUES (?,1,2,21,?)", (TODAY, NOW))
    m.blocked("rank_no=0 被拦", "INSERT INTO weekly_hot_snapshots (snapshot_date,anime_id,rank_no,created_at) VALUES (?,1,0,?)", (TODAY, NOW))

    m.ok("track_log 插入", "INSERT INTO track_logs (user_id,track_id,anime_id,action,created_at) VALUES (1,1,1,'create',?)", (NOW,))
    m.blocked("action 非法值被拦", "INSERT INTO track_logs (user_id,track_id,anime_id,action,created_at) VALUES (1,1,1,'update',?)", (NOW,))

    # --- 外键行为 ---
    m.blocked("FK：追番记录指向不存在的用户被拦", "INSERT INTO user_tracks (user_id,anime_id,status,watched_episodes,added_at,created_at,updated_at) VALUES (999,1,'wanted',0,?,?,?)", (NOW, NOW, NOW))
    m.blocked("FK RESTRICT：删除仍有追番记录的番剧被拦", "DELETE FROM animes WHERE id = 1")
    m.ok("FK RESTRICT：番剧改为下架可绕过删除", "UPDATE animes SET is_available = 0 WHERE id = 2")

    # --- 查询计划（文档 §8） ---
    print("\n--- 查询计划 ---")
    m.query_plan(
        "新番页命中 idx_animes_season",
        "SELECT a.* FROM animes a WHERE a.season = ? AND a.broadcast_start_date IS NOT NULL AND a.is_available = 1 ORDER BY a.broadcast_start_date DESC",
        ("2026Q4",),
        "idx_animes_season",
    )
    m.query_plan(
        "已看完命中 idx_tracks_user_finished",
        "SELECT t.* FROM user_tracks t JOIN animes a ON a.id = t.anime_id WHERE t.user_id = ? AND t.status = 'completed' AND substr(t.finished_quarter,1,4) = ? ORDER BY t.finished_quarter DESC, t.finished_at DESC",
        (1, "2026"),
        "idx_tracks_user_finished",
    )
    m.query_plan(
        "未读数命中 idx_notif_unread",
        "SELECT COUNT(*) FROM notifications WHERE user_id = ? AND is_read = 0",
        (1,),
        "idx_notif_unread",
    )
    m.query_plan(
        "提醒生成命中 idx_tracks_anime_status",
        "SELECT user_id FROM user_tracks WHERE anime_id = ? AND status = 'watching'",
        (1,),
        "idx_tracks_anime_status",
    )
    m.query_plan(
        "我的追番分段命中 idx_tracks_user_status_updated",
        "SELECT * FROM user_tracks WHERE user_id = ? AND status = ? ORDER BY updated_at DESC",
        (1, "watching"),
        "idx_tracks_user_status_updated",
    )

    # --- CASCADE（放最后，会清数据） ---
    print("\n--- 级联删除 ---")
    before = c.execute("SELECT COUNT(*) FROM user_tracks").fetchone()[0]
    c.execute("DELETE FROM users WHERE id = 1")
    after = c.execute("SELECT COUNT(*) FROM user_tracks").fetchone()[0]
    check(before > 0 and after == 0, "删除用户级联清理 user_tracks", f"{before} → {after}")
    n_set = c.execute("SELECT COUNT(*) FROM user_settings").fetchone()[0]
    check(n_set == 0, "删除用户级联清理 user_settings", str(n_set))
    n_notif = c.execute("SELECT COUNT(*) FROM notifications").fetchone()[0]
    check(n_notif == 0, "删除用户级联清理 notifications", str(n_notif))
    m.conn.close()


def main() -> int:
    print("追番助手 · 数据库校验")
    print(f"库文件：{DB_FILE}")
    verify_real_db()
    verify_constraints()

    passed = sum(1 for ok, _ in results if ok)
    failed = [(ok, label) for ok, label in results if not ok]
    print(f"\n=== 汇总：{passed}/{len(results)} 通过 ===")
    if failed:
        print("失败项：")
        for _, label in failed:
            print(f"  - {label}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
