"""时间与季度工具。

约定（见 数据库设计.md §6）：
- 时间戳统一 ISO 8601 UTC：``2026-12-08T07:00:00Z``
- 纯日期统一 ``YYYY-MM-DD``
- 季度统一 ``YYYYQn``；展示文案 ``2026 年 10-12 月``
- 业务日期（季度归属、本周）按北京时间（默认 UTC+8）推导
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone

from app.core.config import settings

QUARTER_RE = re.compile(r"^(\d{4})Q([1-4])$")

_QUARTER_MONTHS = {1: (1, 3), 2: (4, 6), 3: (7, 9), 4: (10, 12)}
_WEEKDAY_LABELS = {1: "周一", 2: "周二", 3: "周三", 4: "周四", 5: "周五", 6: "周六", 7: "周日"}
_QUARTER_TEXT = {1: "1-3 月", 2: "4-6 月", 3: "7-9 月", 4: "10-12 月"}


def tz() -> timezone:
    return timezone(timedelta(hours=settings.timezone_offset_hours))


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def now_iso() -> str:
    """当前 UTC 时间戳，秒级精度。"""
    return to_iso(utc_now())


def to_iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(value: str) -> datetime | None:
    if not value:
        return None
    text = value.strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def local_today() -> date:
    return utc_now().astimezone(tz()).date()


def local_now() -> datetime:
    """业务时区（默认北京时间）的当前时刻，用于「每天几点跑一次」这类调度判断。"""
    return utc_now().astimezone(tz())


def date_str(d: date) -> str:
    return d.strftime("%Y-%m-%d")


def parse_date(value: str) -> date | None:
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except (ValueError, TypeError):
        return None


# ---------------- 季度 ----------------
def quarter_of(d: date) -> str:
    return f"{d.year}Q{(d.month - 1) // 3 + 1}"


def current_quarter() -> str:
    if settings.current_season_override:
        return settings.current_season_override
    return quarter_of(local_today())


def is_valid_quarter(value: str) -> bool:
    return bool(value and QUARTER_RE.match(value))


def quarter_start(q: str) -> date:
    m = QUARTER_RE.match(q or "")
    if not m:
        raise ValueError(f"非法季度: {q}")
    year, qn = int(m.group(1)), int(m.group(2))
    return date(year, _QUARTER_MONTHS[qn][0], 1)


def quarter_end(q: str) -> date:
    m = QUARTER_RE.match(q or "")
    if not m:
        raise ValueError(f"非法季度: {q}")
    year, qn = int(m.group(1)), int(m.group(2))
    last_month = _QUARTER_MONTHS[qn][1]
    if last_month == 12:
        nxt = date(year + 1, 1, 1)
    else:
        nxt = date(year, last_month + 1, 1)
    return nxt - timedelta(days=1)


def quarter_label(q: str) -> str:
    m = QUARTER_RE.match(q or "")
    if not m:
        return q or ""
    return f"{m.group(1)} 年 {_QUARTER_TEXT[int(m.group(2))]}"


def quarter_of_date(value: str | None) -> str | None:
    """把 ISO 时间戳或日期换成其所属季度（按北京时间）。"""
    if not value:
        return None
    dt = parse_iso(value)
    if dt is None:
        d = parse_date(value)
        return quarter_of(d) if d else None
    return quarter_of(dt.astimezone(tz()).date())


# ---------------- 周 ----------------
def week_start_of(d: date) -> date:
    """返回 d 所在周的周一。"""
    return d - timedelta(days=d.isoweekday() - 1)


def weekday_label(weekday: int) -> str:
    return _WEEKDAY_LABELS.get(weekday, "")