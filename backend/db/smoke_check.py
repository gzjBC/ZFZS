"""真实库冒烟自检：复制 star_dream.db 到临时文件，串一遍主流程，不动原库。

用途：验证「已建好的 real schema + 播种数据 + services 层」确实能跑通，
覆盖注册 → 登录 → 番剧库 → 追番增改删 → 集数推进生成提醒 → 提醒读写
→ 统计 → 已看完分页 → 日历 → 首页 → 发现 → 越权隔离。

运行：python db/smoke_check.py
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

# 本机 Winsock 异常时 import asyncio 会抛 WinError 10038（SQLAlchemy 间接依赖）。
# 仅在失败时打补丁，正常机器完全不触发。
try:  # pragma: no cover
    import asyncio  # noqa: F401
except OSError:  # pragma: no cover
    import types

    # 第一次 import 失败会在 sys.modules 留下半初始化的 asyncio，必须先清掉
    for _name in [m for m in list(sys.modules) if m == "asyncio" or m.startswith("asyncio.")]:
        del sys.modules[_name]
    _stub = types.ModuleType("_overlapped")
    _stub.__getattr__ = lambda name: type(name, (object,), {})
    sys.modules["_overlapped"] = _stub
    import asyncio  # noqa: F401

SOURCE_DB = BACKEND_DIR / "star_dream.db"
if not SOURCE_DB.exists():
    raise SystemExit(f"缺少 {SOURCE_DB}，请先执行 python db/init_db.py")

_TMP_DIR = Path(tempfile.mkdtemp(prefix="zf_smoke_"))
TARGET_DB = _TMP_DIR / "smoke.db"
shutil.copyfile(SOURCE_DB, TARGET_DB)
# 只复制主库文件即可（WAL 未落盘的内容在有 -wal 时一并带上）
for suffix in ("-wal", "-shm"):
    side = Path(str(SOURCE_DB) + suffix)
    if side.exists():
        shutil.copyfile(side, Path(str(TARGET_DB) + suffix))

os.environ["DB_PATH"] = str(TARGET_DB)
os.environ["AI_ENABLED"] = "false"

from app.core import errors  # noqa: E402
from app.core.db import session_scope  # noqa: E402
from app.schemas.requests import (  # noqa: E402
    LoginIn,
    RegisterIn,
    TrackCreateIn,
    TrackPatchIn,
)
from app.services import auth, calendar, catalog, discover, home, me, notifications, tracks  # noqa: E402

STEPS: list[str] = []


def step(name: str, detail="") -> None:
    STEPS.append(f"[ok] {name}{(' — ' + str(detail)) if detail else ''}")
    print(STEPS[-1])


def expect_error(fn, code: int, label: str) -> None:
    try:
        fn()
    except errors.AppError as exc:
        assert exc.code == code, f"{label}: 期望 {code}，实际 {exc.code}"
        step(label, f"code={exc.code} http={exc.http_status}")
        return
    raise AssertionError(f"{label}: 未抛出 AppError({code})")


def main() -> int:
    db = session_scope()
    try:
        # 1. 注册 + 登录
        reg = auth.register(
            db,
            RegisterIn(username="smoke_user", password="Passw0rd!", password_confirm="Passw0rd!", email="smoke@mail.com"),
        )
        step("注册", f"user_id={reg['user_id']}")
        expect_error(
            lambda: auth.register(
                db,
                RegisterIn(username="smoke_user", password="Passw0rd!", password_confirm="Passw0rd!", email="x@mail.com"),
            ),
            1102,
            "重复用户名被拒",
        )
        user = auth.login(db, LoginIn(username="smoke_user", password="Passw0rd!"))
        step("登录", f"user_id={user.id}")

        # 2. 番剧库
        listing = catalog.list_animes(db, page=1, page_size=5)
        assert listing["items"], "番剧库为空，请先 python db/seed_data.py"
        step("番剧列表", f"total={listing['total']}")
        seasons = catalog.seasons(db)
        step("季度列表", f"{len(seasons['items'])} 个季度，当前 {seasons['current']}")
        filters = catalog.filters(db)
        step("筛选项", f"tags={len(filters['tags'])}")
        first = listing["items"][0]
        detail = catalog.detail(db, first["id"], user.id)
        step("番剧详情", detail["title"])

        # 3. 追番：三种状态
        watching_anime = next((x for x in listing["items"] if x["total_episodes"]), first)
        t1 = tracks.add(db, user, TrackCreateIn(anime_id=watching_anime["id"], status="watching", watched_episodes=1))
        step("加追番(watching)", f"track_id={t1['id']} version={t1['version']}")

        wanted_anime = listing["items"][1]
        t2 = tracks.add(db, user, TrackCreateIn(anime_id=wanted_anime["id"], status="wanted"))
        step("加追番(wanted)", f"track_id={t2['id']}")

        done_anime = listing["items"][2]
        t3 = tracks.add(db, user, TrackCreateIn(anime_id=done_anime["id"], status="wanted"))
        # 新增只允许 wanted / watching，看完必须走状态迁移
        expect_error(
            lambda: tracks.add(db, user, TrackCreateIn(anime_id=done_anime["id"], status="completed")),
            1001,
            "新增不允许直接 completed",
        )
        t3b = tracks.update(db, user, t3["id"], TrackPatchIn(version=t3["version"], status="watching"))
        step("wanted→watching", f"watched={t3b['watched_episodes']} version={t3b['version']}")
        t3c = tracks.update(db, user, t3["id"], TrackPatchIn(version=t3b["version"], status="completed"))
        step("watching→completed", f"quarter={t3c['finished_quarter']} finished_at={t3c['finished_at']}")

        dup = tracks.add(db, user, TrackCreateIn(anime_id=watching_anime["id"], status="wanted"))
        assert dup["created"] is False, "重复追番应幂等返回 created=False"
        step("重复追番幂等", f"track_id={dup['id']}")

        # 4. 改进度（只改进度，不动状态）
        t1b = tracks.update(db, user, t1["id"], TrackPatchIn(version=t1["version"], watched_episodes=2))
        step("改进度", f"watched={t1b['watched_episodes']} version={t1b['version']}")
        expect_error(
            lambda: tracks.update(db, user, t1["id"], TrackPatchIn(version=t1["version"], watched_episodes=3)),
            1003,
            "旧 version 被拒",
        )

        # 5. 集数推进 → 生成提醒
        from app.models.entities import Anime
        from app.services import sync as sync_service

        target = db.get(Anime, watching_anime["id"])
        new_ep = (target.current_episodes or 0) + 3
        result = sync_service.apply_episode_update(db, target.id, new_ep)
        step("集数推进", f"至 {new_ep} 集，生成提醒 {result['notifications']} 条")

        # 6. 提醒读写
        unread = notifications.unread(db, user)
        step("未读数", f"{unread['unread']}（{unread['display']}）")
        items = notifications.list_items(db, user, page=1, page_size=10)
        assert items["items"], "应有提醒"
        notifications.mark_read(db, user, items["items"][0]["id"])
        notifications.mark_all_read(db, user)
        step("提醒已读", f"清零后 {notifications.unread(db, user)['unread']}")
        expect_error(lambda: notifications.mark_read(db, user, 999999), 1002, "提醒不存在→1002")

        # 7. 统计 / 已看完
        stats = me.stats(db, user)
        step("统计", f"total={stats['total']} rate={stats['completion_rate']}")
        done_page = tracks.completed(db, user, page=1, page_size=5)
        step("已看完分页", f"groups={len(done_page['groups'])} time_unknown={done_page['time_unknown']['count']}")

        # 8. 日历 / 首页 / 发现
        week = calendar.week(db, user)
        step("日历", f"{len(week['days'])} 天")
        dash = home.aggregate(db, user)
        step("首页", ",".join(k for k, v in dash.items() if v))
        discover_page = discover.page(db, user.id, limit=6)
        step("发现页", f"hot={len(discover_page['hot'])} new={len(discover_page['new'])}")

        # 9. 越权隔离
        from app.models.entities import User

        other = auth.register(
            db,
            RegisterIn(username="smoke_other", password="Passw0rd!", password_confirm="Passw0rd!", email="other@mail.com"),
        )
        other_user = db.get(User, other["user_id"])
        expect_error(lambda: tracks.get_one(db, other_user, t1["id"]), 1002, "跨用户读追番→1002(404)")
        expect_error(lambda: tracks.delete(db, other_user, t1["id"]), 1002, "跨用户删追番→1002(404)")

        # 10. 删除自己的追番
        deleted = tracks.delete(db, user, t2["id"], t2["version"])
        step("删除追番", deleted)
        expect_error(lambda: tracks.get_one(db, user, t2["id"]), 1002, "删除后不可见")

        print(f"\n共 {len(STEPS)} 步全部通过；临时库 {TARGET_DB}")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    try:
        code = main()
    finally:
        # 冒烟用的是临时副本，跑完删干净，不留测试数据
        try:  # Windows 上必须先释放连接池，否则文件仍被占用
            from app.core.db import engine

            engine.dispose()
        except Exception:  # noqa: BLE001 - 清理阶段失败不影响结论
            pass
        shutil.rmtree(_TMP_DIR, ignore_errors=True)
    sys.exit(code)