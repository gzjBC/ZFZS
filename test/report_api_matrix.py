"""33 条接口逐条连通性矩阵（可重复运行，跑完自动删临时库）。

用法：
    set PYTHONPATH=backend;test;test/support
    python test/report_api_matrix.py

输出：控制台 markdown 表 + test/接口连通报告.md
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
for _p in (str(HERE), str(HERE / "support")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import conftest as C  # noqa: E402

ROWS: list[dict] = []
cli = C.Client()


def rec(no: str, api: str, method: str, path: str, expect: int = 0, note: str = "", **kw):
    resp = cli.request(method, path, **kw)
    body = resp.json or {}
    code = body.get("code")
    ROWS.append(
        {
            "no": no,
            "api": api,
            "method": method,
            "path": path,
            "expect": expect,
            "http": resp.status,
            "code": code,
            "ok": code == expect,
            "note": note,
        }
    )
    return body.get("data")


def rec_internal(no: str, api: str, method: str, path: str, payload: dict | None = None, expect: int = 0):
    import json as _json

    raw = _json.dumps(payload or {}, ensure_ascii=False).encode("utf-8")
    resp = C.call(
        C.app,
        method,
        path,
        headers={**C.INTERNAL_HEADERS, "content-type": "application/json"},
        raw_body=raw,
    )
    body = resp.json or {}
    ROWS.append(
        {
            "no": no,
            "api": api,
            "method": method,
            "path": path,
            "expect": expect,
            "http": resp.status,
            "code": body.get("code"),
            "ok": body.get("code") == expect,
            "note": "内部令牌",
        }
    )
    return body.get("data")


def main() -> int:
    # ---- 前置数据：2 部番剧 + 1 个用户 ----
    a_air = C.create_anime(
        {
            "title": "矩阵番·在播",
            "status": "airing",
            "type": "tv",
            "broadcast_start_date": "2026-10-08",
            "broadcast_weekday": 4,
            "total_episodes": 12,
            "current_episodes": 9,
            "score": 8.6,
        }
    )
    a_done = C.create_anime(
        {
            "title": "矩阵番·完结",
            "status": "completed",
            "type": "tv",
            "broadcast_start_date": "2025-04-10",
            "total_episodes": 12,
            "current_episodes": 12,
            "score": 9.0,
        }
    )

    name = C.unique("mx")
    pwd = "Passw0rd!"
    rec("01", "注册", "POST", "/api/v1/auth/register",
        json={"username": name, "password": pwd, "password_confirm": pwd, "email": f"{name}@mail.com"})
    rec("02", "登录", "POST", "/api/v1/auth/login", json={"username": name, "password": pwd})
    me = rec("04", "当前用户与概览", "GET", "/api/v1/me")
    uid = me["user"]["id"] if me else None

    # 追番：一条 watching（供 18/19）、一条 wanted（供 20 删除）
    t1 = rec("15", "加入追番", "POST", "/api/v1/tracks",
             json={"anime_id": a_air, "status": "watching", "watched_episodes": 2})
    t2 = rec("15b", "加入追番（第二条）", "POST", "/api/v1/tracks",
             json={"anime_id": a_done, "status": "wanted"})

    rec("07", "读取设置", "GET", "/api/v1/me/settings")
    rec("08", "更新设置", "PATCH", "/api/v1/me/settings", json={"notify_enabled": True})
    rec("09", "个人统计", "GET", "/api/v1/me/stats")
    rec("11", "可选季度列表", "GET", "/api/v1/animes/seasons")
    rec("10", "新番页（按季度）", "GET", "/api/v1/animes/season?year=2026&quarter=4")
    rec("14", "筛选项字典", "GET", "/api/v1/animes/filters")
    rec("12", "全部番剧", "GET", "/api/v1/animes?page=1&page_size=10")
    rec("13", "番剧详情", "GET", f"/api/v1/animes/{a_air}")
    rec("16", "我的追番", "GET", "/api/v1/tracks?status=all")
    rec("17", "已看完（按季度）", "GET", "/api/v1/tracks/completed")
    rec("18", "单条追番记录", "GET", f"/api/v1/tracks/{t1['id']}")
    rec("19", "更新追番", "PATCH", f"/api/v1/tracks/{t1['id']}",
        json={"watched_episodes": 3, "version": t1["version"]})

    # 造一条提醒，验证 21/22/23/24
    C.insert_notification(uid, a_air, 9)
    C.insert_notification(uid, a_air, 10)
    rec("21", "提醒列表", "GET", "/api/v1/notifications")
    rec("22", "未读数", "GET", "/api/v1/notifications/unread-count")
    nid = (cli.ok("GET", "/api/v1/notifications"))["items"][0]["id"]
    rec("23", "单条已读", "PATCH", f"/api/v1/notifications/{nid}/read")
    rec("24", "全部已读", "POST", "/api/v1/notifications/read-all")

    rec("25", "本周追番日历", "GET", "/api/v1/calendar")
    rec("26", "发现页", "GET", "/api/v1/discover")
    rec("27", "首页聚合", "GET", "/api/v1/home")

    rec("28", "AI 简介摘要", "POST", "/api/v1/ai/synopsis-summary",
        expect=2100, note="AI 默认关闭，按设计返 2100", json={"anime_id": a_air})
    rec("29", "AI 推荐理由", "POST", "/api/v1/ai/recommend-reason",
        expect=2100, note="AI 默认关闭", json={"anime_id": a_air})
    rec("30", "AI 对话式找番", "POST", "/api/v1/ai/search",
        expect=2100, note="AI 默认关闭", json={"query": "想找一部奇幻番"})

    rec("31", "健康检查", "GET", "/api/v1/health")
    rec_internal("32", "人工补录番剧", "POST", "/api/v1/internal/animes/upsert",
                 {"anime": {"title": "矩阵番·补录校验", "status": "completed", "type": "tv",
                            "total_episodes": 1, "current_episodes": 1}})
    rec_internal("33", "手动触发同步", "POST", "/api/v1/internal/sync/run")

    rec("05", "修改密码", "PATCH", "/api/v1/me/password",
        json={"current_password": pwd, "new_password": "NewPassw0rd!", "new_password_confirm": "NewPassw0rd!"})
    rec("06", "修改邮箱", "PATCH", "/api/v1/me/email",
        json={"current_password": "NewPassw0rd!", "email": f"{C.unique('mx2')}@mail.com"})
    rec("20", "永久删除追番", "DELETE", f"/api/v1/tracks/{t2['id']}?version={t2['version']}")
    rec("03", "退出登录", "POST", "/api/v1/auth/logout")

    # ---- 输出 ----
    lines = [
        "# 接口连通性报告",
        "",
        "| # | 接口 | 方法 | 路径 | HTTP | code | 预期 code | 结果 | 备注 |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for r in ROWS:
        mark = "通" if r["ok"] else "**不通**"
        lines.append(
            f"| {r['no']} | {r['api']} | {r['method']} | `{r['path']}` | {r['http']} | "
            f"{r['code']} | {r['expect']} | {mark} | {r['note']} |"
        )
    total = len(ROWS)
    passed = sum(1 for r in ROWS if r["ok"])
    lines += ["", f"合计：**{passed}/{total}** 条与接口文档一致。", ""]

    report = "\n".join(lines)
    (HERE / "接口连通报告.md").write_text(report, encoding="utf-8")
    print(report)

    # 清理：临时库整个删掉
    try:
        from app.core.db import engine

        engine.dispose()  # Windows 上不释放连接池会锁住 .db
    except Exception:  # noqa: BLE001
        pass
    shutil.rmtree(C.TMP_DIR, ignore_errors=True)
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())