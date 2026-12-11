"""不依赖 socket 的同步 ASGI 驱动。

背景：本机 Winsock 损坏（`socket.socket()` 直接 `WinError 10038`），
`asyncio` 的 Proactor/Selector 两种 event loop 都建不起来，
于是 `uvicorn` 无法监听端口、`httpx.TestClient` 无法发请求。

本模块绕开网络栈：直接按 ASGI 协议调用 `app(scope, receive, send)`，
并用「手动推进协程」的同步 trampoline 取代事件循环。
同时把 Starlette 的 `run_in_threadpool` 打补丁成同步直调，
这样 `def` 形式的 endpoint 也不需要 anyio 线程池。

限制：被 patch 的路径不含真正的 IO 等待（本项目的 endpoint 都是同步 DB 调用），
一旦出现 `asyncio.sleep` / `TaskGroup` 会显式报错，而不是静默挂住。
"""

from __future__ import annotations

import sys
import types

# --- 步骤 1：注入 _overlapped 桩，让 asyncio / fastapi 能被 import -----------
try:  # 正常机器走这里
    import asyncio  # noqa: F401
except OSError:  # 本机 Winsock 损坏时走这里
    for _name in [m for m in list(sys.modules) if m == "asyncio" or m.startswith("asyncio.")]:
        del sys.modules[_name]
    _stub = types.ModuleType("_overlapped")
    _stub.__getattr__ = lambda name: type(name, (object,), {})
    sys.modules["_overlapped"] = _stub
    import asyncio  # noqa: F401


# --- 步骤 2：把线程池调用改成同步直调 ---------------------------------------
def _patch_threadpool() -> None:
    import contextlib

    async def _inline(func, *args, **kwargs):
        return func(*args, **kwargs)

    @contextlib.asynccontextmanager
    async def _inline_cm(cm):
        # 对应 fastapi.concurrency.contextmanager_in_threadpool：
        # yield 型依赖（如 get_db）的 __enter__/__exit__ 直接同步执行
        try:
            yield cm.__enter__()
        except BaseException:
            import sys as _sys

            exc_type, exc, tb = _sys.exc_info()
            if not cm.__exit__(exc_type, exc, tb):
                raise
        else:
            cm.__exit__(None, None, None)

    patch = {
        "run_in_threadpool": _inline,
        "contextmanager_in_threadpool": _inline_cm,
    }
    # FastAPI / Starlette 各模块在 import 时就绑定了名字，需要逐个替换
    for module in list(sys.modules.values()):
        namespace = getattr(module, "__dict__", None)
        if not namespace:
            continue
        for name, replacement in patch.items():
            if name in namespace:
                namespace[name] = replacement


_patch_threadpool()


# --- 步骤 3：同步 trampoline -------------------------------------------------
class DriverError(RuntimeError):
    pass


def drive(coro, _budget: int = 200000):
    """同步推进一个协程直到结束；只允许 yield 已经就绪的 Future。"""
    value = None
    steps = 0
    while True:
        steps += 1
        if steps > _budget:
            raise DriverError("协程推进超过步数上限，疑似存在真实 IO 等待")
        try:
            yielded = coro.send(value)
        except StopIteration as stop:
            return stop.value
        value = None
        if isinstance(yielded, asyncio.Future):
            if not yielded.done():
                if yielded.get_loop().is_closed():
                    raise DriverError("Future 绑定的 loop 已关闭，无法同步推进")
                yielded.set_result(None)
            continue
        if yielded is None:
            continue
        raise DriverError(f"协程 yield 了非 Future 对象：{type(yielded).__name__}")


class Response:
    def __init__(self, status: int, headers: list[tuple[str, str]], body: bytes):
        self.status = status
        self.headers = headers
        self.body = body

    def header(self, name: str) -> str | None:
        low = name.lower()
        for key, val in self.headers:
            if key.lower() == low:
                return val
        return None

    @property
    def json(self):
        import json

        if not self.body:
            return None
        return json.loads(self.body.decode("utf-8"))

    def __repr__(self) -> str:
        return f"<Response {self.status} {len(self.body)}B>"


def call(
    app,
    method: str,
    path: str,
    *,
    query: str = "",
    headers: dict[str, str] | None = None,
    json_body=None,
    raw_body: bytes | None = None,
    client: tuple[str, int] = ("127.0.0.1", 51234),
) -> Response:
    """对 ASGI app 发一次请求，返回收集到的响应。"""
    import json as _json
    from urllib.parse import quote

    # fastapi 可能在 patch 之后才被 import，因此每次调用前重新对齐一次（幂等）
    _patch_threadpool()

    body = raw_body
    req_headers: list[tuple[bytes, bytes]] = []
    for key, val in (headers or {}).items():
        req_headers.append((key.lower().encode("latin-1"), val.encode("latin-1")))
    if json_body is not None:
        body = _json.dumps(json_body, ensure_ascii=False).encode("utf-8")
        if not any(k == b"content-type" for k, _ in req_headers):
            req_headers.append((b"content-type", b"application/json"))
    if body is not None:
        req_headers.append((b"content-length", str(len(body)).encode()))

    if "?" in path:
        path, _, extra_query = path.partition("?")
        query = f"{extra_query}&{query}" if query else extra_query

    # ASGI 的 query_string 必须是 percent-encoded 的原始字节：
    # Starlette 用 latin-1 解码后交给 parse_qsl，中文若直接塞原文会变乱码
    query_string = quote(query, safe="=&/:,;@+%$-_.!~*'()[]").encode("ascii")

    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": method.upper(),
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("utf-8"),
        "query_string": query_string,
        "root_path": "",
        "headers": req_headers,
        "client": client,
        "server": ("127.0.0.1", 8000),
    }

    state = {"sent": False, "status": 0, "headers": [], "chunks": []}

    async def receive():
        if body is not None and not state["sent"]:
            state["sent"] = True
            return {"type": "http.request", "body": body, "more_body": False}
        return {"type": "http.disconnect"}

    async def send(message):
        if message["type"] == "http.response.start":
            state["status"] = message["status"]
            state["headers"] = [
                (k.decode("latin-1"), v.decode("latin-1")) for k, v in message.get("headers", [])
            ]
        elif message["type"] == "http.response.body":
            state["chunks"].append(message.get("body", b""))

    drive(app(scope, receive, send))
    return Response(state["status"], state["headers"], b"".join(state["chunks"]))