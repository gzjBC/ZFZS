"""每周更新时间（animes.broadcast_time）链路测试。

覆盖三块：
1. 标题归一化与匹配（季号写法不同要能对上，季号不同不能对上）
2. 时间换算（日本时间 → 北京时间、24:00 这类跨日写法）
3. 首页「按放送日分栏」把时间带到前端
"""

from __future__ import annotations

from conftest import create_anime, new_user

from db.sync_airtimes import (
    Slot,
    match_and_apply,
    norm_title,
    normalize_clock,
    parse_bili,
    parse_yuc,
    title_score,
    to_beijing,
)


# ------------------------------------------------------------------ 标题归一化
def test_norm_title_unifies_season_words():
    # 同一部番的四种季号写法归一化后，核心名与季号标记完全一致
    variants = ["某番 第二季", "某番第2期", "某番 Season 2", "某番 Part.2"]
    assert len({norm_title(v) for v in variants}) == 1


def test_norm_title_strips_brackets_and_punct():
    # 括号里的注释整段丢弃（「【测试】某番！」里的【测试】是标注，不是片名）
    assert norm_title("某番！") == "某番"
    assert norm_title("某番（中配）") == "某番"
    assert norm_title("某番【第2季】") == "某番"


def test_title_score_matches_translated_names():
    # 「就是剑」和「成为魔剑」是不同译名，但季号一致，仍应达到可用分数
    assert title_score("转生就是剑 第二季", "转生成为魔剑第2期") > 0.5
    # 同一部、季号写法不同 → 命中最高档
    assert title_score("佐佐木与文鸟小哔第2期", "佐佐木与文鸟小哔 第二季") >= 0.95
    # 季号不同直接判否，避免第二季串到第一季；只有一边带季号也压到阈值以下
    assert title_score("某番 第二季", "某番") < 0.72
    assert title_score("某番 第二季", "某番 第三季") == 0.0
    # 反过来：库里有季号、时间源泛指（时间表只列当季在播）→ 认
    assert title_score("凡人修仙传", "凡人修仙传 第五季") >= 0.94


# ------------------------------------------------------------------ 时间换算
def test_to_beijing_shifts_one_hour():
    assert to_beijing(1, "22:00") == (1, "21:00")
    assert to_beijing(5, "23:30") == (5, "22:30")


def test_to_beijing_handles_midnight_cross():
    # 周一 00:30（日本）＝ 周日 23:30（北京），星期要跟着退回一天
    assert to_beijing(1, "00:30") == (7, "23:30")
    # 周一 24:00（日本的深夜 24 点）＝ 周一 23:00（北京）
    assert to_beijing(1, "24:00") == (1, "23:00")


def test_normalize_clock_carries_day_shift():
    assert normalize_clock("23:05") == (0, "23:05")
    assert normalize_clock("24:00") == (1, "00:00")


# ------------------------------------------------------------------ 解析
YUC_HTML = """
<!--周一-->
<div><table class="date_" width="100%"><tr><td class="date2">周一 (月)</td></tr></table></div>
<div style="float:left"><div class="div_date"><p class="imgtext4">22:00~</p><p class="imgep">10/5~</p></div>
<div><table width="120px"><tr><td colspan="3" class="date_title_">某番<br>第二季</td></tr></table></div></div>
<div style="float:left"><div class="div_date"><p class="imgtext4">24:00~</p><p class="imgep">10/6~</p></div>
<div><table width="120px"><tr><td colspan="3" class="date_title__">深夜档<br>测试</td></tr></table></div></div>
<!--周二-->
<div><table class="date_" width="100%"><tr><td class="date2">周二 (火)</td></tr></table></div>
<div style="float:left"><div class="div_date"><p class="imgtext4">19:30~</p><p class="imgep">10/7~</p></div>
<div><table width="120px"><tr><td colspan="3" class="date_title_">晚间档</td></tr></table></div></div>
"""


def test_parse_yuc_builds_beijing_slots():
    slots = parse_yuc(YUC_HTML)
    assert [(s.weekday, s.time) for s in slots] == [(1, "21:00"), (1, "23:00"), (2, "18:30")]
    # 标题里的排版换行要拼回去，中文之间不补空格
    assert slots[0].title == "某番第二季"
    assert all(s.source == "yuc" for s in slots)


def test_parse_bili_dedupes_same_title_per_day():
    payload = {
        "result": [
            {
                "day_of_week": 5,
                "episodes": [
                    {"title": "某番", "pub_time": "22:30"},
                    {"title": "某番", "pub_time": "22:30"},
                    {"title": "国创番", "pub_time": "11:00"},
                ],
            },
            {"day_of_week": 7, "episodes": [{"title": "周日番", "pub_time": "24:00"}]},
        ]
    }
    slots = parse_bili(payload)
    assert [(s.weekday, s.time, s.title) for s in slots] == [
        (5, "22:30", "某番"),
        (5, "11:00", "国创番"),
        (1, "00:00", "周日番"),  # 周日 24:00 → 周一 00:00
    ]


def test_parse_bili_skips_bad_rows():
    payload = {"result": [{"day_of_week": 0, "episodes": [{"title": "x", "pub_time": "10:00"}]},
                          {"day_of_week": 3, "episodes": [{"title": "", "pub_time": "10:00"},
                                                          {"title": "好番", "pub_time": "不是时间"}]}]}
    assert parse_bili(payload) == []


# ------------------------------------------------------------------ 写库与首页
def test_match_and_apply_writes_time():
    title = "测试匹配番·时间专用 第二季"
    anime_id = create_anime(
        {
            "title": title,
            "status": "airing",
            "type": "tv",
            "broadcast_start_date": "2026-10-09",
            "broadcast_weekday": 5,
            "total_episodes": 12,
            "current_episodes": 3,
        }
    )
    stat = match_and_apply([Slot(weekday=5, time="21:00", title="测试匹配番·时间专用第2期", source="yuc")], dry_run=False)
    assert stat["matched"] >= 1
    assert stat["updated"] >= 1

    from sqlalchemy import select

    from app.core.db import SessionLocal
    from app.models.entities import Anime

    with SessionLocal() as db:
        row = db.get(Anime, anime_id)
        assert row.broadcast_time == "21:00"
        assert row.broadcast_weekday == 5


def test_home_airing_week_carries_broadcast_time():
    title = "测试匹配番·首页时间 第3期"
    create_anime(
        {
            "title": title,
            "status": "airing",
            "type": "tv",
            "broadcast_start_date": "2026-10-08",
            "broadcast_weekday": 4,
            "broadcast_time": "13:00",
            "total_episodes": 12,
            "current_episodes": 5,
        }
    )
    client, _ = new_user(prefix="wd")
    data = client.ok("GET", "/api/v1/home")
    week = data["season_preview"]["airing_week"]
    items = [item for col in week if col["weekday"] == 4 for item in col["items"]]
    target = next(i for i in items if i["title"] == title)
    assert target["broadcast_time"] == "13:00"


def test_airing_week_has_seven_columns():
    client, _ = new_user(prefix="wd2")
    data = client.ok("GET", "/api/v1/home")
    week = data["season_preview"]["airing_week"]
    assert [col["weekday"] for col in week] == [1, 2, 3, 4, 5, 6, 7]
    assert all("items" in col for col in week)