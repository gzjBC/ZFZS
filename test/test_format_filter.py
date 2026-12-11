"""作品形态筛选（?format=tv,movie,ova）链路测试。

全量收录 2000 年至今后，库里 TV / 剧场版 / OVA 与短片混杂，
「全部番剧」需要按形态过滤，这里覆盖接口参数、并集语义、非法值与筛选项。
"""

from __future__ import annotations

from conftest import Client, create_anime


def _ova_id() -> int:
    """补录一部 OVA，保证库里三种形态都有数据。"""
    return create_anime(
        {
            "title": "测试番·OVA 短片",
            "title_orig": "Test OVA",
            "status": "completed",
            "type": "ova",
            "broadcast_start_date": "2025-08-01",
            "total_episodes": 2,
            "current_episodes": 2,
            "score": 7.5,
        }
    )


def test_format_filters_single_value(client: Client, seeded: list[int]):
    # 只看剧场版：结果里不应出现 TV 或 OVA
    _ova_id()
    data = client.ok("GET", "/api/v1/animes?format=movie&page_size=50")
    assert data["total"] >= 1
    assert {item["format"] for item in data["items"]} == {"movie"}


def test_format_filters_union(client: Client, seeded: list[int]):
    # 多选是并集：movie + ova 里不能混进 tv
    _ova_id()
    data = client.ok("GET", "/api/v1/animes?format=movie,ova&page_size=50")
    formats = {item["format"] for item in data["items"]}
    assert "tv" not in formats
    assert formats & {"movie", "ova"}


def test_format_filters_total_matches_subset(client: Client, seeded: list[int]):
    # 按形态筛选后 total 必须小于等于全量 total（说明条件真的生效）
    all_data = client.ok("GET", "/api/v1/animes?page_size=1")
    movie_data = client.ok("GET", "/api/v1/animes?format=movie&page_size=1")
    ova_data = client.ok("GET", "/api/v1/animes?format=ova&page_size=1")
    tv_data = client.ok("GET", "/api/v1/animes?format=tv&page_size=1")
    assert movie_data["total"] + ova_data["total"] + tv_data["total"] == all_data["total"]


def test_format_rejects_unknown_value(client: Client, seeded: list[int]):
    body = client.err("GET", "/api/v1/animes?format=tv,xx", code=1001, http=200)
    assert "形态" in body["message"]


def test_filters_expose_formats(client: Client, seeded: list[int]):
    _ova_id()
    data = client.ok("GET", "/api/v1/animes/filters")
    formats = {f["value"]: f for f in data["formats"]}
    assert set(formats) == {"tv", "movie", "ova"}
    assert formats["tv"]["label"] == "TV"
    assert formats["movie"]["label"] == "剧场版"
    assert formats["ova"]["label"] == "OVA/短片"
    assert formats["tv"]["count"] >= 3


def _dirty_tag_id() -> int:
    """造一部标签里混着地区 / 媒介 / 制作公司 / 年代的番（Bangumi 常见脏数据）。"""
    import json as _json

    from conftest import INTERNAL_HEADERS, app
    from asgi_driver import call

    body = _json.dumps(
        {
            "anime": {
                "title": "测试番·脏标签",
                "title_orig": "Dirty Tags",
                "status": "completed",
                "type": "tv",
                "broadcast_start_date": "2023-10-05",
                "total_episodes": 12,
                "current_episodes": 12,
            },
            "tags": ["欧美", "短片", "MAPPA", "2023年10月", "奇幻"],
        },
        ensure_ascii=False,
    ).encode("utf-8")
    resp = call(
        app,
        "POST",
        "/api/v1/internal/animes/upsert",
        headers={**INTERNAL_HEADERS, "content-type": "application/json"},
        raw_body=body,
    )
    assert resp.json["code"] == 0, resp.json
    return resp.json["data"]["id"]


def test_filters_only_keep_type_vocab(client: Client, seeded: list[int]):
    # 白名单之外的标签（地区 / 媒介 / 制作公司 / 年代）不能出现在「类型」筛选项里，
    # 否则 1.9 万部规模下筛选条会被上千个噪声 chip 撑爆。
    _dirty_tag_id()
    data = client.ok("GET", "/api/v1/animes/filters")
    names = {t["name"] for t in data["tags"]}
    for noise in ("欧美", "短片", "MAPPA", "2023年10月", "TV", "剧场版", "OVA"):
        assert noise not in names
    assert "奇幻" in names