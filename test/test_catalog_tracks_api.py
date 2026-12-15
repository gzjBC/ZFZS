"""API-10~20：番剧库（新番页 / 季度 / 全部 / 详情 / 筛选项）与追番管理。

重点覆盖《接口文档》的状态机与口径：all = wanted + watching、完成率分母、
version 乐观锁 409、集数上限 1005、非法迁移 1003。
"""

from __future__ import annotations

from urllib.parse import urlencode

from conftest import Client, create_anime, new_user, unique


# ---------------------------------------------------------------- 番剧库
def test_seasons(client: Client, seeded):
    data = client.ok("GET", "/api/v1/animes/seasons")
    assert data["current"].endswith("Q4") or data["current"].endswith(("Q1", "Q2", "Q3"))
    assert isinstance(data["items"], list)
    assert any(item["season"] == "2026Q4" for item in data["items"]), "示例番覆盖 2026Q4"


def test_season_page(client: Client, seeded):
    data = client.ok("GET", "/api/v1/animes/season?season=2026Q4")
    assert data["season"] == "2026Q4"
    assert data["total"] >= 1
    assert all(item["season"] == "2026Q4" for item in data["items"])

    # 不传 season → 默认当季，不报错
    client.ok("GET", "/api/v1/animes/season")

    client.err("GET", "/api/v1/animes/season?season=2026Q9", code=1001)


def test_filters(client: Client, seeded):
    data = client.ok("GET", "/api/v1/animes/filters")
    # formats（作品形态）在 v1.6 加入：全量收录后需要独立维度区分 TV / 剧场版 / OVA
    assert set(data) == {"years", "statuses", "formats", "tags"}
    assert data["years"] and data["statuses"] and data["tags"] and data["formats"]
    status_values = {item["value"] for item in data["statuses"]}
    assert {"airing", "completed", "upcoming"} <= status_values
    format_values = {item["value"] for item in data["formats"]}
    # 只断言「形状」：seeded 造了 tv 与 movie，ova 由别的用例补录，这里不假设一定存在
    assert format_values <= {"tv", "movie", "ova"}
    assert {"tv", "movie"} <= format_values


def test_list_animes_and_query(client: Client, seeded):
    page = client.ok("GET", "/api/v1/animes?page=1&page_size=3")
    assert len(page["items"]) <= 3
    assert page["total"] >= 5
    first = page["items"][0]
    for key in (
        "id",
        "title",
        "title_orig",
        "cover_url",
        "format",
        "status",
        "broadcast_year",
        "broadcast_start_date",
        "season",
        "total_episodes",
        "current_episodes",
        "score",
        "tags",
        "is_available",
        "hot",
        "track",
    ):
        assert key in first, f"AnimeDTO 缺字段 {key}"
    assert first["track"] is None, "未登录/未追番时 track 应为 null"

    # 关键词搜索
    hit = client.ok("GET", "/api/v1/animes?q=剧场版")
    assert hit["total"] >= 1 and all("剧场版" in item["title"] for item in hit["items"])

    # 标签多选（type = 标签名，逗号分隔）
    tagged = client.ok("GET", "/api/v1/animes?type=奇幻")
    assert tagged["total"] >= 1
    assert all("奇幻" in item["tags"] for item in tagged["items"])

    # 形态筛选
    movie = client.ok("GET", "/api/v1/animes?q=剧场版")
    assert movie["items"][0]["format"] == "movie"

    # 年份 / 状态 / 排序
    client.ok("GET", "/api/v1/animes?year=2024")
    client.ok("GET", "/api/v1/animes?status=airing")
    client.ok("GET", "/api/v1/animes?sort=score")
    client.err("GET", "/api/v1/animes?status=bogus", code=1001)
    client.err("GET", "/api/v1/animes?sort=bogus", code=1001)


def test_title_search_variants_across_catalog_and_tracks(user):
    client, _ = user
    first = create_anime({"title": "3月的狮子", "title_orig": "3月のライオン", "status": "completed"})
    second = create_anime({"title": "3月的狮子 第二季", "status": "completed"})
    for anime_id in (first, second):
        client.ok("POST", "/api/v1/tracks", json={"anime_id": anime_id, "status": "wanted"})

    for query, expected in [
        ("三月的狮子", {first, second}),
        ("三月狮子", {first, second}),
        ("三月的狮子2", {second}),
        ("三月狮子02", {second}),
        ("三月的狮子3", set()),
        ("sanyuedeshizi", {first, second}),
        ("3yuedeshizi", {first, second}),
        ("sanyue 狮子", {first, second}),
        ("sanyuedeshizi2", {second}),
        ("sanyue 狮子 S02", {second}),
        ("sydsz 第二季", {second}),
        ("狮子 第二季", {second}),
        ("狮子　３月", {first, second}),
        ("三月のライオン", {first}),
        ("《３月的狮子》Ｓ０２", {second}),
        ("狮子 Season 2", {second}),
        ("狮子 第三季", set()),
        ("%_", set()),
    ]:
        for path in ("/api/v1/animes?sort=hot&", "/api/v1/animes?", "/api/v1/tracks?"):
            data = client.ok("GET", path + urlencode({"q": query}))
            assert data["total"] == len(expected), (path, query)
            assert {row.get("anime", row)["id"] for row in data["items"]} == expected


def test_search_series_part_alias_and_number_boundary(user):
    """「系列 + 部数」要能穿透独立部名；纯数字关键词按完整数字比对。"""
    client, _ = user
    sbr = create_anime({
        "title": "飙马野郎 JOJO的奇妙冒险 第一赛段",
        "title_orig": "スティール・ボール・ラン ジョジョの奇妙な冒険 1st STAGE",
        "status": "completed",
    })
    stone = create_anime({
        "title": "JOJO的奇妙冒险 石之海",
        "title_orig": "ジョジョの奇妙な冒険 ストーンオーシャン",
        "status": "completed",
    })
    title86 = create_anime({"title": "86-不存在的战区-", "title_orig": "86 -エイティシックス-", "status": "completed"})
    other_number = create_anime({"title": "1868", "title_orig": "1868", "status": "completed"})

    for query, must_have, must_not in [
        ("jojo7", {sbr}, set()),       # 第 7 部标题里没有数字 7，靠别名表命中
        ("jojo 7", {sbr}, set()),
        ("JOJO第七部", {sbr}, set()),
        ("jojo6", {stone}, {sbr}),     # 石之海 = 第 6 部
        ("86", {title86}, {other_number}),
        ("８６", {title86}, {other_number}),
    ]:
        data = client.ok("GET", "/api/v1/animes?" + urlencode({"q": query}))
        got = {row["id"] for row in data["items"]}
        assert must_have <= got, (query, must_have - got)
        assert not (got & must_not), (query, got & must_not)

    # 未收录的第 8 部：宁可返回空，也不能把第 1 部和第 6 部塞进来
    got8 = {row["id"] for row in client.ok("GET", "/api/v1/animes?" + urlencode({"q": "jojo8"}))["items"]}
    assert not (got8 & {sbr, stone})
    assert client.ok("GET", "/api/v1/animes?" + urlencode({"q": "1868"}))["total"] >= 1


def test_search_pinyin(user):
    """拼音全拼 / 首字母 / 拼音带季数都能命中，且首字母只在标题开头生效。

    测试库是整个会话共用的，别的用例也会建番，所以只断言「必须命中」和「必须不命中」。
    """
    client, _ = user
    chainsaw = create_anime({"title": "电锯人", "status": "completed"})
    chainsaw2 = create_anime({"title": "电锯人 第二季", "status": "completed"})
    frieren = create_anime({"title": "葬送的芙莉莲", "status": "completed"})
    # 这个标题首字母串中间恰好有 d-j-r，旧做法（首字母子串匹配）会误命中
    noise = create_anime({"title": "前哨基地，今日无战事", "status": "completed"})

    for query, must_have, must_not in [
        ("dianjuren", {chainsaw, chainsaw2}, {noise}),
        ("dian ju ren", {chainsaw, chainsaw2}, {noise}),
        ("djr", {chainsaw, chainsaw2}, {noise}),
        ("juren", {chainsaw, chainsaw2}, {noise}),
        ("uren", set(), {chainsaw, chainsaw2, noise}),
        ("dianjuren2", {chainsaw2}, {chainsaw, noise}),
        ("zsdfll", {frieren}, {chainsaw, noise}),
        ("zangsongdefulilian", {frieren}, {chainsaw, noise}),
        ("jjdjr", set(), {chainsaw, chainsaw2, noise}),
        ("buzhun", set(), {noise, chainsaw, frieren}),
    ]:
        data = client.ok("GET", "/api/v1/animes?" + urlencode({"q": query}))
        got = {row["id"] for row in data["items"]}
        assert must_have <= got, (query, must_have - got)
        assert not (got & must_not), (query, got & must_not)


def test_search_translation_variants(user):
    """译名不同也算同一部番：搜「电锯人」要能带出《链锯人》。"""
    client, _ = user
    chainsaw = create_anime({"title": "电锯人", "title_orig": "チェンソーマン", "status": "completed"})
    chainsaw_movie = create_anime({"title": "剧场版 链锯人 蕾塞篇", "status": "completed"})
    op = create_anime({"title": "航海王", "title_orig": "ONE PIECE", "status": "completed"})
    unrelated = create_anime({"title": "前哨基地，今日无战事", "status": "completed"})

    for query, must_have in [
        ("电锯人", {chainsaw, chainsaw_movie}),
        ("链锯人", {chainsaw, chainsaw_movie}),
        ("剧场版 电锯人", {chainsaw_movie}),
        ("剧场版 dianjuren", {chainsaw_movie}),
        ("dianjuren 蕾塞", {chainsaw_movie}),
        ("海贼王", {op}),
        ("航海王", {op}),
    ]:
        data = client.ok("GET", "/api/v1/animes?" + urlencode({"q": query}))
        got = {row["id"] for row in data["items"]}
        assert must_have <= got, (query, must_have - got)
        assert unrelated not in got, query


def test_anime_detail(client: Client, seeded):
    anime_id = seeded[0]
    data = client.ok("GET", f"/api/v1/animes/{anime_id}")
    assert data["id"] == anime_id
    assert "synopsis" in data and "data_updated_at" in data
    assert data["track"] is None

    client.err("GET", "/api/v1/animes/999999", code=1002, http=404)
    client.err("GET", "/api/v1/animes/abc", code=1001)


def test_anime_detail_includes_track_when_tracked(user, seeded):
    c, _u = user
    anime_id = seeded[0]
    c.ok("POST", "/api/v1/tracks", json={"anime_id": anime_id, "status": "watching", "watched_episodes": 2})
    data = c.ok("GET", f"/api/v1/animes/{anime_id}")
    assert data["track"] is not None
    assert data["track"]["status"] == "watching"
    assert data["track"]["watched_episodes"] == 2
    assert "version" in data["track"]


# ---------------------------------------------------------------- 追番增删改查
def test_add_track_states(user, seeded):
    c, _u = user
    watching = c.ok(
        "POST", "/api/v1/tracks", json={"anime_id": seeded[0], "status": "watching", "watched_episodes": 3}
    )
    assert watching["status"] == "watching" and watching["watched_episodes"] == 3
    assert watching["created"] is True

    wanted = c.ok("POST", "/api/v1/tracks", json={"anime_id": seeded[1], "status": "wanted"})
    assert wanted["status"] == "wanted" and wanted["watched_episodes"] == 0

    # 幂等：同一番剧再添加不新建
    again = c.ok("POST", "/api/v1/tracks", json={"anime_id": seeded[0], "status": "wanted"})
    assert again["created"] is False and again["id"] == watching["id"]
    assert again["status"] == "watching", "重复添加不得改动既有状态"


def test_add_track_validations(user, seeded):
    c, _u = user
    c.err("POST", "/api/v1/tracks", code=1001, json={})
    c.err("POST", "/api/v1/tracks", code=1001, json={"anime_id": seeded[0], "status": "completed"})
    c.err("POST", "/api/v1/tracks", code=1001, json={"anime_id": seeded[0], "status": "watching", "watched_episodes": "abc"})
    c.err("POST", "/api/v1/tracks", code=1001, json={"anime_id": seeded[0], "status": "watching", "watched_episodes": -1})
    # 超过总集数（示例番 12 集）
    body = c.err(
        "POST", "/api/v1/tracks", code=1005, json={"anime_id": seeded[0], "status": "watching", "watched_episodes": 99}
    )
    assert "12" in body["message"]
    # 总集数未知不设上限
    c.ok("POST", "/api/v1/tracks", json={"anime_id": seeded[4], "status": "watching", "watched_episodes": 500})
    c.err("POST", "/api/v1/tracks", code=1002, http=404, json={"anime_id": 999999, "status": "wanted"})


def test_list_tracks_scope_and_counts(user, seeded):
    c, _u = user
    c.ok("POST", "/api/v1/tracks", json={"anime_id": seeded[0], "status": "watching", "watched_episodes": 1})
    c.ok("POST", "/api/v1/tracks", json={"anime_id": seeded[1], "status": "wanted"})
    c.ok("POST", "/api/v1/tracks", json={"anime_id": seeded[2], "status": "wanted"})

    data = c.ok("GET", "/api/v1/tracks?status=all")
    assert data["total"] == 3, "all 应为 wanted + watching 的合计"
    assert data["counts"]["wanted"] == 2 and data["counts"]["watching"] == 1
    assert data["counts"]["dropped"] == 0

    only_wanted = c.ok("GET", "/api/v1/tracks?status=wanted")
    assert only_wanted["total"] == 2
    assert all(i["status"] == "wanted" for i in only_wanted["items"])

    # 搜索 + 排序
    c.ok("GET", "/api/v1/tracks?status=all&q=测试")
    c.ok("GET", "/api/v1/tracks?status=all&sort=added")
    c.ok("GET", "/api/v1/tracks?status=all&sort=broadcast")
    c.err("GET", "/api/v1/tracks?status=bogus", code=1001)
    c.err("GET", "/api/v1/tracks?sort=bogus", code=1001)


def test_track_state_machine(user, seeded):
    c, _u = user
    t = c.ok("POST", "/api/v1/tracks", json={"anime_id": seeded[0], "status": "wanted"})
    tid, version = t["id"], t["version"]

    c.err("PATCH", f"/api/v1/tracks/{tid}", code=1001, json={"version": version, "status": "bogus"})
    # wanted → watching 自动补 1 集并写 started_at
    up = c.ok("PATCH", f"/api/v1/tracks/{tid}", json={"version": version, "status": "watching"})
    assert up["watched_episodes"] == 1 and up["started_at"]
    assert up["version"] > version
    version = up["version"]

    # 只改进度，不动状态
    prog = c.ok("PATCH", f"/api/v1/tracks/{tid}", json={"version": version, "watched_episodes": 5})
    assert prog["status"] == "watching" and prog["watched_episodes"] == 5
    version = prog["version"]

    # watching → completed：总集数已知则集数置满，并写 finished_at/finished_quarter
    done = c.ok("PATCH", f"/api/v1/tracks/{tid}", json={"version": version, "status": "completed"})
    assert done["watched_episodes"] == 12
    assert done["finished_at"] and done["finished_quarter"]
    version = done["version"]

    # completed → watching（集数改小，清 finished 两字段）
    back = c.ok(
        "PATCH", f"/api/v1/tracks/{tid}", json={"version": version, "status": "watching", "watched_episodes": 3}
    )
    assert back["watched_episodes"] == 3
    assert back["finished_at"] is None and back["finished_quarter"] is None
    version = back["version"]

    # watching → dropped 记录 dropped_at，不动进度
    dropped = c.ok("PATCH", f"/api/v1/tracks/{tid}", json={"version": version, "status": "dropped"})
    assert dropped["dropped_at"] and dropped["watched_episodes"] == 3
    version = dropped["version"]

    # dropped → wanted 集数归 0
    revived = c.ok("PATCH", f"/api/v1/tracks/{tid}", json={"version": version, "status": "wanted"})
    assert revived["watched_episodes"] == 0 and revived["dropped_at"] is None
    version = revived["version"]

    # completed → wanted 非法（必须经「撤销看完」先回到在看）
    done = c.ok("PATCH", f"/api/v1/tracks/{tid}", json={"version": version, "status": "completed"})
    tid_done_version = done["version"]
    c.err("PATCH", f"/api/v1/tracks/{tid}", code=1003, json={"version": tid_done_version, "status": "wanted"})
    back = c.ok(
        "PATCH", f"/api/v1/tracks/{tid}", json={"version": tid_done_version, "status": "watching", "watched_episodes": 1}
    )
    version = back["version"]

    # 同态重复幂等
    same = c.ok("PATCH", f"/api/v1/tracks/{tid}", json={"version": version, "status": "wanted"})
    assert same["status"] == "wanted"


def test_track_wanted_to_completed_direct(user, seeded):
    """「想看」可一步标记「看完」（剧场版 / 补记已看过），并补齐开始与完成时间。"""
    c, _u = user
    t = c.ok("POST", "/api/v1/tracks", json={"anime_id": seeded[0], "status": "wanted"})
    assert t["watched_episodes"] == 0 and t["started_at"] is None

    done = c.ok("PATCH", f"/api/v1/tracks/{t['id']}", json={"version": t["version"], "status": "completed"})
    assert done["status"] == "completed"
    assert done["watched_episodes"] == 12, "总集数已知时置满"
    assert done["started_at"] and done["finished_at"] and done["finished_quarter"]
    assert done["dropped_at"] is None


def test_track_version_conflict(user, seeded):
    c, _u = user
    t = c.ok("POST", "/api/v1/tracks", json={"anime_id": seeded[0], "status": "watching", "watched_episodes": 1})
    c.ok("PATCH", f"/api/v1/tracks/{t['id']}", json={"version": t["version"], "watched_episodes": 2})
    # 用过期 version 再改 → 409 + 1003
    c.err("PATCH", f"/api/v1/tracks/{t['id']}", code=1003, http=409, json={"version": t["version"], "watched_episodes": 3})


def test_track_episode_bounds_on_patch(user, seeded):
    c, _u = user
    t = c.ok("POST", "/api/v1/tracks", json={"anime_id": seeded[0], "status": "watching", "watched_episodes": 1})
    c.err(
        "PATCH",
        f"/api/v1/tracks/{t['id']}",
        code=1005,
        json={"version": t["version"], "watched_episodes": 13},
    )
    c.err(
        "PATCH",
        f"/api/v1/tracks/{t['id']}",
        code=1001,
        json={"version": t["version"], "watched_episodes": 2.5},
    )
    # watching 改成 0 集 → 回落 wanted
    zero = c.ok(
        "PATCH", f"/api/v1/tracks/{t['id']}", json={"version": t["version"], "watched_episodes": 0}
    )
    assert zero["status"] == "wanted" and zero["started_at"] is None


def test_track_detail_and_delete(user, seeded):
    c, _u = user
    t = c.ok("POST", "/api/v1/tracks", json={"anime_id": seeded[0], "status": "watching", "watched_episodes": 2})
    detail = c.ok("GET", f"/api/v1/tracks/{t['id']}")
    assert detail["id"] == t["id"] and detail["anime"]["id"] == seeded[0]

    c.err("DELETE", f"/api/v1/tracks/{t['id']}?version=999", code=1003, http=409)
    assert c.ok("DELETE", f"/api/v1/tracks/{t['id']}?version={t['version']}")["deleted"] is True
    c.err("GET", f"/api/v1/tracks/{t['id']}", code=1002, http=404)


def test_completed_grouping(user, seeded):
    c, _u = user
    t = c.ok("POST", "/api/v1/tracks", json={"anime_id": seeded[0], "status": "watching", "watched_episodes": 1})
    c.ok("PATCH", f"/api/v1/tracks/{t['id']}", json={"version": t["version"], "status": "completed"})

    data = c.ok("GET", "/api/v1/tracks/completed")
    assert data["total"] == 1
    assert len(data["groups"]) == 1
    group = data["groups"][0]
    assert group["quarter"].endswith(("Q1", "Q2", "Q3", "Q4"))
    assert group["count"] == 1 and len(group["items"]) == 1
    assert set(data["time_unknown"]) >= {"count", "items"}
    assert data["time_unknown"]["count"] == 0

    # 年份过滤
    c.ok("GET", f"/api/v1/tracks/completed?year={group['quarter'][:4]}")


def test_stats_after_mixed_states(user, seeded):
    c, _u = user
    a = c.ok("POST", "/api/v1/tracks", json={"anime_id": seeded[0], "status": "watching", "watched_episodes": 4})
    c.ok("POST", "/api/v1/tracks", json={"anime_id": seeded[1], "status": "wanted"})
    done = c.ok("POST", "/api/v1/tracks", json={"anime_id": seeded[2], "status": "watching", "watched_episodes": 1})
    c.ok("PATCH", f"/api/v1/tracks/{done['id']}", json={"version": done["version"], "status": "completed"})
    drop = c.ok("POST", "/api/v1/tracks", json={"anime_id": seeded[3], "status": "watching", "watched_episodes": 1})
    c.ok("PATCH", f"/api/v1/tracks/{drop['id']}", json={"version": drop["version"], "status": "dropped"})

    stats = c.ok("GET", "/api/v1/me/stats")
    assert stats["total"] == 4, "total 应含四态"
    assert stats["watching"] == 1 and stats["wanted"] == 1
    assert stats["completed"] == 1 and stats["dropped"] == 1
    # 完成率分母 = completed + watching + wanted = 3，completed = 1
    assert abs(stats["completion_rate"] - 33.3) < 0.2, stats["completion_rate"]
    assert a["id"]
