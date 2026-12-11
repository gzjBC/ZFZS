"""示例数据播种（纯标准库 sqlite3，不依赖 SQLAlchemy，可直接 python 运行）。

用法（在 backend 目录下）：
    python db/seed_data.py                  # 播番剧 + 标签 + 热门快照
    python db/seed_data.py --user alice     # 额外为 alice 生成四态追番与提醒
    python db/seed_data.py --reset          # 先清空业务表（保留 users）再播种
    python db/seed_data.py --db other.db    # 指定库文件

说明：番剧条目使用真实作品的公开信息（标题、首播日、集数、类型）作为本地演示基线；
评分与简介是示例文本。连载中作品（海贼王、名侦探柯南）的已更新集数为演示值，
不用于对外展示；不虚构尚未播出的番剧。
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
DEFAULT_DB = BACKEND_DIR / "star_dream.db"

# (标题, 原名, 首播日, 总集数, 类型, 状态, 评分, 已更新集数, 标签)
ANIMES = [
    ("葬送的芙莉莲", "葬送のフリーレン", "2023-09-29", 28, "tv", "completed", 9.4, 28, ["奇幻", "冒险"]),
    ("我推的孩子", "【推しの子】", "2023-04-12", 11, "tv", "completed", 8.8, 11, ["偶像", "悬疑"]),
    ("咒术回战 第二季", "呪術廻戦 懐玉・玉折／渋谷事変", "2023-07-06", 23, "tv", "completed", 9.0, 23, ["热血", "奇幻"]),
    ("孤独摇滚！", "ぼっち・ざ・ろっく！", "2022-10-08", 12, "tv", "completed", 9.1, 12, ["音乐", "日常"]),
    ("莉可丽丝", "リコリス・リコイル", "2022-07-02", 13, "tv", "completed", 8.6, 13, ["动作", "日常"]),
    ("赛博朋克：边缘行者", "サイバーパンク エッジランナーズ", "2022-09-13", 10, "tv", "completed", 9.2, 10, ["科幻", "热血"]),
    ("进击的巨人 最终季 完结篇", "進撃の巨人 The Final Season 完結編", "2023-03-03", 2, "tv", "completed", 9.5, 2, ["热血", "悬疑"]),
    ("鬼灭之刃 刀匠村篇", "鬼滅の刃 刀鍛冶の里編", "2023-04-09", 11, "tv", "completed", 8.7, 11, ["热血", "奇幻"]),
    ("电锯人", "チェンソーマン", "2022-10-11", 12, "tv", "completed", 8.5, 12, ["热血", "奇幻"]),
    ("来自深渊 烈日的黄金乡", "メイドインアビス 烈日の黄金郷", "2022-07-06", 12, "tv", "completed", 8.9, 12, ["奇幻", "冒险"]),
    ("夏日重现", "サマータイムレンダ", "2022-04-14", 25, "tv", "completed", 8.9, 25, ["悬疑", "科幻"]),
    ("灵能百分百 III", "モブサイコ100 III", "2022-10-05", 12, "tv", "completed", 9.0, 12, ["热血", "日常"]),
    ("86-不存在的战区-", "86-エイティシックス-", "2021-04-10", 23, "tv", "completed", 8.9, 23, ["科幻", "战争"]),
    ("摇曳露营△ 第二季", "ゆるキャン△ SEASON2", "2021-01-07", 13, "tv", "completed", 9.2, 13, ["日常", "治愈"]),
    ("奇巧计程车", "オッドタクシー", "2021-04-05", 13, "tv", "completed", 9.3, 13, ["悬疑", "群像"]),
    ("平家物语", "平家物語", "2022-01-12", 11, "tv", "completed", 8.8, 11, ["历史", "剧情"]),
    ("更衣人偶坠入爱河", "その着せ替え人形は恋をする", "2022-01-08", 12, "tv", "completed", 8.4, 12, ["恋爱", "日常"]),
    ("辉夜大小姐想让我告白 第三季", "かぐや様は告らせたい-ウルトラロマンティック-", "2022-04-08", 13, "tv", "completed", 9.1, 13, ["恋爱", "喜剧"]),
    ("无职转生 第二季", "無職転生 II", "2023-07-02", 12, "tv", "completed", 8.8, 12, ["奇幻", "冒险"]),
    ("死神 千年血战篇", "BLEACH 千年血戦篇", "2022-10-10", 13, "tv", "completed", 8.8, 13, ["热血", "奇幻"]),
    ("某科学的超电磁炮T", "とある科学の超電磁砲T", "2020-01-10", 25, "tv", "completed", 8.5, 25, ["科幻", "日常"]),
    ("你的名字。", "君の名は。", "2016-08-26", 1, "movie", "completed", 8.9, 1, ["恋爱", "奇幻"]),
    ("天气之子", "天気の子", "2019-07-19", 1, "movie", "completed", 8.2, 1, ["恋爱", "奇幻"]),
    ("铃芽之旅", "すずめの戸締まり", "2022-11-11", 1, "movie", "completed", 8.0, 1, ["冒险", "奇幻"]),
    ("千年女优", "千年女優", "2001-07-28", 1, "movie", "completed", 9.0, 1, ["剧情", "历史"]),
    ("海贼王", "ONE PIECE", "1999-10-20", None, "tv", "airing", 9.2, 1130, ["冒险", "热血"]),
    ("名侦探柯南", "名探偵コナン", "1996-01-08", None, "tv", "airing", 8.6, 1160, ["悬疑", "推理"]),
]

# 演示用户追番：(标题, 状态, 已看集数)
DEMO_TRACKS = [
    ("海贼王", "watching", 1075),
    ("名侦探柯南", "watching", 1150),
    ("葬送的芙莉莲", "completed", 28),
    ("孤独摇滚！", "completed", 12),
    ("我推的孩子", "wanted", 0),
    ("电锯人", "dropped", 4),
]


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def quarter_of(day: date) -> str:
    return f"{day.year}Q{(day.month - 1) // 3 + 1}"


def title_norm(title: str, title_orig: str | None) -> str:
    return " ".join(t for t in (title, title_orig) if t).strip().lower()


def cover_url(title: str) -> str:
    return "https://placehold.co/300x420/1b1b2b/9a8fff?text=" + title.split(" ")[0][:6]


def synopsis(title: str, tags: list[str], day: date) -> str:
    return f"{title}（{day.year} 年）是一部{'、'.join(tags)}题材的动画作品。本条简介为本地演示文本。"


def connect(db_path: Path) -> sqlite3.Connection:
    if not db_path.exists():
        raise SystemExit(f"数据库不存在：{db_path}，请先执行 python db/init_db.py")
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def clear_business_tables(conn: sqlite3.Connection) -> None:
    for table in (
        "track_logs",
        "notifications",
        "user_tracks",
        "weekly_hot_snapshots",
        "anime_tags",
        "anime_external_ids",
        "animes",
        "tags",
    ):
        conn.execute(f"DELETE FROM {table}")
    conn.commit()


def seed_animes(conn: sqlite3.Connection) -> int:
    ts = now_iso()
    created = 0
    for index, row in enumerate(ANIMES, start=1):
        title, orig, start, total, kind, status, score, current, tags = row
        if conn.execute("SELECT 1 FROM animes WHERE title = ?", (title,)).fetchone():
            continue
        day = date.fromisoformat(start)
        cur = conn.execute(
            """
            INSERT INTO animes (
                title, title_orig, title_norm, cover_url, synopsis, score, type,
                broadcast_year, status, broadcast_start_date, season, broadcast_weekday,
                total_episodes, current_episodes, source, is_available, created_at, updated_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,'manual',1,?,?)
            """,
            (
                title,
                orig,
                title_norm(title, orig),
                cover_url(title),
                synopsis(title, tags, day),
                score,
                kind,
                day.year,
                status,
                start,
                quarter_of(day),
                day.isoweekday(),
                total,
                current,
                ts,
                ts,
            ),
        )
        anime_id = cur.lastrowid
        conn.execute(
            "INSERT INTO anime_external_ids (anime_id, provider, external_id, created_at) VALUES (?,?,?,?)",
            (anime_id, "bangumi", f"demo-{index:04d}", ts),
        )
        for name in tags:
            found = conn.execute("SELECT id FROM tags WHERE name = ?", (name,)).fetchone()
            if found is None:
                tag_id = conn.execute(
                    "INSERT INTO tags (name, created_at) VALUES (?,?)", (name, ts)
                ).lastrowid
            else:
                tag_id = found["id"]
            conn.execute(
                "INSERT OR IGNORE INTO anime_tags (anime_id, tag_id, created_at) VALUES (?,?,?)",
                (anime_id, tag_id, ts),
            )
        created += 1
    conn.commit()
    return created


def seed_hot_snapshot(conn: sqlite3.Connection) -> int:
    today = date.today()
    week_start = today - timedelta(days=today.weekday())
    snapshot_date = week_start.isoformat()
    if conn.execute(
        "SELECT 1 FROM weekly_hot_snapshots WHERE snapshot_date = ?", (snapshot_date,)
    ).fetchone():
        return 0
    top = conn.execute(
        "SELECT id FROM animes WHERE status <> 'upcoming' ORDER BY score DESC, id ASC LIMIT 10"
    ).fetchall()
    ts = now_iso()
    for rank, row in enumerate(top, start=1):
        conn.execute(
            """INSERT INTO weekly_hot_snapshots
               (snapshot_date, anime_id, rank_no, track_count_7d, created_at)
               VALUES (?,?,?,?,?)""",
            (snapshot_date, row["id"], rank, max(0, 120 - rank * 9), ts),
        )
    conn.commit()
    return len(top)


def seed_user_tracks(conn: sqlite3.Connection, username: str) -> dict:
    user = conn.execute(
        "SELECT id FROM users WHERE username_norm = ?", (username.strip().lower(),)
    ).fetchone()
    if user is None:
        return {"error": f"用户 {username} 不存在，请先注册"}

    ts = now_iso()
    quarter = quarter_of(date.today())
    tracks = 0
    for title, status, watched in DEMO_TRACKS:
        anime = conn.execute("SELECT id FROM animes WHERE title = ?", (title,)).fetchone()
        if anime is None:
            continue
        if conn.execute(
            "SELECT 1 FROM user_tracks WHERE user_id = ? AND anime_id = ?",
            (user["id"], anime["id"]),
        ).fetchone():
            continue
        track_id = conn.execute(
            """INSERT INTO user_tracks
               (user_id, anime_id, status, watched_episodes, added_at, started_at,
                finished_at, finished_quarter, dropped_at, version, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,1,?,?)""",
            (
                user["id"],
                anime["id"],
                status,
                watched,
                ts,
                ts if status in {"watching", "completed"} else None,
                ts if status == "completed" else None,
                quarter if status == "completed" else None,
                ts if status == "dropped" else None,
                ts,
                ts,
            ),
        ).lastrowid
        conn.execute(
            """INSERT INTO track_logs
               (user_id, track_id, anime_id, action, from_status, to_status,
                from_episodes, to_episodes, created_at)
               VALUES (?,?,?,'create',NULL,?,NULL,?,?)""",
            (user["id"], track_id, anime["id"], status, watched, ts),
        )
        tracks += 1

    notifies = 0
    rows = conn.execute(
        """SELECT t.anime_id, t.watched_episodes, a.current_episodes
           FROM user_tracks t JOIN animes a ON a.id = t.anime_id
           WHERE t.user_id = ? AND t.status = 'watching' AND t.watched_episodes < a.current_episodes""",
        (user["id"],),
    ).fetchall()
    for row in rows:
        exists = conn.execute(
            "SELECT 1 FROM notifications WHERE user_id = ? AND anime_id = ? AND episode_no = ?",
            (user["id"], row["anime_id"], row["current_episodes"]),
        ).fetchone()
        if exists:
            continue
        conn.execute(
            """INSERT INTO notifications
               (user_id, anime_id, episode_no, is_read, read_at, created_at, updated_at)
               VALUES (?,?,?,0,NULL,?,?)""",
            (user["id"], row["anime_id"], row["current_episodes"], ts, ts),
        )
        notifies += 1
    conn.commit()
    return {"tracks_created": tracks, "notifications_created": notifies}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="追番助手示例数据播种")
    parser.add_argument("--db", default=str(DEFAULT_DB), help="库文件路径")
    parser.add_argument("--user", help="为指定用户名生成追番与提醒演示数据")
    parser.add_argument("--reset", action="store_true", help="先清空业务表（保留 users）")
    args = parser.parse_args(argv)

    conn = connect(Path(args.db))
    try:
        if args.reset:
            clear_business_tables(conn)
            print("[reset] 业务表已清空")
        print(f"[animes] 新建 {seed_animes(conn)} 条")
        print(f"[hot] 写入快照 {seed_hot_snapshot(conn)} 条")
        if args.user:
            print(f"[user] {args.user}: {seed_user_tracks(conn, args.user)}")
    finally:
        conn.close()
    print("[done] 示例数据播种完成")
    return 0


if __name__ == "__main__":
    sys.exit(main())