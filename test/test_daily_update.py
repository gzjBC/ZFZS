"""每日更新调度：时间解析、当天去重标记、跑批入口的基本契约。

上游在本套件里是关闭的（conftest 设 ``BANGUMI_ENABLED=false``），
所以 ``run_daily_update`` 走到 provider 时会返回 ``skipped=disabled``，不会真的联网。
"""

from __future__ import annotations

from datetime import time

import pytest

from db import daily_update as du
from db.daily_update import already_ran_today, mark_ran, run_daily_update
from app.services.maintenance import daily_target_time


def test_daily_target_time_parses_hhmm():
    assert daily_target_time("03:30") == time(3, 30)
    assert daily_target_time("23:05") == time(23, 5)
    assert daily_target_time("4:00") == time(4, 0)


@pytest.mark.parametrize("bad", ["", None, "4点", "25:00", "aa:bb", "04-00"])
def test_daily_target_time_falls_back_to_0400(bad):
    assert daily_target_time(bad) == time(4, 0)


def test_mark_and_check_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setattr(du, "MARK_DIR", tmp_path)
    monkeypatch.setattr(du, "MARK_FILE", tmp_path / "daily_update.date")

    assert already_ran_today("2026-12-11") is False
    mark_ran("2026-12-11")
    assert already_ran_today("2026-12-11") is True
    assert already_ran_today("2026-12-12") is False


def test_skips_when_already_ran_today(tmp_path, monkeypatch):
    monkeypatch.setattr(du, "MARK_DIR", tmp_path)
    monkeypatch.setattr(du, "MARK_FILE", tmp_path / "daily_update.date")

    from app.core.timeutil import local_today

    today = local_today().isoformat()
    mark_ran(today)

    stat = run_daily_update(quiet=True)
    assert stat["skipped"] == "today-done"
    assert "season_stat" not in stat  # 跳过时不应该再跑任何一段


def test_runs_and_marks_when_not_yet_done(tmp_path, monkeypatch):
    monkeypatch.setattr(du, "MARK_DIR", tmp_path)
    monkeypatch.setattr(du, "MARK_FILE", tmp_path / "daily_update.date")

    stat = run_daily_update(skip_covers=True, skip_hero_covers=True, quiet=True)
    assert stat["skipped"] is None
    # 上游关闭：季度补番走「未启用」分支，不抛异常也不算失败
    assert stat["season_stat"]["skipped"] == "disabled"
    assert stat["season_stat"]["fetched"] == 0
    assert "episode_stat" in stat

    from app.core.timeutil import local_today

    assert already_ran_today(local_today().isoformat()) is True


def test_force_ignores_today_mark(tmp_path, monkeypatch):
    monkeypatch.setattr(du, "MARK_DIR", tmp_path)
    monkeypatch.setattr(du, "MARK_FILE", tmp_path / "daily_update.date")

    from app.core.timeutil import local_today

    mark_ran(local_today().isoformat())
    stat = run_daily_update(force=True, skip_covers=True, skip_hero_covers=True, quiet=True)
    assert stat["skipped"] is None
    assert "season_stat" in stat