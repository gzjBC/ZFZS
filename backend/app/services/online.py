"""在线看番业务：规则管理、搜索绑定、分集解析、三层解析与续播。"""

from __future__ import annotations

import json
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from time import monotonic
from urllib.parse import urljoin, urlsplit

from sqlalchemy.orm import Session

from app.core import errors
from app.core.config import settings
from app.core.errors import AppError
from app.core.timeutil import now_iso, parse_iso, utc_now
from app.models.online import OnlineBinding, OnlineRule
from app.providers import api_rule, embed_resolver, rule_engine
from app.repositories import animes
from app.repositories import online as repo
from app.services import online_net, online_proxy
from app.services.title_match import rank_score, series_keyword

# 同一规则改绑另一条目后，集号和线路仍可能相同，地址也要参与缓存键。
_RESOLVE_CACHE: dict[tuple[int, int, int, str, int, str], tuple[float, dict]] = {}
# 解析并发：每用户 3、全局 8（PRD §8.4）。
_RESOLVE_GLOBAL = threading.BoundedSemaphore(8)
_RESOLVE_USERS: dict[int, threading.BoundedSemaphore] = {}
_RESOLVE_USERS_LOCK = threading.Lock()
# 测速结果缓存：同一条目重复点击不该再等一轮网络；失败结果缓存短一些。
_PROBE_CACHE: dict[tuple[int, str], tuple[float, dict]] = {}
_PROBE_CACHE_LOCK = threading.Lock()
_PROBE_TTL_OK = 600
_PROBE_TTL_FAIL = 120


def _resolve_enter(user_id: int) -> bool:
    with _RESOLVE_USERS_LOCK:
        user_sem = _RESOLVE_USERS.get(user_id)
        if user_sem is None:
            user_sem = threading.BoundedSemaphore(3)
            _RESOLVE_USERS[user_id] = user_sem
    if not user_sem.acquire(blocking=False):
        return False
    if not _RESOLVE_GLOBAL.acquire(blocking=False):
        user_sem.release()
        return False
    return True


def _resolve_exit(user_id: int) -> None:
    _RESOLVE_GLOBAL.release()
    with _RESOLVE_USERS_LOCK:
        user_sem = _RESOLVE_USERS.get(user_id)
    if user_sem is not None:
        user_sem.release()


def _rule_summary(row: OnlineRule) -> dict:
    try:
        compat = rule_engine.compat_of(json.loads(row.config_json))
    except (ValueError, TypeError):
        compat = "L3"
    return {
        "id": row.id,
        "name": row.name,
        "version": row.version,
        "domain": row.domain,
        "enabled": bool(row.enabled),
        "compat": compat,
        "last_test": (
            {
                "ok": bool(row.last_test_ok) if row.last_test_ok is not None else None,
                "message": row.last_test_message or "",
                "at": row.last_test_at,
            }
            if row.last_test_at
            else None
        ),
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


def _rule_config(row: OnlineRule) -> tuple[dict, str]:
    try:
        data = json.loads(row.config_json)
    except (ValueError, TypeError) as exc:
        raise AppError(errors.ONLINE_RULE_INVALID, "规则配置已损坏") from exc
    try:
        return rule_engine.prepare(data)
    except rule_engine.RuleError as exc:
        raise AppError(errors.ONLINE_RULE_INVALID, f"规则不可用：{exc}") from exc


def _net_error(exc: Exception) -> AppError:
    if isinstance(exc, rule_engine.RuleError):
        return AppError(errors.ONLINE_RULE_INVALID, f"规则不可用：{exc}")
    if isinstance(exc, online_net.UnsafeURL):
        return AppError(errors.ONLINE_RULE_INVALID, "规则地址不合法")
    if isinstance(exc, online_net.UpstreamError):
        if exc.status in (401, 403, 429):
            return AppError(errors.ONLINE_SOURCE_REJECTED, online_net_clean(exc))
        return AppError(errors.ONLINE_SOURCE_UNREACHABLE, online_net_clean(exc))
    return AppError(errors.ONLINE_SOURCE_UNREACHABLE, "源站暂时不可用")


def online_net_clean(exc: Exception) -> str:
    """错误文案对用户可读，不暴露上游域名/堆栈。"""
    if isinstance(exc, online_net.UpstreamError):
        if exc.status in (401, 403, 429):
            return "源站拒绝了请求"
        if exc.timeout:
            return "源站响应超时"
        return "源站暂时不可用"
    return "源站暂时不可用"


def _anime_checked(db: Session, anime_id: int):
    anime = animes.get(db, anime_id)
    if anime is None:
        raise errors.not_found("番剧不存在")
    return anime


def _rules_user_id(user_id: int) -> int:
    """规则归属：owner 管规则；开放给所有登录账号时，查看者只读复用 owner 的规则。"""
    owner = int(settings.online_owner_user_id or settings.media_owner_user_id or 0)
    if settings.online_view_scope == "all" and owner and user_id != owner:
        return owner
    return user_id


def _rule_by_id(db: Session, user_id: int, rule_id: int) -> OnlineRule | None:
    rule = repo.rule(db, user_id, rule_id)
    if rule is None:
        owner_id = _rules_user_id(user_id)
        if owner_id != user_id:
            rule = repo.rule(db, owner_id, rule_id)
    return rule


def _rule_checked(db: Session, user_id: int, rule_id: int) -> OnlineRule:
    rule = _rule_by_id(db, user_id, rule_id)
    if rule is None:
        raise errors.not_found("规则不存在")
    return rule


def list_rules(db: Session, user_id: int, page: int, page_size: int) -> dict:
    rows, total = repo.rules(db, _rules_user_id(user_id), page, page_size)
    return {
        "items": [_rule_summary(row) for row in rows],
        "page": page,
        "page_size": page_size,
        "total": total,
    }


def import_rules(db: Session, user_id: int, rules: list) -> dict:
    if not isinstance(rules, list) or not rules:
        raise errors.invalid("rules 不能为空")
    if len(rules) > 50:
        raise errors.invalid("单次最多导入 50 条规则")
    imported = updated = 0
    failed: list[dict] = []
    items: list[dict] = []
    for index, raw in enumerate(rules):
        name = raw.get("name") if isinstance(raw, dict) else None
        try:
            if not isinstance(raw, dict):
                raise rule_engine.RuleError("规则必须是 JSON 对象")
            encoded = json.dumps(raw, ensure_ascii=False)
            if len(encoded.encode("utf-8")) > 256 * 1024:
                raise rule_engine.RuleError("单条规则超过 256 KB")
            normalized, compat = rule_engine.prepare(raw)
            existing = repo.rule_by_name(db, user_id, normalized["name"])
            if existing is None and repo.count_rules(db, user_id) >= settings.online_max_rules:
                raise rule_engine.RuleError(f"规则数量已达上限 {settings.online_max_rules}")
            repo.upsert_rule(
                db,
                user_id,
                normalized["name"],
                normalized["version"],
                normalized["domain"],
                encoded,
            )
            row = repo.rule_by_name(db, user_id, normalized["name"])
            if existing is None:
                imported += 1
            else:
                updated += 1
            if row is not None:
                items.append({**_rule_summary(row), "compat": compat})
        except rule_engine.RuleError as exc:
            failed.append(
                {
                    "index": index,
                    "name": str(name or ""),
                    "field": exc.field,
                    "message": str(exc),
                }
            )
    db.commit()
    return {
        "imported": imported,
        "updated": updated,
        "skipped": 0,
        "failed": failed,
        "items": items,
    }


def set_rule_enabled(db: Session, user_id: int, rule_id: int, enabled: bool) -> dict:
    rule = _rule_checked(db, user_id, rule_id)
    repo.set_enabled(db, user_id, rule.id, enabled)
    db.commit()
    rule = _rule_checked(db, user_id, rule_id)
    return _rule_summary(rule)


def get_rule(db: Session, user_id: int, rule_id: int) -> dict:
    rule = _rule_checked(db, user_id, rule_id)
    return {**_rule_summary(rule), "config": rule.config_json}


def record_test(db: Session, user_id: int, rule_id: int, ok: bool, message: str) -> None:
    if not repo.set_last_test(db, user_id, rule_id, ok, message):
        raise errors.not_found("规则不存在")
    db.commit()


def delete_rule(db: Session, user_id: int, rule_id: int) -> dict:
    rule = _rule_checked(db, user_id, rule_id)
    repo.delete_rule(db, user_id, rule.id)
    db.commit()
    return {"deleted": True}


def search(db: Session, user_id: int, rule_id: int, keyword: str, *, allow_disabled: bool = False) -> dict:
    rule = _rule_checked(db, user_id, rule_id)
    if not allow_disabled and not rule.enabled:
        raise AppError(errors.ONLINE_RULE_INVALID, "规则已停用")
    normalized, compat = _rule_config(rule)
    if compat == "L3":
        raise AppError(errors.ONLINE_RULE_INVALID, "该规则本期不支持")
    started = monotonic()
    try:
        lookup = api_rule.search if api_rule.supports(normalized) else rule_engine.search
        items = lookup(normalized, keyword)
        base = series_keyword(keyword)
        if not items and base != keyword and not allow_disabled:
            items = lookup(normalized, base)
    except (online_net.UpstreamError, online_net.UnsafeURL, rule_engine.RuleError) as exc:
        raise _net_error(exc) from exc
    return {"rule_id": rule.id, "items": items, "elapsed_ms": int((monotonic() - started) * 1000)}


def search_all(db: Session, user_id: int, keyword: str, *, limit: int = 6) -> dict:
    """一次跑完所有启用的规则，按标题匹配度合并成一条候选列表。

    每条规则单独隔离失败：某站挂了只会在 groups 里带上原因，不影响其他站。
    并发只跑网络部分，规则配置和 Session 都在主线程取好，避免跨线程用 Session。
    """
    rows, _total = repo.rules(db, _rules_user_id(user_id), 1, 200)
    prepared: list[tuple[int, str, dict]] = []
    groups: list[dict] = []
    for row in rows:
        if not row.enabled:
            continue
        try:
            normalized, compat = _rule_config(row)
        except AppError as exc:
            groups.append(
                {"rule_id": row.id, "rule_name": row.name, "ok": False,
                 "items": [], "count": 0, "error": exc.message, "elapsed_ms": 0}
            )
            continue
        if compat == "L3":
            groups.append(
                {"rule_id": row.id, "rule_name": row.name, "ok": False,
                 "items": [], "count": 0, "error": "该规则本期不支持", "elapsed_ms": 0}
            )
            continue
        prepared.append((row.id, row.name, normalized))

    if not prepared:
        return {"keyword": keyword, "groups": groups, "items": [], "elapsed_ms": 0}

    base_keyword = series_keyword(keyword)

    def run(entry: tuple[int, str, dict]) -> dict:
        rule_id, name, normalized = entry
        started = monotonic()
        try:
            lookup = api_rule.search if api_rule.supports(normalized) else rule_engine.search
            items = lookup(normalized, keyword)
            if not items and base_keyword != keyword:
                items = lookup(normalized, base_keyword)
        except (online_net.UpstreamError, online_net.UnsafeURL, rule_engine.RuleError) as exc:
            err = _net_error(exc)
            return {"rule_id": rule_id, "rule_name": name, "ok": False, "items": [], "count": 0,
                    "error": err.message, "elapsed_ms": int((monotonic() - started) * 1000)}
        except Exception:  # noqa: BLE001 - 单站异常不能拖垮整轮聚合
            return {"rule_id": rule_id, "rule_name": name, "ok": False, "items": [], "count": 0,
                    "error": "规则执行异常", "elapsed_ms": int((monotonic() - started) * 1000)}
        return {"rule_id": rule_id, "rule_name": name, "ok": True,
                "items": items[:limit], "count": len(items),
                "elapsed_ms": int((monotonic() - started) * 1000)}

    started = monotonic()
    with ThreadPoolExecutor(max_workers=min(6, len(prepared))) as pool:
        groups.extend(pool.map(run, prepared))

    flat: list[dict] = []
    for group in groups:
        for item in group.get("items") or []:
            title = item.get("title") or ""
            flat.append({
                "rule_id": group["rule_id"],
                "rule_name": group["rule_name"],
                "title": title,
                "url": item.get("url"),
                "score": round(rank_score(keyword, title), 3),
            })
    flat.sort(key=lambda row: (-row["score"], row["rule_id"]))
    return {
        "keyword": keyword,
        "groups": groups,
        "items": flat[:30],
        "elapsed_ms": int((monotonic() - started) * 1000),
    }


def _chapters(rule: dict, entry_url: str) -> dict:
    try:
        if api_rule.supports(rule) and rule.get("chapterMode") == "api":
            data = api_rule.chapters(rule, entry_url)
        else:
            data = rule_engine.chapters(rule, entry_url)
        if not data.get("roads"):
            raise AppError(errors.ONLINE_RESOLVE_FAILED, "未读取到分集，请检查规则或选择其他条目")
        return data
    except (online_net.UpstreamError, online_net.UnsafeURL, rule_engine.RuleError) as exc:
        raise _net_error(exc) from exc


_HLS_STREAM_INF = re.compile(r"#EXT-X-STREAM-INF:([^\r\n]*)[\r\n]+([^#\r\n]+)")
_HLS_BANDWIDTH = re.compile(r"BANDWIDTH=(\d+)")
_HLS_SEGMENT = re.compile(r"#EXTINF:([\d.]+)[^\r\n]*[\r\n]+([^#\r\n]+)")


def _first_episode(chapters: dict) -> dict | None:
    for road in chapters.get("roads") or []:
        for episode in road.get("episodes") or []:
            if episode.get("url"):
                return episode
    return None


def _media_url(normalized: dict, episode: dict) -> str:
    """只读地把分集页解析成媒体直链：不签发播放 token，也不碰绑定状态。"""
    try:
        page = online_net.fetch(
            str(episode.get("url") or ""), headers=online_net.default_headers(normalized)
        )
        if page.status >= 400:
            raise online_net.UpstreamError("分集页请求失败", status=page.status)
    except (online_net.UpstreamError, online_net.UnsafeURL) as exc:
        raise _net_error(exc) from exc

    candidates = rule_engine.extract_video_candidates(normalized, page.content, page.url)
    if not candidates:
        for _ in range(2):
            candidates = embed_resolver.candidates(page.content, page.url, normalized)
            if candidates:
                break
    for url, _source in candidates:
        try:
            if rule_engine.probe(url, normalized):
                return url
        except (online_net.UnsafeURL, online_net.UpstreamError):
            continue
    raise AppError(errors.ONLINE_RESOLVE_FAILED, "未找到播放地址")


def _speed_target(normalized: dict, media_url: str) -> tuple[str, float]:
    """挑一个分片来测速，返回（分片地址, 该分片标称时长）；非 HLS 直接测自身。"""
    if not online_net.is_hls_url(media_url):
        return media_url, 0.0
    headers = online_net.default_headers(normalized)
    playlist = online_net.fetch(media_url, headers=headers, max_bytes=800_000)
    text = online_net.decode_text(playlist)
    base = playlist.url
    variants: list[tuple[int, str]] = []
    for match in _HLS_STREAM_INF.finditer(text):
        bandwidth = _HLS_BANDWIDTH.search(match.group(1))
        if bandwidth:
            variants.append((int(bandwidth.group(1)), urljoin(base, match.group(2).strip())))
    if variants:
        # 用最高码率变体判：播放器稳定后会往最高档升，最高档扛不住才会卡。
        variants.sort(reverse=True)
        child = online_net.fetch(variants[0][1], headers=headers, max_bytes=800_000)
        text = online_net.decode_text(child)
        base = child.url
    segments = _HLS_SEGMENT.findall(text)
    # 跳过第一片：不少源站第一片是片头或短广告，码率不代表正片。
    pick = segments[1] if len(segments) > 1 else (segments[0] if segments else None)
    if not pick:
        return base, 0.0
    try:
        duration = float(pick[0])
    except ValueError:
        duration = 0.0
    return urljoin(base, pick[1].strip()), duration


def _verdict(mbps: float, ratio: float | None) -> str:
    """判流畅度：码率比值和实测吞吐都要够，避免低码率清单把结果拉虚。

    部分源站把 1080p 转成了很低的实际码率，单看比值会一律判流畅，
    所以额外要求绝对吞吐达标；没有码率（mp4 直链）时只看吞吐。
    """
    if ratio is None:
        if mbps >= 12:
            return "smooth"
        if mbps >= 4:
            return "ok"
        return "slow"
    if ratio >= 2.5 and mbps >= 3:
        return "smooth"
    if ratio >= 1.2 and mbps >= 1.5:
        return "ok"
    return "slow"


def _probe_result(row: OnlineRule | None, title: str, entry_url: str, error: str = "") -> dict:
    return {
        "rule_id": row.id if row else 0,
        "rule_name": row.name if row else "",
        "title": title,
        "url": entry_url,
        "ok": False,
        "kind": "",
        "mbps": 0.0,
        "latency_ms": 0,
        "bitrate_mbps": None,
        "ratio": None,
        "verdict": "unknown",
        "error": error,
        "elapsed_ms": 0,
    }


def _probe_one(row: OnlineRule, normalized: dict, title: str, entry_url: str) -> dict:
    started = monotonic()
    result = _probe_result(row, title, entry_url)
    try:
        episode = _first_episode(_chapters(normalized, entry_url))
        if episode is None:
            raise AppError(errors.ONLINE_RESOLVE_FAILED, "没有读到分集")
        media_url = _media_url(normalized, episode)
        target, duration = _speed_target(normalized, media_url)
        speed = online_net.measure(target, headers=online_net.default_headers(normalized))
        if not speed.ok:
            result["error"] = speed.error or "测速失败"
            return result
        bitrate = None
        if duration > 0 and speed.total_bytes > 0:
            bitrate = round(speed.total_bytes * 8 / duration / 1_000_000, 2)
        ratio = round(speed.mbps / bitrate, 2) if bitrate else None
        result.update(
            {
                "ok": True,
                "kind": "hls" if online_net.is_hls_url(media_url) else "mp4",
                "mbps": speed.mbps,
                "latency_ms": speed.latency_ms,
                "bitrate_mbps": bitrate,
                "ratio": ratio,
                "verdict": _verdict(speed.mbps, ratio),
            }
        )
    except AppError as exc:
        result["error"] = exc.message
    except (online_net.UpstreamError, online_net.UnsafeURL, rule_engine.RuleError) as exc:
        result["error"] = _net_error(exc).message
    except Exception:  # noqa: BLE001 - 单条测速异常不能拖垮整批
        result["error"] = "测速执行异常"
    finally:
        result["elapsed_ms"] = int((monotonic() - started) * 1000)
    return result


def probe_sources(db: Session, user_id: int, anime_id: int, items: list, *, limit: int = 6) -> dict:
    """给自动找源的候选做只读测速：解出首集直链 → 抓一个分片 → 算带宽与码率比。

    全程不写绑定、不签发播放 token，单条失败只影响自己；结果用于排序和淘汰卡源。
    """
    _anime_checked(db, anime_id)
    rows, _total = repo.rules(db, _rules_user_id(user_id), 1, 200)
    by_id = {row.id: row for row in rows}
    results: list[dict] = []
    jobs: list[tuple[OnlineRule, dict, str, str]] = []
    for raw in items[:limit]:
        try:
            rule_id = int(raw.get("rule_id") or 0)
        except (TypeError, ValueError):
            continue
        title = str(raw.get("title") or "")
        entry_url = str(raw.get("url") or "")
        if not entry_url:
            continue
        cached = _PROBE_CACHE.get((rule_id, entry_url))
        if cached and cached[0] > monotonic():
            results.append(dict(cached[1]))
            continue
        row = by_id.get(rule_id)
        if row is None or not row.enabled:
            results.append(_probe_result(row, title, entry_url, "规则不可用"))
            continue
        try:
            normalized, compat = _rule_config(row)
        except AppError as exc:
            results.append(_probe_result(row, title, entry_url, exc.message))
            continue
        if compat == "L3":
            results.append(_probe_result(row, title, entry_url, "该规则本期不支持"))
            continue
        jobs.append((row, normalized, title, entry_url))

    if jobs:
        def run(job: tuple[OnlineRule, dict, str, str]) -> dict:
            row = _probe_one(*job)
            ttl = _PROBE_TTL_OK if row.get("ok") else _PROBE_TTL_FAIL
            with _PROBE_CACHE_LOCK:
                _PROBE_CACHE[(row["rule_id"], row["url"])] = (monotonic() + ttl, row)
            return row

        with ThreadPoolExecutor(max_workers=min(4, len(jobs))) as pool:
            results.extend(pool.map(run, jobs))
    return {"anime_id": anime_id, "results": results}


def _binding_summary(row: OnlineBinding, rule: OnlineRule | None) -> dict:
    return {
        "rule_id": row.rule_id,
        "rule_name": rule.name if rule else "",
        "entry_title": row.entry_title,
        "entry_url": row.entry_url,
        "road_index": row.road_index,
        "fetched_at": row.fetched_at,
        "updated_at": row.updated_at,
    }


def _chapters_data(row: OnlineBinding) -> list[dict]:
    if not row.chapters_json:
        return []
    try:
        data = json.loads(row.chapters_json)
    except (ValueError, TypeError):
        return []
    roads = data.get("roads") if isinstance(data, dict) else None
    return roads if isinstance(roads, list) else []


def _episode_page(entry_url: str, url: str) -> str:
    """仅提供源站同源的分集页面，媒体直链、跨站播放器和签名参数不下发。"""
    try:
        entry, page = urlsplit(entry_url), urlsplit(url)
        if page.scheme not in ("http", "https") or (entry.scheme, entry.netloc) != (page.scheme, page.netloc):
            return ""
        if page.query or page.fragment or page.path.lower().endswith((".m3u8", ".mp4")):
            return ""
        return url
    except ValueError:
        return ""


def _episode_view(
    db: Session,
    user_id: int,
    binding: OnlineBinding,
    rule: OnlineRule | None,
    *,
    status: str,
    road_index: int | None = None,
) -> dict:
    roads = _chapters_data(binding)
    progress = {}
    if rule is not None:
        progress = {
            item.episode_key: item
            for item in repo.progress_rows(db, user_id, rule.id, binding.anime_id)
        }
    road_items = [
        {
            "index": int(road.get("index", index)),
            "name": str(road.get("name") or f"线路{index + 1}"),
            "count": len(road.get("episodes") or []),
        }
        for index, road in enumerate(roads)
    ]
    if not roads:
        return {
            "status": status,
            "binding": _binding_summary(binding, rule),
            "roads": [],
            "episodes": [],
        }
    road_index = min(max(binding.road_index if road_index is None else road_index, 0), len(roads) - 1)
    road = roads[road_index]
    episodes = []
    for episode in road.get("episodes") or []:
        key = str(episode.get("key") or "")
        saved = progress.get(key)
        position = saved.position_ms if saved else 0
        duration = saved.duration_ms if saved else None
        revision = saved.revision if saved else 0
        watched = bool(duration and position >= duration * 0.95)
        episodes.append(
            {
                "key": key,
                "label": str(episode.get("label") or ""),
                "episode_no": episode.get("episode_no"),
                "source_page": _episode_page(binding.entry_url, str(episode.get("url") or "")),
                "road_index": road_index,
                "position_ms": position,
                "duration_ms": duration,
                "revision": revision,
                "watched": watched,
            }
        )
    return {
        "status": status,
        "binding": _binding_summary(binding, rule),
        "roads": road_items,
        "episodes": episodes,
    }


def bind(
    db: Session,
    user_id: int,
    anime_id: int,
    rule_id: int,
    entry_url: str,
    entry_title: str,
) -> dict:
    _anime_checked(db, anime_id)
    rule = _rule_checked(db, user_id, rule_id)
    if not rule.enabled:
        raise AppError(errors.ONLINE_RULE_INVALID, "规则已停用")
    normalized, compat = _rule_config(rule)
    if compat == "L3":
        raise AppError(errors.ONLINE_RULE_INVALID, "该规则本期不支持")
    try:
        online_net.validate_url(entry_url)
    except online_net.UnsafeURL as exc:
        raise errors.invalid("条目地址不合法") from exc
    title = entry_title.strip()
    if not 1 <= len(title) <= 200:
        raise errors.invalid("条目名称不能为空且不超过 200 字符")
    old = repo.binding(db, user_id, anime_id)
    chapters_json = None
    fetched_at = None
    status = "unavailable"
    try:
        data = _chapters(normalized, entry_url)
        chapters_json = json.dumps(data, ensure_ascii=False)
        fetched_at = now_iso()
        status = "ready"
    except AppError:
        if old is not None and (old.rule_id != rule.id or old.entry_url != entry_url):
            raise
        if old is not None and old.chapters_json:
            chapters_json = old.chapters_json
            fetched_at = old.fetched_at
            status = "stale"
    repo.upsert_binding(db, user_id, anime_id, rule.id, entry_url, title, chapters_json, fetched_at)
    db.commit()
    binding = repo.binding(db, user_id, anime_id)
    if binding is None:
        raise errors.not_found("绑定不存在")
    return _episode_view(db, user_id, binding, rule, status=status)


def delete_binding(db: Session, user_id: int, anime_id: int) -> dict:
    _anime_checked(db, anime_id)
    binding = repo.binding(db, user_id, anime_id)
    if binding is not None:
        repo.delete_progress_for(db, user_id, binding.rule_id, anime_id)
        repo.delete_binding(db, user_id, anime_id)
        db.commit()
    return {"deleted": True}


def get_view(
    db: Session, user_id: int, anime_id: int, *, refresh: bool = False, road: int | None = None
) -> dict:
    _anime_checked(db, anime_id)
    binding = repo.binding(db, user_id, anime_id)
    if binding is None:
        return {"status": "unbound", "binding": None, "roads": [], "episodes": []}
    rule = _rule_by_id(db, user_id, binding.rule_id)
    if rule is None:
        return {"status": "unbound", "binding": None, "roads": [], "episodes": []}
    fetched = parse_iso(binding.fetched_at or "")
    stale = fetched is None or (utc_now() - fetched).total_seconds() >= settings.online_chapter_ttl
    status = "ready"
    if refresh or stale:
        try:
            normalized, compat = _rule_config(rule)
            if compat == "L3" or not rule.enabled:
                status = "ready" if binding.chapters_json else "unavailable"
            else:
                data = _chapters(normalized, binding.entry_url)
                repo.set_chapters(db, user_id, anime_id, json.dumps(data, ensure_ascii=False), now_iso())
                db.commit()
                binding = repo.binding(db, user_id, anime_id) or binding
        except AppError:
            status = "stale" if binding.chapters_json else "unavailable"
    road_count = len(_chapters_data(binding))
    if road is not None or binding.road_index >= road_count:
        # 记住用户当前选的线路：分集 key 在不同线路里同名（都是 ep-1），
        # 解析时必须按线路取对应的分集地址，否则永远解析到第一条线。
        index = max(0, min(int(road or 0), road_count - 1))
        if index != binding.road_index:
            repo.set_road_index(db, user_id, anime_id, index)
            db.commit()
            binding = repo.binding(db, user_id, anime_id) or binding
    return _episode_view(db, user_id, binding, rule, status=status, road_index=road)


def _episode_in_binding(binding: OnlineBinding, episode_key: str, road_index: int | None = None) -> dict:
    roads = _chapters_data(binding)
    if not roads:
        raise errors.not_found("剧集不存在")
    # 各线路的分集 key 同名，优先在当前线路里找，找不到再全量兜底。
    ordered = list(roads)
    if road_index is not None and 0 <= road_index < len(roads):
        ordered = [roads[road_index], *(road for index, road in enumerate(roads) if index != road_index)]
    for road in ordered:
        for episode in road.get("episodes") or []:
            if str(episode.get("key")) == episode_key:
                return episode
    raise errors.not_found("剧集不存在")


def _road_episode(road: dict, episode_key: str) -> dict | None:
    for episode in road.get("episodes") or []:
        if str(episode.get("key")) == episode_key:
            return episode
    return None


def _road_name(road: dict, index: int) -> str:
    return str(road.get("name") or f"线路{index + 1}")


def _resolve_one(
    user_id: int,
    rule: OnlineRule,
    anime_id: int,
    episode_key: str,
    episode: dict,
    normalized: dict,
    road_index: int,
    *,
    refresh: bool = False,
) -> dict:
    """解析某条线路下的这一集；拿不到播放地址就抛 AppError，交给上层换线路。"""
    # 线路也要进缓存键：不同线路的同一集是两个不同地址。
    cache_key = (user_id, rule.id, anime_id, episode_key, road_index, str(episode.get("url") or ""))
    if refresh:
        _RESOLVE_CACHE.pop(cache_key, None)
    cached = _RESOLVE_CACHE.get(cache_key)
    if cached and cached[0] > monotonic():
        return cached[1]

    try:
        page = online_net.fetch(
            str(episode.get("url") or ""), headers=online_net.default_headers(normalized)
        )
        if page.status >= 400:
            raise online_net.UpstreamError("分集页请求失败", status=page.status)
    except (online_net.UpstreamError, online_net.UnsafeURL) as exc:
        raise _net_error(exc) from exc

    candidates = rule_engine.extract_video_candidates(normalized, page.content, page.url)
    if not candidates:
        # 分集页只有嵌入式播放器时，跟进 iframe 换签名地址（不执行 JS）。
        # 换签接口偶发解析失败，直接判死会让用户白点一次，所以给一次重试。
        for _ in range(2):
            candidates = embed_resolver.candidates(page.content, page.url, normalized)
            if candidates:
                break
    errors_seen: list[online_net.UpstreamError] = []
    for url, source in candidates:
        try:
            kind = rule_engine.probe(url, normalized)
        except online_net.UnsafeURL:
            continue
        except online_net.UpstreamError as exc:
            errors_seen.append(exc)
            continue
        if not kind:
            continue
        data = _issue_token(user_id, rule.id, anime_id, episode_key, url, normalized, kind, source)
        _RESOLVE_CACHE[cache_key] = (monotonic() + settings.online_resolve_ttl, data)
        return data

    if errors_seen and all(exc.status in (401, 403, 429) for exc in errors_seen):
        raise AppError(errors.ONLINE_SOURCE_REJECTED, "源站拒绝了请求")
    if any("图片混淆" in str(exc) for exc in errors_seen):
        raise AppError(errors.ONLINE_RESOLVE_FAILED, "该线路分片是图片掩码流且切不出视频，请换一条线路")
    raise AppError(errors.ONLINE_RESOLVE_FAILED, "未找到播放地址")


def _resolve(
    db: Session, user_id: int, anime_id: int, episode_key: str, manual_url: str | None, *, refresh: bool
) -> dict:
    _anime_checked(db, anime_id)
    binding = repo.binding(db, user_id, anime_id)
    if binding is None:
        raise errors.not_found("尚未绑定在线源")
    rule = _rule_by_id(db, user_id, binding.rule_id)
    if rule is None:
        raise errors.not_found("规则不存在")
    _episode_in_binding(binding, episode_key, binding.road_index)
    normalized, compat = _rule_config(rule)
    if compat == "L3":
        raise AppError(errors.ONLINE_RULE_INVALID, "该规则本期不支持")
    if not rule.enabled:
        raise AppError(errors.ONLINE_RULE_INVALID, "规则已停用")

    if manual_url:
        try:
            online_net.validate_url(manual_url)
        except online_net.UnsafeURL as exc:
            raise errors.invalid("手动地址不合法") from exc
        try:
            kind = rule_engine.probe(manual_url, normalized)
        except (online_net.UnsafeURL, online_net.UpstreamError, rule_engine.RuleError) as exc:
            raise AppError(errors.ONLINE_RESOLVE_FAILED, "手动地址无法播放") from exc
        if not kind:
            raise AppError(errors.ONLINE_RESOLVE_FAILED, "手动地址无法播放")
        return _issue_token(user_id, rule.id, anime_id, episode_key, manual_url, normalized, kind, "manual")

    roads = _chapters_data(binding)
    if not roads:
        raise errors.not_found("剧集不存在")
    available = [index for index, road in enumerate(roads) if _road_episode(road, episode_key)]
    if not available:
        raise errors.not_found("剧集不存在")
    current = int(binding.road_index or 0)
    if current not in available:
        current = available[0]
    ordered = [current, *(index for index in available if index != current)]

    failures: list[AppError] = []
    for index in ordered:
        episode = _road_episode(roads[index], episode_key)
        if episode is None:
            continue
        try:
            data = _resolve_one(user_id, rule, anime_id, episode_key, episode, normalized, index, refresh=refresh)
        except AppError as exc:
            failures.append(exc)
            continue
        if int(binding.road_index or 0) != index:
            # 线路变了（含自动兜底）：落库，下次打开直接是能播的那条。
            repo.set_road_index(db, user_id, anime_id, index)
            db.commit()
        if index != current:
            data = data.copy()
            data["fallback"] = {
                "from": current,
                "to": index,
                "from_name": _road_name(roads[current], current),
                "to_name": _road_name(roads[index], index),
            }
        return data

    if not failures:
        raise AppError(errors.ONLINE_RESOLVE_FAILED, "未找到播放地址")
    primary = failures[0]
    if len(ordered) > 1:
        # 全部线路都试过了，把失败范围讲清楚，用户才知道不是单条线路的问题。
        raise AppError(
            primary.code,
            f"{primary.message}（已自动尝试 {len(ordered)} 条线路）",
            http_status=primary.http_status,
        ) from primary
    raise primary


def resolve(
    db: Session, user_id: int, anime_id: int, episode_key: str, manual_url: str | None, *, refresh: bool = False
) -> dict:
    if not _resolve_enter(user_id):
        raise AppError(errors.RATE_LIMITED, "解析任务过多，请稍后再试", http_status=429)
    try:
        return _resolve(db, user_id, anime_id, episode_key, manual_url, refresh=refresh)
    finally:
        _resolve_exit(user_id)


def _issue_token(
    user_id: int,
    rule_id: int,
    anime_id: int,
    episode_key: str,
    url: str,
    rule: dict,
    kind: str,
    source: str,
) -> dict:
    headers = online_net.default_headers(rule)
    token, expires_at = online_proxy.make_token(
        user_id=user_id,
        rule_id=rule_id,
        anime_id=anime_id,
        episode_key=episode_key,
        url=url,
        referer=headers.get("Referer", ""),
        user_agent=headers.get("User-Agent", ""),
    )
    return {
        "play_type": kind,
        "play_url": f"{settings.api_prefix}/online/play/{token}",
        "expires_at": expires_at,
        "resolved_by": source,
    }


def save_progress(
    db: Session,
    user_id: int,
    anime_id: int,
    episode_key: str,
    position_ms: int,
    duration_ms: int | None,
    revision: int,
    *,
    rule_id: int | None = None,
) -> dict:
    _anime_checked(db, anime_id)
    binding = repo.binding(db, user_id, anime_id)
    if binding is None:
        raise errors.not_found("尚未绑定在线源")
    if rule_id is not None and rule_id != binding.rule_id:
        raise AppError(errors.CONFLICT, "播放来源已切换，请重新打开剧集", http_status=409)
    episode = _episode_in_binding(binding, episode_key, binding.road_index)
    existing = repo.progress(db, user_id, binding.rule_id, anime_id, episode_key)
    final_duration = duration_ms if duration_ms is not None else (existing.duration_ms if existing else None)
    saved = repo.save_progress(
        db,
        user_id,
        binding.rule_id,
        anime_id,
        episode_key,
        str(episode.get("label") or ""),
        position_ms,
        final_duration,
        revision,
    )
    if not saved:
        db.rollback()
        raise AppError(errors.CONFLICT, "进度已在别处更新，请重新打开剧集", http_status=409)
    db.commit()
    row = repo.progress(db, user_id, binding.rule_id, anime_id, episode_key)
    return {
        "position_ms": row.position_ms if row else position_ms,
        "duration_ms": row.duration_ms if row else final_duration,
        "revision": row.revision if row else revision + 1,
    }
