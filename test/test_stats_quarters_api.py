"""个人统计季度分布（StatsDTO.quarters）：字段、文案、排序、口径。"""

from __future__ import annotations

import sqlite3

import conftest
from conftest import Client, new_user


def _force_quarter(track_id: int, quarter: str) -> None:
    """直接改库造多季度数据：完成季度由服务端按完成时间推导，接口无法伪造历史季度。"""
    conn = sqlite3.connect(str(conftest.TEST_DB))
    try:
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute(
            "UPDATE user_tracks SET finished_quarter = ? WHERE id = ?", (quarter, track_id)
        )
        conn.commit()
    finally:
        conn.close()


def _finish(c: Client, anime_id: int) -> dict:
    t = c.ok("POST", "/api/v1/tracks", json={"anime_id": anime_id, "status": "watching", "watched_episodes": 1})
    return c.ok(
        "PATCH",
        f"/api/v1/tracks/{t['id']}",
        json={"status": "completed", "version": t["version"]},
    )


def test_stats_quarters_empty_when_no_tracks(user, seeded):
    c, _u = user
    data = c.ok("GET", "/api/v1/me/stats")
    assert data["quarters"] == []
    assert data["completion_rate"] is None


def test_stats_quarters_shape_and_order(user, seeded):
    c, _u = user
    a, b, d = _finish(c, seeded[1]), _finish(c, seeded[3]), _finish(c, seeded[4])

    _force_quarter(a["id"], "2026Q4")
    _force_quarter(b["id"], "2026Q4")
    _force_quarter(d["id"], "2025Q1")

    data = c.ok("GET", "/api/v1/me/stats")
    quarters = data["quarters"]

    assert [q["quarter"] for q in quarters] == ["2026Q4", "2025Q1"], "应按季度倒序"
    assert quarters[0]["count"] == 2
    assert quarters[0]["label"] == "2026 年 10-12 月", "StatsDTO §3.6 要求 label 文案"
    assert quarters[1]["label"] == "2025 年 1-3 月"
    for item in quarters:
        assert set(item) == {"quarter", "label", "count"}


def test_me_stats_same_contract(user, seeded):
    """/me 里的 stats 必须与 /me/stats 同口径（API-04 明确）。"""
    c, _u = user
    t = _finish(c, seeded[1])
    _force_quarter(t["id"], "2026Q3")

    stats = c.ok("GET", "/api/v1/me/stats")
    overview = c.ok("GET", "/api/v1/me")["stats"]

    assert overview["quarters"] == stats["quarters"]
    assert overview["completion_rate"] == stats["completion_rate"]
    assert overview["quarters"][0]["label"] == "2026 年 7-9 月"


def test_completion_rate_excludes_dropped(user, seeded):
    c, _u = user
    _finish(c, seeded[1])
    watching = c.ok("POST", "/api/v1/tracks", json={"anime_id": seeded[0], "status": "watching", "watched_episodes": 1})
    dropped = c.ok("POST", "/api/v1/tracks", json={"anime_id": seeded[3], "status": "wanted"})
    c.ok("PATCH", f"/api/v1/tracks/{dropped['id']}", json={"status": "dropped", "version": dropped["version"]})

    data = c.ok("GET", "/api/v1/me/stats")
    assert data["completed"] == 1 and data["watching"] == 1 and data["dropped"] == 1
    assert data["completion_rate"] == 50.0, "1 /（1+1+0）应为 50%，弃番不进分母"
    assert data["total"] == 3, "累计追番含弃番"