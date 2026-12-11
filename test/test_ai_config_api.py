"""用户自带模型 Key：配置读写、脱敏、加密落库、真实探活、以及「用自己的 Key 调通」全链路。

不联网：所有上游请求都被假 httpx.Client 截住，断言只看「发出去的地址/鉴权头/请求体」。
"""

from __future__ import annotations

import httpx
import pytest

from conftest import Client, create_anime, new_user

from app.core import crypto
from app.core.config import settings
from app.services import ai_client


# ------------------------------------------------------------------ 假上游
def _fake_response(status: int, content: str = "", *, body: dict | None = None):
    class _Resp:
        status_code = status

        def json(self):
            if body is not None:
                return body
            return {
                "model": "fake-model",
                "choices": [{"message": {"content": content}}],
                "usage": {"prompt_tokens": 3, "completion_tokens": 4},
            }

        def raise_for_status(self):
            if self.status_code >= 400:
                raise httpx.HTTPError(f"bad status {self.status_code}")

    return _Resp()


def _patch_http(monkeypatch, handler) -> dict:
    calls: dict = {"n": 0, "urls": [], "headers": [], "payloads": []}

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
            calls["headers"].append(kwargs.get("headers") or {})
            calls["payloads"].append(kwargs.get("json") or {})
            return handler(calls["n"])

    monkeypatch.setattr(ai_client.httpx, "Client", FakeClient)
    monkeypatch.setattr("app.services.ai_config.httpx.Client", FakeClient)
    return calls


@pytest.fixture()
def ai_off(monkeypatch):
    """确保全局 Key 关闭，只测「用户自己的配置」。"""
    monkeypatch.setattr(settings, "ai_enabled", False)
    monkeypatch.setattr(settings, "deepseek_api_key", "")


def _save(client: Client, **payload) -> dict:
    return client.ok("PUT", "/api/v1/me/ai-config", json=payload)


def _saved_row(user_id: int):
    from app.core.db import SessionLocal
    from app.models.entities import UserAiConfig

    db = SessionLocal()
    try:
        return db.get(UserAiConfig, user_id)
    finally:
        db.close()


# ------------------------------------------------------------------ 读配置
def test_overview_defaults(user, ai_off):
    c, _u = user
    data = c.ok("GET", "/api/v1/me/ai-config")
    ids = [p["id"] for p in data["providers"]]
    for pid in ("deepseek", "dashscope", "zhipu", "moonshot", "openai", "siliconflow", "ollama", "custom"):
        assert pid in ids, f"预设缺少 {pid}"
    assert data["config"]["has_key"] is False
    assert data["config"]["provider"] == "deepseek"
    assert data["active"]["enabled"] is False
    assert data["global_fallback"] is False


# ------------------------------------------------------------------ 保存与脱敏
def test_save_encrypts_and_masks_key(user, ai_off):
    c, u = user
    raw = "sk-test-1234567890abcdef"
    data = _save(c, provider="deepseek", base_url="https://api.deepseek.com", model="deepseek-chat", api_key=raw)

    cfg = data["config"]
    assert cfg["has_key"] is True
    assert cfg["key_masked"] == "sk-t****cdef"
    assert raw not in str(data), "接口响应不能出现明文 Key"

    row = _saved_row(u["id"])
    assert row is not None
    assert row.api_key_enc and row.api_key_enc != raw, "库里必须是密文"
    assert crypto.decrypt(row.api_key_enc) == raw, "密文要能还原出原 Key"


def test_save_without_key_keeps_previous(user, ai_off):
    c, u = user
    _save(c, provider="moonshot", base_url="https://api.moonshot.cn/v1", model="moonshot-v1-8k", api_key="sk-aaa111bbb222")
    data = _save(c, provider="moonshot", base_url="https://api.moonshot.cn/v1", model="moonshot-v1-32k")
    assert data["config"]["has_key"] is True, "不传 key 时应沿用旧 Key"
    assert data["config"]["model"] == "moonshot-v1-32k"


def test_clear_key(user, ai_off):
    c, _u = user
    _save(c, provider="deepseek", base_url="https://api.deepseek.com", model="deepseek-chat", api_key="sk-clearme123456")
    data = _save(c, provider="deepseek", base_url="https://api.deepseek.com", model="deepseek-chat", clear_key=True)
    assert data["config"]["has_key"] is False
    assert data["active"]["enabled"] is False


def test_preset_fills_base_and_model(user, ai_off):
    """只给 provider：base_url / model 用预设补齐（前端下拉选中即用）。"""
    c, _u = user
    data = _save(c, provider="zhipu", api_key="abc.def")
    assert data["config"]["base_url"] == "https://open.bigmodel.cn/api/paas/v4"
    assert data["config"]["model"] == "glm-4-flash"


def test_ollama_needs_no_key(user, ai_off):
    c, _u = user
    data = _save(c, provider="ollama")
    assert data["config"]["base_url"] == "http://127.0.0.1:11434/v1"
    assert data["active"]["enabled"] is True, "本地 Ollama 不需要 Key 也应视为可用"


# ------------------------------------------------------------------ 校验
def test_reject_unknown_provider(user, ai_off):
    c, _u = user
    c.err("PUT", "/api/v1/me/ai-config", code=1001, json={"provider": "no-such", "api_key": "x"})


def test_reject_bad_base_url(user, ai_off):
    c, _u = user
    c.err(
        "PUT",
        "/api/v1/me/ai-config",
        code=1001,
        json={"provider": "custom", "base_url": "api.example.com", "model": "m", "api_key": "k"},
    )


def test_reject_blank_model_on_custom(user, ai_off):
    c, _u = user
    c.err(
        "PUT",
        "/api/v1/me/ai-config",
        code=1001,
        json={"provider": "custom", "base_url": "https://x.example.com/v1", "model": "  ", "api_key": "k"},
    )


# ------------------------------------------------------------------ 用自己的 Key 真调通
def test_user_key_drives_ai_call(user, ai_off, monkeypatch):
    c, _u = user
    aid = create_anime(
        {"title": "自带Key测试番", "status": "completed", "type": "tv",
         "total_episodes": 12, "current_episodes": 12, "synopsis": "少年在雨夜捡到一只会说话的猫。"}
    )
    _save(
        c,
        provider="siliconflow",
        base_url="https://api.siliconflow.cn/v1",
        model="Qwen/Qwen2.5-7B-Instruct",
        api_key="sk-sf-myownkey0001",
    )
    calls = _patch_http(monkeypatch, lambda n: _fake_response(200, "一句话：雨夜遇猫。"))

    data = c.ok("POST", "/api/v1/ai/synopsis-summary", json={"anime_id": aid})
    assert data["summary"] == "一句话：雨夜遇猫。"
    assert data["model"] == "Qwen/Qwen2.5-7B-Instruct"
    assert calls["urls"][0] == "https://api.siliconflow.cn/v1/chat/completions"
    assert calls["headers"][0]["Authorization"] == "Bearer sk-sf-myownkey0001"
    assert calls["payloads"][0]["model"] == "Qwen/Qwen2.5-7B-Instruct"


def test_switch_model_bypasses_old_cache(user, ai_off, monkeypatch):
    """换模型后不该复用上一家模型的缓存结果。"""
    c, _u = user
    aid = create_anime(
        {"title": "换模型缓存测试", "status": "completed", "type": "tv",
         "total_episodes": 12, "current_episodes": 12, "synopsis": "宇宙渔夫钓起一颗星球。"}
    )
    _save(c, provider="deepseek", base_url="https://api.deepseek.com", model="deepseek-chat", api_key="sk-key-one-0001")
    calls = _patch_http(monkeypatch, lambda n: _fake_response(200, f"结果{n}"))
    first = c.ok("POST", "/api/v1/ai/synopsis-summary", json={"anime_id": aid})
    assert first["cached"] is False

    _save(c, provider="dashscope", base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
          model="qwen-plus", api_key="sk-key-two-0002")
    second = c.ok("POST", "/api/v1/ai/synopsis-summary", json={"anime_id": aid})
    assert second["cached"] is False, "换模型后必须重新调用"
    assert calls["n"] == 2


def test_no_config_still_2100(user, ai_off):
    c, _u = user
    aid = create_anime({"title": "无配置测试番", "status": "completed", "type": "tv",
                        "total_episodes": 12, "current_episodes": 12, "synopsis": "简介。"})
    body = c.err("POST", "/api/v1/ai/synopsis-summary", code=2100, http=200, json={"anime_id": aid})
    assert body["data"] == {"enabled": False}
    assert "API Key" in body["message"]


def test_global_key_used_as_fallback(user, monkeypatch):
    """老用户不填也能用：服务器全局 Key 作为兜底，source=global。"""
    monkeypatch.setattr(settings, "ai_enabled", True)
    monkeypatch.setattr(settings, "deepseek_api_key", "sk-global-fallback")
    monkeypatch.setattr(settings, "deepseek_base_url", "https://api.deepseek.com")
    monkeypatch.setattr(settings, "deepseek_model", "deepseek-chat")
    c, _u = user
    data = c.ok("GET", "/api/v1/me/ai-config")
    assert data["global_fallback"] is True
    assert data["active"]["enabled"] is True
    assert data["active"]["source"] == "global"


# ------------------------------------------------------------------ 探活
def test_probe_success(user, ai_off, monkeypatch):
    c, _u = user
    calls = _patch_http(monkeypatch, lambda n: _fake_response(200, "收到"))
    data = c.ok(
        "POST",
        "/api/v1/me/ai-config/test",
        json={"provider": "deepseek", "base_url": "https://api.deepseek.com", "model": "deepseek-chat", "api_key": "sk-probe-0001"},
    )
    assert data["ok"] is True
    assert data["reply"] == "收到"
    assert calls["n"] == 1
    assert "Ping" not in str(calls["payloads"][0]), "探活只发一条最小消息"


def test_probe_reports_bad_key(user, ai_off, monkeypatch):
    c, _u = user
    _patch_http(monkeypatch, lambda n: _fake_response(401, body={"error": {"message": "invalid api key"}}))
    data = c.ok(
        "POST",
        "/api/v1/me/ai-config/test",
        json={"provider": "deepseek", "base_url": "https://api.deepseek.com", "model": "deepseek-chat", "api_key": "sk-bad"},
    )
    assert data["ok"] is False
    assert "Key" in data["message"]


def test_probe_404_hints_v1(user, ai_off, monkeypatch):
    c, _u = user
    _patch_http(monkeypatch, lambda n: _fake_response(404))
    data = c.ok(
        "POST",
        "/api/v1/me/ai-config/test",
        json={"provider": "custom", "base_url": "https://my.gateway.com", "model": "m1", "api_key": "k"},
    )
    assert data["ok"] is False
    assert "/v1" in data["message"]


def test_probe_uses_saved_key_when_blank(user, ai_off, monkeypatch):
    """探活时 Key 留空也要能测（用已保存的那把）。"""
    c, _u = user
    _save(c, provider="deepseek", base_url="https://api.deepseek.com", model="deepseek-chat", api_key="sk-saved-9999")
    calls = _patch_http(monkeypatch, lambda n: _fake_response(200, "收到"))
    data = c.ok(
        "POST",
        "/api/v1/me/ai-config/test",
        json={"provider": "deepseek", "base_url": "https://api.deepseek.com", "model": "deepseek-chat"},
    )
    assert data["ok"] is True
    assert calls["headers"][0]["Authorization"] == "Bearer sk-saved-9999"


# ------------------------------------------------------------------ 隔离
def test_key_is_per_user():
    c1, _u1 = new_user(prefix="ai1")
    c2, _u2 = new_user(prefix="ai2")
    _save(c1, provider="deepseek", base_url="https://api.deepseek.com", model="deepseek-chat", api_key="sk-user-one")

    seen = c2.ok("GET", "/api/v1/me/ai-config")
    assert seen["config"]["has_key"] is False, "别人填的 Key 不能出现在我这里"
    assert seen["active"]["enabled"] is False