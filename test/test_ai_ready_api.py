"""AI 三接口「除 Key 之外全部就绪」的离线验证。

本机无法真实调用 DeepSeek（Winsock 10038 + 无 Key），但可以用假 HTTP 客户端把
成功 / 限流 / 超时 / 空内容 / 不可解析 / 未启用 六条路径全部跑一遍，
证明接口层、缓存层、降级逻辑都是通的——真接 Key 时只需换环境变量。
"""

from __future__ import annotations

import httpx
import pytest

from conftest import Client, create_anime

from app.core.config import settings
from app.services import ai_client


@pytest.fixture()
def ai_on(monkeypatch):
    monkeypatch.setattr(settings, "ai_enabled", True)
    monkeypatch.setattr(settings, "deepseek_api_key", "sk-test-key")
    yield


def _fake_response(status: int, content: str = "", usage: dict | None = None):
    class _Resp:
        status_code = status
        text = content

        def json(self):
            return {
                "choices": [{"message": {"content": content}}],
                "usage": usage or {"prompt_tokens": 11, "completion_tokens": 22},
            }

        def raise_for_status(self):
            if self.status_code >= 400:
                raise httpx.HTTPError(f"bad status {self.status_code}")

    return _Resp()


def _patch_http(monkeypatch, handler) -> dict:
    """把 httpx.Client 换成假客户端，返回调用计数器。"""
    calls = {"n": 0, "urls": []}

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def post(self, url, **kwargs):
            calls["n"] += 1
            calls["urls"].append(url)
            return handler(calls["n"])

    monkeypatch.setattr(ai_client.httpx, "Client", FakeClient)
    return calls


def _seeded_anime_with_synopsis() -> int:
    return _upsert("AI 测试番·有简介", "近未来都市里，一名少女靠调频收音机寻找失散的哥哥。")


def _upsert(title: str, synopsis: str | None) -> int:
    import json

    from conftest import INTERNAL_HEADERS, app
    from asgi_driver import call

    payload = {"anime": {"title": title, "status": "completed", "type": "tv",
                         "total_episodes": 12, "current_episodes": 12, "score": 8.1}}
    if synopsis:
        payload["anime"]["synopsis"] = synopsis
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    resp = call(app, "POST", "/api/v1/internal/animes/upsert",
                headers={**INTERNAL_HEADERS, "content-type": "application/json"}, raw_body=body)
    return resp.json["data"]["id"]


# ------------------------------------------------------------------ 成功路径
def test_synopsis_summary_success_and_cache(client: Client, ai_on, monkeypatch):
    aid = _seeded_anime_with_synopsis()
    calls = _patch_http(monkeypatch, lambda n: _fake_response(200, "一句话：她靠电波找到了家人。"))

    data = client.ok("POST", "/api/v1/ai/synopsis-summary", json={"anime_id": aid})
    assert data["summary"] == "一句话：她靠电波找到了家人。"
    assert data["cached"] is False
    assert calls["n"] == 1
    assert calls["urls"][0].endswith("/chat/completions")

    again = client.ok("POST", "/api/v1/ai/synopsis-summary", json={"anime_id": aid})
    assert again["cached"] is True, "同输入应命中缓存、不再调上游"
    assert calls["n"] == 1, "缓存命中不应产生第二次请求"

    forced = client.ok("POST", "/api/v1/ai/synopsis-summary", json={"anime_id": aid, "force": True})
    assert forced["cached"] is False
    assert calls["n"] == 2, "force 应绕过缓存"


def test_recommend_reason_success(user, ai_on, monkeypatch):
    c, _u = user
    seed = create_anime({"title": "AI 测试番·种子", "status": "completed", "type": "tv",
                         "total_episodes": 12, "current_episodes": 12})
    target = create_anime({"title": "AI 测试番·候选", "status": "completed", "type": "tv",
                           "total_episodes": 12, "current_episodes": 12, "synopsis": "海上列车与失忆乘客。"})
    c.ok("POST", "/api/v1/tracks", json={"anime_id": seed, "status": "watching", "watched_episodes": 3})

    _patch_http(monkeypatch, lambda n: _fake_response(200, "都带点公路片的孤独感，你可能会喜欢。"))
    data = c.ok("POST", "/api/v1/ai/recommend-reason", json={"anime_id": target})
    assert data["reason"].startswith("都带点公路片")
    assert data["based_on"]["anime_id"] == seed, "未传 seed 时应回落到在看的第一部"


def test_chat_search_success(client: Client, ai_on, monkeypatch):
    _upsert("AI 测试番·奇幻公路", None)
    _patch_http(
        monkeypatch,
        lambda n: _fake_response(200, '{"q":"公路","tags":["奇幻"],"year_from":2020,"type":"tv"}'),
    )
    data = client.ok("POST", "/api/v1/ai/search", json={"query": "我想看奇幻的公路片"})
    assert data["fallback"] is False
    assert data["interpreted"]["tags"] == ["奇幻"]
    assert data["interpreted"]["year_from"] == 2020
    assert isinstance(data["items"], list)


# ------------------------------------------------------------------ 失败 / 降级
def test_upstream_429_retries_then_2001(client: Client, ai_on, monkeypatch):
    aid = _seeded_anime_with_synopsis()
    calls = _patch_http(monkeypatch, lambda n: _fake_response(429))
    body = client.err("POST", "/api/v1/ai/synopsis-summary", code=2001, http=200, json={"anime_id": aid})
    assert "繁忙" in body["message"]
    assert calls["n"] == 2, "429 应重试 1 次后放弃"


def test_upstream_5xx_retries_then_2000(client: Client, ai_on, monkeypatch):
    aid = _seeded_anime_with_synopsis()
    calls = _patch_http(monkeypatch, lambda n: _fake_response(503))
    client.err("POST", "/api/v1/ai/synopsis-summary", code=2000, http=200, json={"anime_id": aid})
    assert calls["n"] == 2


def test_timeout_returns_2002(client: Client, ai_on, monkeypatch):
    aid = _seeded_anime_with_synopsis()

    def handler(n):
        raise httpx.TimeoutException("read timeout")

    calls = _patch_http(monkeypatch, handler)
    client.err("POST", "/api/v1/ai/synopsis-summary", code=2002, http=200, json={"anime_id": aid})
    assert calls["n"] == 2, "超时也应重试 1 次"


def test_empty_content_returns_2000(client: Client, ai_on, monkeypatch):
    aid = _seeded_anime_with_synopsis()
    _patch_http(monkeypatch, lambda n: _fake_response(200, "   "))
    client.err("POST", "/api/v1/ai/synopsis-summary", code=2000, http=200, json={"anime_id": aid})


def test_unparsable_json_falls_back(client: Client, ai_on, monkeypatch):
    _patch_http(monkeypatch, lambda n: _fake_response(200, "抱歉，我没听懂你的意思。"))
    body = client.err("POST", "/api/v1/ai/search", code=2003, http=200, json={"query": "随便来点"})
    assert body["data"]["fallback"] is True, "模型输出不可解析时应退回普通搜索"
    assert body["data"]["items"] == []


def test_disabled_returns_2100(client: Client):
    aid = _seeded_anime_with_synopsis()
    client.err("POST", "/api/v1/ai/synopsis-summary", code=2100, http=200, json={"anime_id": aid})


def test_missing_anime_synopsis(client: Client, ai_on, monkeypatch):
    aid = _upsert("AI 测试番·无简介", None)
    _patch_http(monkeypatch, lambda n: _fake_response(200, "不该被调用"))
    client.err("POST", "/api/v1/ai/synopsis-summary", code=2000, http=200, json={"anime_id": aid})