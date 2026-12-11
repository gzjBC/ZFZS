"""接口测试公共装配：临时库 + ASGI 客户端。

原则：
1. 测试库建在系统临时目录，用例结束整个目录删掉，不碰 backend/star_dream.db；
2. 每个用例用唯一用户名，避免用例间互相污染；
3. 限流阈值放大，避免用例数超过「10 次/分钟」被拦。
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import sys
import tempfile
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = ROOT / "backend"
SUPPORT_DIR = Path(__file__).resolve().parent / "support"

for _p in (str(SUPPORT_DIR), str(BACKEND_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

TMP_DIR = Path(tempfile.mkdtemp(prefix="zf_api_test_"))
TEST_DB = TMP_DIR / "test.db"
os.environ["DB_PATH"] = str(TEST_DB)
os.environ["AI_ENABLED"] = "false"
# 第三方数据源强制关闭：测试只允许走 MockTransport，不能因为本地 .env 配了 token
# 就真的去请求上游（否则会出现「本机能上网就绿、不能上网就红」的假失败）。
os.environ["BANGUMI_ENABLED"] = "false"
os.environ["BANGUMI_TOKEN"] = ""
os.environ["BANGUMI_FULL_KEYWORDS"] = ""
os.environ["INTERNAL_TOKEN"] = "test-internal-token"
os.environ["REGISTER_RATE_LIMIT"] = "5000"
os.environ["LOGIN_RATE_LIMIT"] = "5000"
os.environ["LOG_LEVEL"] = "WARNING"

_init = sqlite3.connect(str(TEST_DB))
_init.executescript((BACKEND_DIR / "db" / "schema.sql").read_text(encoding="utf-8"))
_init.commit()
_init.close()

from asgi_driver import Response, call  # noqa: E402

from app.main import app  # noqa: E402

INTERNAL_HEADERS = {"X-Internal-Token": "test-internal-token"}


class Client:
    """带 Cookie 罐的测试客户端（真实走 ASGI：中间件、依赖、异常处理都生效）。"""

    def __init__(self) -> None:
        self.cookies: dict[str, str] = {}
        self.last: Response | None = None
        self.ip = "127.0.0.1"

    def request(self, method: str, path: str, **kwargs) -> Response:
        headers = dict(kwargs.pop("headers", None) or {})
        if "json" in kwargs:
            kwargs["json_body"] = kwargs.pop("json")
        if self.cookies:
            headers["cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
        resp = call(app, method, path, headers=headers, client=(self.ip, 51234), **kwargs)
        for key, val in resp.headers:
            if key.lower() != "set-cookie":
                continue
            name, _, rest = val.partition("=")
            value = rest.split(";")[0].strip().strip('"')
            if value:
                self.cookies[name.strip()] = value
            else:
                self.cookies.pop(name.strip(), None)
        self.last = resp
        return resp

    def get(self, path: str, **kw) -> Response:
        return self.request("GET", path, **kw)

    def post(self, path: str, **kw) -> Response:
        return self.request("POST", path, **kw)

    def patch(self, path: str, **kw) -> Response:
        return self.request("PATCH", path, **kw)

    def delete(self, path: str, **kw) -> Response:
        return self.request("DELETE", path, **kw)

    # --- 便捷断言 ---
    def ok(self, method: str, path: str, **kw) -> dict:
        resp = self.request(method, path, **kw)
        body = resp.json
        assert resp.status in (200, 201), f"{method} {path} HTTP {resp.status} body={resp.body[:300]}"
        assert body["code"] == 0, f"{method} {path} code={body['code']} message={body['message']}"
        return body["data"]

    def err(self, method: str, path: str, code: int, http: int | None = None, **kw) -> dict:
        resp = self.request(method, path, **kw)
        body = resp.json
        assert body is not None, f"{method} {path} 空响应体"
        assert set(body) == {"code", "message", "data"}, f"响应结构不符合统一格式: {body}"
        assert body["code"] == code, f"{method} {path} 期望 code={code}，实际 {body['code']}（{body['message']}）"
        if http is not None:
            assert resp.status == http, f"{method} {path} 期望 HTTP {http}，实际 {resp.status}"
        return body


def unique(prefix: str = "u") -> str:
    return f"{prefix}{uuid.uuid4().hex[:10]}"


def new_user(client: Client | None = None, *, prefix: str = "u") -> tuple[Client, dict]:
    """注册并登录一个新用户，返回 (client, user)。"""
    client = client or Client()
    name = unique(prefix)
    email = f"{name}@mail.com"
    password = "Passw0rd!"
    data = client.ok(
        "POST",
        "/api/v1/auth/register",
        json={"username": name, "password": password, "password_confirm": password, "email": email},
    )
    client.ok("POST", "/api/v1/auth/login", json={"username": name, "password": password})
    return client, {"id": data["user_id"], "username": name, "email": email, "password": password}


def create_anime(payload: dict) -> int:
    """用内部接口补录番剧（同时验证 API-32）。"""
    import json as _json

    body = _json.dumps({"anime": payload}, ensure_ascii=False).encode("utf-8")
    resp = call(
        app,
        "POST",
        "/api/v1/internal/animes/upsert",
        headers={**INTERNAL_HEADERS, "content-type": "application/json"},
        raw_body=body,
    )
    data = resp.json
    assert data["code"] == 0, f"补录番剧失败: {data}"
    return data["data"]["id"]


@pytest.fixture(scope="session")
def seeded() -> list[int]:
    """会话级示例番剧：覆盖不同季度 / 状态 / 形态 / 标签。"""
    specs = [
        {
            "title": "测试番·当季在播",
            "title_orig": "Test Airing",
            "status": "airing",
            "type": "tv",
            "broadcast_start_date": "2026-10-08",
            "broadcast_weekday": 4,
            "total_episodes": 12,
            "current_episodes": 9,
            "score": 8.6,
        },
        {
            "title": "测试番·已完结",
            "title_orig": "Test Finished",
            "status": "completed",
            "type": "tv",
            "broadcast_start_date": "2025-04-10",
            "total_episodes": 12,
            "current_episodes": 12,
            "score": 9.1,
        },
        {
            "title": "测试番·未放送",
            "title_orig": "Test Upcoming",
            "status": "upcoming",
            "type": "tv",
            "broadcast_start_date": "2027-01-09",
            "total_episodes": 13,
            "current_episodes": 0,
            "score": 0,
        },
        {
            "title": "测试剧场版",
            "title_orig": "Test Movie",
            "status": "completed",
            "type": "movie",
            "broadcast_start_date": "2024-11-01",
            "total_episodes": 1,
            "current_episodes": 1,
            "score": 8.0,
        },
        {
            "title": "测试番·长连载",
            "title_orig": "Test Ongoing",
            "status": "airing",
            "type": "tv",
            "broadcast_start_date": "2019-07-07",
            "total_episodes": None,
            "current_episodes": 200,
            "score": 9.3,
        },
    ]
    tags = [
        ["奇幻", "冒险"],
        ["奇幻", "日常"],
        ["科幻"],
        ["冒险"],
        ["热血", "奇幻"],
    ]
    ids = []
    for index, (spec, tag_list) in enumerate(zip(specs, tags), start=1):
        ids.append(
            _upsert_with_tags(spec, tag_list, f"ext-{index}")
        )
    return ids


def _upsert_with_tags(anime: dict, tags: list[str], external_id: str) -> int:
    import json as _json

    body = _json.dumps(
        {"anime": anime, "tags": tags, "external_ids": {"bangumi": external_id}},
        ensure_ascii=False,
    ).encode("utf-8")
    resp = call(
        app,
        "POST",
        "/api/v1/internal/animes/upsert",
        headers={**INTERNAL_HEADERS, "content-type": "application/json"},
        raw_body=body,
    )
    data = resp.json
    assert data["code"] == 0, f"补录番剧失败: {data}"
    return data["data"]["id"]


@pytest.fixture()
def client() -> Client:
    return Client()


def insert_notification(user_id: int, anime_id: int, episode_no: int = 1) -> int:
    """直接落库造提醒（第三方集数推进链路未接入，测试侧自建前置数据）。"""
    from datetime import datetime, timezone

    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    conn = sqlite3.connect(str(TEST_DB))
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        cur = conn.execute(
            """INSERT INTO notifications
               (user_id, anime_id, episode_no, is_read, read_at, created_at, updated_at)
               VALUES (?,?,?,0,NULL,?,?)""",
            (user_id, anime_id, episode_no, ts, ts),
        )
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


@pytest.fixture()
def user(client: Client) -> tuple[Client, dict]:
    return new_user(client)


def pytest_sessionfinish(session, exitstatus):  # noqa: ARG001
    """删掉临时库目录，保证不留测试数据。"""
    try:  # Windows 上连接池不释放会锁住 .db，先 dispose 再删
        from app.core.db import engine

        engine.dispose()
    except Exception:  # noqa: BLE001 - 清理阶段失败不应影响测试结论
        pass
    shutil.rmtree(TMP_DIR, ignore_errors=True)