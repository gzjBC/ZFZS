"""生成在线看番浏览器验收用临时库（仅 test/ 使用，不触碰真实库）。"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
DB = Path(sys.argv[1]).resolve()
if DB.exists():
    DB.unlink()
DB.parent.mkdir(parents=True, exist_ok=True)
conn = sqlite3.connect(DB)
conn.executescript((BACKEND / "db" / "schema.sql").read_text(encoding="utf-8"))
conn.commit()
conn.close()

os.environ["DB_PATH"] = str(DB)
sys.path.insert(0, str(BACKEND))

from app.core.security import hash_password  # noqa: E402
from app.core.timeutil import now_iso  # noqa: E402
from app.core.db import SessionLocal  # noqa: E402
from app.models.entities import Anime, User, UserSetting, UserTrack  # noqa: E402
from app.models.online import OnlineBinding, OnlineRule  # noqa: E402

now = now_iso()
rule = {
    "name": "E2E 规则",
    "version": "1.0",
    "type": "anime",
    "baseURL": "https://example.invalid",
    "searchURL": "https://example.invalid/search?q=@keyword",
    "searchList": "//div[@class='result']",
    "searchName": ".//h3/a",
    "searchResult": ".//h3/a",
    "chapterRoads": "//div[@class='road']",
    "chapterResult": ".//a",
    "videoURL": {"mode": "regex", "value": r"(url_\d+/[^\s]+\.m3u8)"},
}
chapters = {
    "roads": [
        {
            "index": 0,
            "name": "线路1",
            "episodes": [
                {
                    "key": "ep-1",
                    "label": "第1集",
                    "episode_no": 1,
                    "url": "https://test-streams.mux.dev/x36xhzz/x36xhzz.m3u8",
                },
                {
                    "key": "ep-2",
                    "label": "第2集",
                    "episode_no": 2,
                    "url": "https://test-streams.mux.dev/x36xhzz/x36xhzz.m3u8",
                },
            ],
        }
    ]
}

with SessionLocal() as db:
    user = User(
        username="e2etester",
        username_norm="e2etester",
        email="e2e@example.test",
        email_norm="e2e@example.test",
        password_hash=hash_password("Passw0rd!"),
        credential_version=0,
        created_at=now,
        updated_at=now,
    )
    db.add(user)
    db.flush()
    db.add(
        UserSetting(
            user_id=user.id,
            notify_enabled=1,
            created_at=now,
            updated_at=now,
        )
    )
    anime = Anime(
        title="在线 E2E 测试番",
        title_orig="Online E2E Test",
        title_norm="在线 e2e 测试番",
        cover_url="/assets/cover-01.jpg",
        type="tv",
        status="airing",
        total_episodes=12,
        current_episodes=2,
        broadcast_start_date="2026-12-01",
        source="third_party",
        is_available=1,
        created_at=now,
        updated_at=now,
    )
    db.add(anime)
    db.flush()
    db.add(
        OnlineRule(
            user_id=user.id,
            name="E2E 规则",
            version="1.0",
            domain="example.invalid",
            config_json=json.dumps(rule, ensure_ascii=False),
            enabled=1,
            last_test_ok=1,
            last_test_at=now,
            last_test_message="",
            created_at=now,
            updated_at=now,
        )
    )
    db.flush()
    rule_row = db.query(OnlineRule).one()
    db.add(
        OnlineBinding(
            user_id=user.id,
            anime_id=anime.id,
            rule_id=rule_row.id,
            entry_url="https://example.invalid/anime/1",
            entry_title="在线 E2E 测试番",
            road_index=0,
            chapters_json=json.dumps(chapters, ensure_ascii=False),
            fetched_at=now,
            created_at=now,
            updated_at=now,
        )
    )
    db.add(
        UserTrack(
            user_id=user.id,
            anime_id=anime.id,
            status="wanted",
            watched_episodes=0,
            added_at=now,
            version=1,
            created_at=now,
            updated_at=now,
        )
    )
    db.commit()
    print(json.dumps({"user_id": user.id, "anime_id": anime.id, "db": str(DB)}, ensure_ascii=False))
