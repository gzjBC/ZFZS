"""AI 口味画像推荐（`POST /ai/taste`）的离线验证。

沿用 test_ai_ready_api.py 的手法：不真连 DeepSeek，用假 HTTP 客户端把
「未开启 / 无追番记录 / 正常生成 / 缓存命中 / force / 模型输出不可解析兜底」
六条路径全跑一遍，证明接上 Key 之后不会翻车。
"""

from __future__ import annotations

import json

import httpx
import pytest

from asgi_driver import call
from conftest import INTERNAL_HEADERS, Client, app

from app.core.config import settings
from app.services import ai_client


@pytest.fixture()
def ai_on(monkeypatch):
    monkeypatch.setattr(settings, "ai_enabled", True)
    monkeypatch.setattr(settings, "deepseek_api_key", "sk-test-key")
    yield


def _fake_response(status: int, content: str = ""):
    class _Resp:
        status_code = status
        text = content

        def json(self):
            return {
                "choices": [{"message": {"content": content}}],
                "usage": {"prompt_tokens": 30, "completion_tokens": 60},
            }

        def raise_for_status(self):
            if self.status_code >= 400:
                raise httpx.HTTPError(f"bad status {self.status_code}")

    return _Resp()


def _patch_http(monkeypatch, handler) -> dict:
    calls = {"n": 0}

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def post(self, url, **kwargs):
            calls["n"] += 1
            return handler(calls["n"])

    monkeypatch.setattr(ai_client.httpx, "Client", FakeClient)
    return calls


def _anime(title: str, tags: list[str] | None = None, score: float = 8.5,
           status: str = "completed") -> int:
    """内部接口补录一部带标签的番，返回 id。"""
    payload: dict = {
        "anime": {
            "title": title,
            "status": status,
            "type": "tv",
            "total_episodes": 12,
            "current_episodes": 12,
            "score": score,
            "synopsis": f"{title} 的故事简介。",
        }
    }
    if tags:
        payload["tags"] = tags
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    resp = call(
        app,
        "POST",
        "/api/v1/internal/animes/upsert",
        headers={**INTERNAL_HEADERS, "content-type": "application/json"},
        raw_body=body,
    )
    assert resp.json["code"] == 0, resp.json
    return resp.json["data"]["id"]


def _reply(reasons: int = 2, summary: str = "你偏爱奇幻冒险，喜欢推进感强的故事。") -> str:
    return json.dumps(
        {"summary": summary, "reasons": [f"推荐语 {i + 1}" for i in range(reasons)]},
        ensure_ascii=False,
    )


# ---------------------------------------------------------------- 未开启 / 前置条件
def test_taste_disabled_returns_2100(client: Client, user):
    c, _u = user
    c.err("POST", "/api/v1/ai/taste", code=2100, http=200, json={})


def test_taste_without_tracks_returns_1001(client: Client, user, ai_on, monkeypatch):
    c, _u = user
    _anime("推荐测试·无追踪")
    calls = _patch_http(monkeypatch, lambda n: _fake_response(200, _reply()))
    c.err("POST", "/api/v1/ai/taste", code=1001, http=200, json={"limit": 2})
    assert calls["n"] == 0, "没有追番记录时不该调用上游"


# ---------------------------------------------------------------- 主流程
def test_taste_success_excludes_tracked(client: Client, user, ai_on, monkeypatch):
    c, _u = user
    watched = _anime("口味·奇幻冒险A", ["奇幻", "冒险"], score=9.0)
    _anime("口味·奇幻战斗B", ["奇幻", "战斗"], score=8.8)
    _anime("候选·奇幻治愈C", ["奇幻", "治愈"], score=9.3)
    _anime("候选·日常D", ["日常"], score=8.1)
    c.ok("POST", "/api/v1/tracks",
         json={"anime_id": watched, "status": "watching", "watched_episodes": 3})

    calls = _patch_http(monkeypatch, lambda n: _fake_response(200, _reply(2)))
    data = c.ok("POST", "/api/v1/ai/taste", json={"limit": 2})

    assert calls["n"] == 1
    assert data["summary"].startswith("你偏爱")
    assert len(data["items"]) == 2
    ids = [item["id"] for item in data["items"]]
    assert watched not in ids, "已经追过的番不能再被推荐"
    assert all(item["reason"] for item in data["items"])
    assert "奇幻" in data["top_tags"], "标签画像应捕捉到用户偏好的题材"
    assert data["profile"]["watching"] == 1


def test_taste_cache_then_force(client: Client, user, ai_on, monkeypatch):
    c, _u = user
    seed = _anime("缓存·种子", ["科幻"], score=8.5)
    _anime("缓存·候选", ["科幻"], score=9.0)
    c.ok("POST", "/api/v1/tracks",
         json={"anime_id": seed, "status": "watching", "watched_episodes": 1})

    calls = _patch_http(monkeypatch, lambda n: _fake_response(200, _reply(2)))

    first = c.ok("POST", "/api/v1/ai/taste", json={"limit": 2})
    assert first["cached"] is False

    second = c.ok("POST", "/api/v1/ai/taste", json={"limit": 2})
    assert second["cached"] is True, "同样输入应命中缓存"
    assert calls["n"] == 1, "缓存命中不应再打上游"

    forced = c.ok("POST", "/api/v1/ai/taste", json={"limit": 2, "force": True})
    assert forced["cached"] is False
    assert calls["n"] == 2, "force 应绕过缓存"


def test_taste_page_rotates_candidates(client: Client, user, ai_on, monkeypatch):
    """「换一批」要换番，而不是把同一批番的理由重写一遍。"""
    c, _u = user
    seed = _anime("轮换·种子", ["奇幻"], score=8.0)
    for i in range(6):
        _anime(f"轮换·候选{i}", ["奇幻"], score=9.0 - i * 0.1)
    c.ok("POST", "/api/v1/tracks",
         json={"anime_id": seed, "status": "watching", "watched_episodes": 1})

    _patch_http(monkeypatch, lambda n: _fake_response(200, _reply(2)))

    first = c.ok("POST", "/api/v1/ai/taste", json={"limit": 2, "force": True})
    second = c.ok("POST", "/api/v1/ai/taste", json={"limit": 2, "page": 2, "force": True})

    first_ids = [item["id"] for item in first["items"]]
    second_ids = [item["id"] for item in second["items"]]
    assert len(first_ids) == 2 and len(second_ids) == 2
    assert set(first_ids) != set(second_ids), "翻到下一批时应拿到不同的番剧"
    assert not (set(first_ids) & set(second_ids)), "相邻两批不应重复"


# ---------------------------------------------------------------- 降级
def test_taste_unparsable_falls_back_to_rule_summary(
    client: Client, user, ai_on, monkeypatch
):
    c, _u = user
    seed = _anime("兜底·种子", ["悬疑", "推理"], score=8.5)
    _anime("兜底·候选", ["悬疑"], score=9.0)
    c.ok("POST", "/api/v1/tracks",
         json={"anime_id": seed, "status": "watching", "watched_episodes": 1})

    _patch_http(monkeypatch, lambda n: _fake_response(200, "我觉得这些都挺好看的。"))
    data = c.ok("POST", "/api/v1/ai/taste", json={"limit": 2})

    assert data["summary"], "模型输出不可解析时也要有总结，页面不能空白"
    assert len(data["items"]) == 2
    assert all(item["reason"] for item in data["items"]), "兜底理由也不能为空"


def test_taste_upstream_5xx_returns_2000(client: Client, user, ai_on, monkeypatch):
    c, _u = user
    seed = _anime("异常·种子", ["日常"], score=8.0)
    _anime("异常·候选", ["日常"], score=8.2)
    c.ok("POST", "/api/v1/tracks",
         json={"anime_id": seed, "status": "watching", "watched_episodes": 1})

    calls = _patch_http(monkeypatch, lambda n: _fake_response(503))
    c.err("POST", "/api/v1/ai/taste", code=2000, http=200, json={"limit": 2})
    assert calls["n"] == 2, "503 应重试 1 次后放弃"