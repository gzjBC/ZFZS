"""本周追番日历（API-25）：数据源是 watching 追番 + animes.broadcast_weekday，不读提醒表。"""

from __future__ import annotations

from datetime import date, timedelta

from sqlalchemy.orm import Session

from app.core import errors
from app.core.timeutil import (
    date_str,
    local_today,
    parse_date,
    week_start_of,
    weekday_label,
)
from app.models.entities import User
from app.repositories import tracks as tracks_repo


def week(db: Session, user: User, week_start: str | None = None) -> dict:
    if week_start:
        monday = parse_date(week_start)
        if monday is None:
            raise errors.invalid("week_start 格式应为 YYYY-MM-DD")
        monday = week_start_of(monday)
    else:
        monday = week_start_of(local_today())

    days = [
        {
            "weekday": i,
            "label": weekday_label(i),
            "date": date_str(monday + timedelta(days=i - 1)),
            "items": [],
        }
        for i in range(1, 8)
    ]
    by_weekday = {d["weekday"]: d for d in days}
    unscheduled: list[dict] = []

    rows = tracks_repo.watching_with_anime(db, user.id)
    for track, anime in rows:
        item = {
            "id": track.id,
            "anime_id": anime.id,
            "anime_title": anime.title,
            "cover_url": anime.cover_url,
            "current_episodes": anime.current_episodes,
            "watched_episodes": track.watched_episodes,
        }
        weekday = anime.broadcast_weekday
        if weekday and 1 <= int(weekday) <= 7:
            by_weekday[int(weekday)]["items"].append(item)
        else:
            unscheduled.append(item)

    for day in days:
        day["items"].sort(key=lambda x: x["anime_title"])

    return {"week_start": date_str(monday), "days": days, "unscheduled": unscheduled}