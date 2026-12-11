"""标题匹配打分单测（纯函数，不联网）。

用例数据取自真实搜索「葬送的芙莉莲」的返回：第 1 条是正传，第 2、4、6 条是外传和同人，
上游按热度排序时正传未必靠前，所以必须靠打分区分。
"""

from __future__ import annotations

from app.services.title_match import (
    fallback_keywords,
    normalize,
    pick_best,
    score_candidate,
    similarity,
    year_of,
)

FRIEREN_CANDIDATES = [
    {"external_ids": {"bangumi": "400602"}, "title": "葬送的芙莉莲", "type": "tv", "broadcast_start_date": "2023-09-29"},
    {"external_ids": {"bangumi": "459283"}, "title": "葬送的芙莉莲 ～●●的魔法～", "type": "tv", "broadcast_start_date": "2026-01-01"},
    {"external_ids": {"bangumi": "515759"}, "title": "葬送的芙莉莲 第二季", "type": "tv", "broadcast_start_date": "2026-01-01"},
    {"external_ids": {"bangumi": "532841"}, "title": "菲伦 X 休塔尔克（葬送的芙莉莲同人动画）", "type": "tv", "broadcast_start_date": "2025-07-01"},
]


def test_normalize_strips_punct_and_case():
    assert normalize("葬送的芙莉莲（第一季）") == "葬送的芙莉莲第一季"
    assert normalize("TV 动画!!") == "tv动画"
    assert normalize("") == ""


def test_similarity_levels():
    assert similarity("葬送的芙莉莲", "葬送的芙莉莲") == 1.0
    assert similarity("芙莉莲", "葬送的芙莉莲") == 0.9, "子串应给高分但不等于全等"
    assert similarity("进击的巨人", "鬼灭之刃") < 0.5


def test_year_of():
    assert year_of("2023-09-29") == 2023
    assert year_of("") is None
    assert year_of(None) is None


def test_score_penalizes_type_mismatch():
    score, notes = score_candidate(
        "你的名字。", {"name_cn": "你的名字。", "type": "tv"}, query_type="movie"
    )
    assert score < 1.0 and any("类型不同" in n for n in notes)


def test_score_penalizes_year_gap():
    score, notes = score_candidate(
        "葬送的芙莉莲",
        {"title": "葬送的芙莉莲", "broadcast_start_date": "2026-01-01"},
        query_year=2023,
    )
    assert score < 1.0 and any("年份差" in n for n in notes)


def test_pick_best_prefers_main_series_over_spinoff():
    best, score, _notes = pick_best(
        "葬送的芙莉莲", FRIEREN_CANDIDATES, query_type="tv", query_year=2023
    )
    assert best is not None
    assert best["external_ids"]["bangumi"] == "400602", f"应选正传，实际 {best}"
    assert score >= 0.85, "正传分数要够写入阈值"


def test_pick_best_returns_none_for_empty():
    best, score, _ = pick_best("葬送的芙莉莲", [])
    assert best is None and score == 0.0


def test_fallback_keywords_progressive():
    # 整标题原样重搜没意义，只产出「退化后」的备选词
    assert fallback_keywords("进击的巨人 最终季 完结篇") == ["进击的巨人"]
    assert fallback_keywords("葬送的芙莉莲（第一季）") == ["葬送的芙莉莲"]
    assert fallback_keywords("孤独摇滚！") == []