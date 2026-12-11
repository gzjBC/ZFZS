"""Bangumi 数据源适配器（API v0）。

设计取舍
--------
- 只依赖两个最稳定的公开接口：``GET /v0/subjects/{id}`` 与
  ``GET /v0/subjects/{id}/episodes``；不做全站爬取。
- 同步目标不是「发现新番」，而是**更新库里已有番剧的集数与元信息**：
  因此先取库中「放送中 / 未放送 / 待确认」且有 bangumi 映射的番剧，逐个拉取。
- 已播集数不由 subject 直接给出，按 episodes 里 ``airdate <= 今天`` 的条数计算。
- 字段读取一律防御式：上游改名不会崩，只会少更新一个字段。

字段来源：Bangumi API v0 官方文档（api.bgm.tv）。若上游改字段名，
改 ``_SUBJECT_KEYS`` / ``_parse_episode_date`` 即可，业务层不受影响。
"""

from __future__ import annotations

import logging
from time import sleep
from datetime import date, timedelta
from typing import Any, Iterable, Mapping

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.timeutil import local_today
from app.models.entities import Anime, AnimeExternalId
from app.providers.base import ProviderError, ProviderUnavailable

logger = logging.getLogger("app.providers.bangumi")

SYNCABLE_STATUS = ("airing", "upcoming", "stalled")

_PLATFORM_TO_TYPE = {
    "tv": "tv",
    "web": "tv",
    "ova": "ova",
    "剧场版": "movie",
    "movie": "movie",
    "动画电影": "movie",
}


def is_available() -> bool:
    return bool(settings.bangumi_enabled and settings.bangumi_token)


# --------------------------------------------------------------------------- HTTP
def _client(transport: httpx.BaseTransport | None = None) -> httpx.Client:
    headers = {
        "Authorization": f"Bearer {settings.bangumi_token}",
        "User-Agent": settings.bangumi_user_agent,
        "Accept": "application/json",
    }
    kwargs: dict[str, Any] = {
        "base_url": settings.bangumi_base_url.rstrip("/"),
        "headers": headers,
        "timeout": settings.bangumi_timeout,
    }
    # 测试注入的假传输层优先：它不经过网络，也不该被代理包一层。
    # httpx 中 proxy 与 transport 不能同时给，故用分支而不是并列传参。
    if transport is not None:
        kwargs["transport"] = transport
    elif settings.bangumi_proxy:
        kwargs["proxy"] = settings.bangumi_proxy
    return httpx.Client(**kwargs)


def _get_json(client: httpx.Client, path: str) -> dict[str, Any]:
    try:
        resp = client.get(path)
    except httpx.HTTPError as exc:  # 超时 / 连接失败
        raise ProviderError(f"请求 {path} 失败：{exc}") from exc

    return _read_json(resp, path)


def _post_json(client: httpx.Client, path: str, payload: dict[str, Any]) -> dict[str, Any]:
    try:
        resp = client.post(path, json=payload)
    except httpx.HTTPError as exc:
        raise ProviderError(f"请求 {path} 失败：{exc}") from exc

    return _read_json(resp, path)


def _read_json(resp: httpx.Response, path: str) -> dict[str, Any]:
    if resp.status_code in (401, 403):
        raise ProviderError(f"鉴权失败（HTTP {resp.status_code}），请检查 BANGUMI_TOKEN")
    if resp.status_code == 404:
        raise ProviderError(f"资源不存在：{path}")
    if resp.status_code >= 400:
        raise ProviderError(f"{path} 返回 HTTP {resp.status_code}")
    try:
        body = resp.json()
    except ValueError as exc:
        raise ProviderError(f"{path} 返回的不是 JSON") from exc
    if not isinstance(body, dict):
        raise ProviderError(f"{path} 返回结构异常")
    return body


EPISODES_PAGE_SIZE = 100
_MAX_EPISODE_PAGES = 20  # 防御：单部番最多翻 20 页（2000 集），避免上游分页异常时死循环


def fetch_episodes(client: httpx.Client, external_id: str) -> dict[str, Any]:
    """拉全一部番的「本篇」剧集，跨页合并成 ``{"data": [...]}``。

    端点必须是 ``GET /v0/episodes?subject_id=...``；
    ``GET /v0/subjects/{id}/episodes`` **不存在**，上游返回 404（真实联调踩到过）。
    ``type=0`` 只取本篇，排除 SP / OP / ED，否则已播集数会虚高。
    """
    items: list[Any] = []
    offset = 0
    for _ in range(_MAX_EPISODE_PAGES):
        body = _get_json(
            client,
            f"/v0/episodes?subject_id={external_id}"
            f"&type=0&limit={EPISODES_PAGE_SIZE}&offset={offset}",
        )
        page = body.get("data")
        if not isinstance(page, list) or not page:
            break
        items.extend(page)
        offset += len(page)
        total = body.get("total")
        if isinstance(total, int) and offset >= total:
            break
        if len(page) < EPISODES_PAGE_SIZE:
            break
    return {"data": items}


# --------------------------------------------------------------------------- 解析
def _pick(data: Mapping[str, Any], *keys: str) -> Any:
    """按候选键顺序取第一个非空值（兼容上游字段改名）。"""
    for key in keys:
        if key in data and data[key] not in (None, "", [], {}):
            return data[key]
    return None


def _positive_int(value: Any) -> int | None:
    """转成正整数；0 / 空 / 非数字一律 None（0 表示「集数未定」，不能当分母）。"""
    try:
        num = int(value)
    except (TypeError, ValueError):
        return None
    return num if num > 0 else None


def _map_type(platform: Any) -> str | None:
    if not platform:
        return None
    return _PLATFORM_TO_TYPE.get(str(platform).strip().lower())


def _parse_episode_date(ep: Mapping[str, Any]) -> str | None:
    """取单集日期：优先 airdate，其次 air_date / date；空串视为未定档。"""
    raw = _pick(ep, "airdate", "air_date", "date")
    if not raw:
        return None
    text = str(raw).strip()[:10]
    return text if len(text) == 10 and text[4] == "-" else None


def aired_count(episodes_payload: Mapping[str, Any], today: date | None = None) -> int:
    """已播集数 = airdate 不晚于今天的条数；未定档（空 airdate）不计。"""
    today_str = (today or local_today()).isoformat()
    items = episodes_payload.get("data")
    if not isinstance(items, list):
        return 0
    count = 0
    for ep in items:
        if not isinstance(ep, Mapping):
            continue
        day = _parse_episode_date(ep)
        if day and day <= today_str:
            count += 1
    return count


def _infer_status(start_date: str | None, total: int | None, aired: int | None, today: date) -> str | None:
    """仅在信息足够时给状态，信息不足返回 None（不覆盖库里的值）。"""
    if start_date:
        try:
            start = date.fromisoformat(start_date[:10])
        except ValueError:
            start = None
        if start and start > today:
            return "upcoming"
    if total and aired is not None and aired >= total:
        return "completed"
    if start_date:
        return "airing"
    return None


def parse_subject(
    raw: Mapping[str, Any],
    *,
    aired: int | None = None,
    today: date | None = None,
) -> dict[str, Any] | None:
    """把 Bangumi subject 转成 upsert_anime 能吃的行；缺 id 时返回 None。"""
    subject_id = _pick(raw, "id", "subject_id")
    if subject_id in (None, ""):
        return None

    name = _pick(raw, "name", "name_orig")
    name_cn = _pick(raw, "name_cn", "name_cn_short")
    title = name_cn or name
    if not title:
        return None

    images = raw.get("images") if isinstance(raw.get("images"), Mapping) else {}
    rating = raw.get("rating") if isinstance(raw.get("rating"), Mapping) else {}
    # eps = 本篇集数；total_episodes 含 SP / OP / ED（真实联调里 400602 给出 36 而本篇是 28）。
    # 分母必须和 aired_count（只数 type=0 本篇）对齐，所以 eps 优先。
    total = (
        _positive_int(_pick(raw, "eps"))
        or _positive_int(_pick(raw, "total_episodes"))
        or _positive_int(_pick(raw, "episodes"))
    )

    start_date = _pick(raw, "date", "air_date", "airdate")
    start_date = str(start_date)[:10] if start_date else None

    # 放送星期：Bangumi 只给首播日期，没有"星期几"字段。连续放送的番首播那天
    # 就是每周更新日，所以直接由首播日期推 1=周一…7=周日（与 timeutil 一致）。
    weekday = None
    if start_date:
        try:
            weekday = date.fromisoformat(start_date).isoweekday()
        except ValueError:
            weekday = None

    tags = []
    for item in raw.get("tags") or []:
        if isinstance(item, Mapping):
            tag_name = _pick(item, "name", "tag")
            if tag_name:
                tags.append(str(tag_name))

    row: dict[str, Any] = {
        "external_ids": {"bangumi": str(subject_id)},
        "title": str(title),
        "title_orig": str(name) if name and str(name) != str(title) else None,
        "cover_url": _pick(images, "large", "common", "medium"),
        "synopsis": _pick(raw, "summary", "description"),
        "score": rating.get("score"),
        "type": _map_type(_pick(raw, "platform", "type_name")),
        "broadcast_start_date": start_date,
        "broadcast_weekday": weekday,
        "total_episodes": total,
    }
    if tags:
        row["tags"] = tags[:10]
    if aired is not None:
        row["current_episodes"] = aired
    status = _infer_status(start_date, total, aired, today or local_today())
    if status:
        row["status"] = status

    # 去掉空值，避免用 None 覆盖库里已有数据
    return {k: v for k, v in row.items() if v not in (None, "", [])}


# --------------------------------------------------------------------------- 抓取
def _targets(
    db: Session, limit: int, statuses: tuple[str, ...] = SYNCABLE_STATUS
) -> list[tuple[int, str]]:
    stmt = (
        select(Anime.id, AnimeExternalId.external_id)
        .join(AnimeExternalId, AnimeExternalId.anime_id == Anime.id)
        .where(
            AnimeExternalId.provider == "bangumi",
            Anime.status.in_(statuses),
        )
        .order_by(Anime.id)
    )
    targets: list[tuple[int, str]] = []
    placeholders: list[str] = []
    for anime_id, ext in db.execute(stmt).all():
        text = str(ext).strip()
        # 种子数据里的 demo-0001 这类占位符，上游返回 400/404；提前剔除，别拖垮整轮同步。
        if text.isdigit():
            targets.append((int(anime_id), text))
        else:
            placeholders.append(text)
    if placeholders:
        logger.warning(
            "bangumi: 跳过 %d 部 external_id 非数字的占位记录（如 %s），上游会返回 400/404",
            len(placeholders),
            placeholders[0],
        )
    return targets[:limit] if limit else targets


def fetch_updates(
    db: Session,
    *,
    limit: int | None = None,
    transport: httpx.BaseTransport | None = None,
    today: date | None = None,
    statuses: tuple[str, ...] | None = None,
) -> list[dict[str, Any]]:
    """拉取库中可同步番剧的最新信息，返回 upsert 行。

    未启用 / 未配 token → ``ProviderUnavailable``（调用方按「没数据」处理，不算失败）。
    单部番剧拉取失败只记 warning 跳过，不中断整轮；但如果**一部都没成功**，
    说明是 token 失效或网络不通这类共性故障，仍然抛出 ``ProviderError``。
    """
    if not is_available():
        raise ProviderUnavailable("Bangumi 未启用或未配置 BANGUMI_TOKEN")

    day = today or local_today()
    rows: list[dict[str, Any]] = []
    targets = _targets(
        db, settings.bangumi_max_subjects if limit is None else limit, statuses or SYNCABLE_STATUS
    )
    if not targets:
        logger.info("bangumi: 没有需要同步的番剧")
        return rows

    errors: list[str] = []
    ok_count = 0
    with _client(transport) as client:
        for index, (_anime_id, external_id) in enumerate(targets):
            if index and statuses is not None and transport is None:
                sleep(1)
            try:
                subject = _get_json(client, f"/v0/subjects/{external_id}")
                episodes = fetch_episodes(client, external_id)
            except ProviderError as exc:
                errors.append(f"{external_id}: {exc}")
                logger.warning("bangumi: subject %s 拉取失败，已跳过：%s", external_id, exc)
                continue
            ok_count += 1
            row = parse_subject(subject, aired=aired_count(episodes, day), today=day)
            if row:
                rows.append(row)
            else:
                logger.warning("bangumi: subject %s 解析失败，已跳过", external_id)

    if ok_count == 0 and errors:
        raise ProviderError(f"{len(errors)} 部全部拉取失败，首个错误：{errors[0]}")
    if errors:
        logger.warning("bangumi: %d 部拉取失败、%d 部成功", len(errors), ok_count)
    return rows


def fetch_new_subjects(
    keyword: str, *, transport: httpx.BaseTransport | None = None
) -> list[dict[str, Any]]:
    """按关键词搜番（full 模式用）。搜索接口需要 token，未启用时抛 ProviderUnavailable。"""
    if not is_available():
        raise ProviderUnavailable("Bangumi 未启用或未配置 BANGUMI_TOKEN")
    with _client(transport) as client:
        try:
            resp = client.post("/v0/search/subjects", json={"keyword": keyword, "filter": {"type": [2]}})
        except httpx.HTTPError as exc:
            raise ProviderError(f"搜索失败：{exc}") from exc
        if resp.status_code >= 400:
            raise ProviderError(f"搜索返回 HTTP {resp.status_code}")
        body = resp.json()
    items: Iterable[Any] = body.get("data") or []
    rows = []
    for item in items:
        if isinstance(item, Mapping):
            row = parse_subject(item)
            if row:
                rows.append(row)
    return rows


# --------------------------------------------------------------------------- 按季度拉新番
# 上游限制（真实联调实测）：
# - `POST /v0/search/subjects` 单次最多返回 10 条，**`limit` 与 `offset` 都被忽略**，
#   无论传什么 offset 都回同一批前 10 条；
# - `GET /v0/calendar` 能一次拿到当季在播的全部番，但只有 id/名字/封面/评分，
#   没有 eps 与 tags，补齐得逐部再打 subject 接口。
# 因此这里的做法是把季度按 7 天切块、每块单独搜一次再按 id 去重：
# 一块通常只有 6~15 部（旺季首周可达 80 部），前 10 条已能覆盖大部分，
# 而"热门优先"的排序让被截掉的往往是冷门短片。
SEARCH_SLICE_DAYS = 7
_SEASON_PLATFORMS = ("TV", "WEB")


def _estimate_aired(start_date: str | None, total_episodes: int | None, today: date) -> int:
    """按开播日贴周更推算已播集数。

    不逐部拉 episodes 是为了控制请求量：一季几十部、每部两次请求会明显拖慢同步。
    推算误差只在「停播 / 连播多集」的番上出现，而首页只用来区分放送中与已完结，
    误差不影响判断。
    """
    if not start_date:
        return 0
    try:
        start = date.fromisoformat(str(start_date)[:10])
    except ValueError:
        return 0
    if start > today:
        return 0
    weeks = (today - start).days // 7 + 1
    if total_episodes:
        return max(0, min(weeks, total_episodes))
    return max(0, weeks)


def fetch_season_subjects(
    season: str,
    *,
    transport: httpx.BaseTransport | None = None,
    today: date | None = None,
    platforms: tuple[str, ...] = _SEASON_PLATFORMS,
) -> list[dict[str, Any]]:
    """拉某一季度的番剧（默认只要 TV / WEB），返回 upsert 行。

    ``season`` 形如 ``2026Q4``。单个时间块失败只记 warning 跳过，不中断整季；
    全部块都失败才抛 ``ProviderError``。
    """
    if not is_available():
        raise ProviderUnavailable("Bangumi 未启用或未配置 BANGUMI_TOKEN")

    from app.core.timeutil import quarter_end, quarter_start

    day = today or local_today()
    start, end = quarter_start(season), quarter_end(season)

    blocks = 0
    ok_blocks = 0
    errors: list[str] = []
    merged: dict[Any, Mapping[str, Any]] = {}
    with _client(transport) as client:
        cursor = start
        while cursor <= end:
            block_end = min(cursor + timedelta(days=SEARCH_SLICE_DAYS - 1), end)
            blocks += 1
            payload = {
                "keyword": "",
                "filter": {"type": [2], "air_date": [f">={cursor.isoformat()}", f"<={block_end.isoformat()}"]},
                "limit": 10,
                "offset": 0,
            }
            try:
                body = _post_json(client, "/v0/search/subjects", payload)
            except ProviderError as exc:
                errors.append(f"{cursor}~{block_end}: {exc}")
                logger.warning("bangumi: %s ~ %s 搜索失败，已跳过：%s", cursor, block_end, exc)
                cursor = block_end + timedelta(days=1)
                continue
            ok_blocks += 1
            for item in body.get("data") or []:
                if not isinstance(item, Mapping):
                    continue
                platform = str(item.get("platform") or "").strip().upper()
                if platforms and platform not in platforms:
                    continue
                subject_id = item.get("id")
                if subject_id in (None, ""):
                    continue
                merged.setdefault(subject_id, item)
            cursor = block_end + timedelta(days=1)

    if blocks and ok_blocks == 0:
        raise ProviderError(f"{season} 共 {blocks} 个时间块全部失败，首个错误：{errors[0] if errors else '未知'}")

    rows: list[dict[str, Any]] = []
    for item in merged.values():
        start_date = item.get("date") or item.get("air_date")
        start_text = str(start_date)[:10] if start_date else None
        total = _positive_int(item.get("eps"))
        aired = _estimate_aired(start_text, total, day)
        row = parse_subject(item, aired=aired, today=day)
        if not row:
            continue
        row["season"] = season
        rows.append(row)
    logger.info("bangumi: %s 拉到 %d 部（%d/%d 个时间块成功）", season, len(rows), ok_blocks, blocks)
    return rows
