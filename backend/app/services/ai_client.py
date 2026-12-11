"""DeepSeek 调用封装：三个场景（简介摘要 / 推荐理由 / 对话式找番）。

约束（CLAUDE.md §8 / 接口文档 §11）：
- 结果按 scene + prompt_version + input_hash 缓存复用（ai_generations 表留痕）
- 仅对 429 / 5xx / 超时重试 1 次
- 未启用或未配置 Key → 2100；上游异常 → 2xxx
- 模型只负责把自然语言转成检索条件，结果仍由数据库查询产生
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from collections import Counter
from typing import Any

import httpx
from sqlalchemy.orm import Session

from app.core import errors
from app.core.config import settings
from app.core.errors import AppError
from app.models.entities import User
from app.prompts.meta import (
    PROMPT_VERSION,
    RECOMMEND_REASON,
    SEARCH_INTERPRET,
    SYNOPSIS_SUMMARY,
    TASTE_PROMPT_VERSION,
    TASTE_RECOMMEND,
)
from app.repositories import ai as ai_repo
from app.repositories import animes as animes_repo
from app.repositories import tracks as tracks_repo
from app.schemas.dto import anime_dto
from app.services import ai_providers

logger = logging.getLogger("app.ai")

SCENE_SUMMARY = "synopsis_summary"
SCENE_REASON = "recommend_reason"
SCENE_SEARCH = "chat_search"

_RETRYABLE_STATUS = {429, 500, 502, 503, 504}


def is_enabled(db: Session | None = None, user: User | None = None) -> bool:
    """有「用户自己的 Key」或「全局 Key」任一可用即为启用。"""
    if db is None:
        return bool(settings.ai_enabled and settings.deepseek_api_key)
    return ai_providers.resolve(db, user) is not None


def _require_enabled(db: Session, user: User | None) -> ai_providers.AIConfig:
    cfg = ai_providers.resolve(db, user)
    if cfg is None:
        raise AppError(
            errors.AI_DISABLED,
            "还没有配置 AI 模型，请先填入自己的 API Key",
            data={"enabled": False},
        )
    return cfg


def input_hash(*parts: Any) -> str:
    raw = "|".join("" if p is None else str(p) for p in parts)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def _call_model(
    messages: list[dict[str, str]], cfg: ai_providers.AIConfig
) -> tuple[str, dict[str, Any] | None, int]:
    """返回 (文本, usage, 耗时 ms)；失败抛 AppError。"""
    url = f"{cfg.base_url}/chat/completions"
    payload = {
        "model": cfg.model,
        "messages": messages,
        "temperature": 0.3,
        "stream": False,
    }
    headers = {"Content-Type": "application/json"}
    if cfg.api_key:
        headers["Authorization"] = f"Bearer {cfg.api_key}"
    started = time.perf_counter()
    last_error: AppError | None = None

    for attempt in range(2):  # 首次 + 重试 1 次
        try:
            with httpx.Client(timeout=cfg.timeout) as client:
                resp = client.post(url, json=payload, headers=headers)
            if resp.status_code in _RETRYABLE_STATUS:
                last_error = AppError(
                    errors.AI_UPSTREAM_LIMITED
                    if resp.status_code == 429
                    else errors.AI_FAILED,
                    "AI 服务繁忙，请稍后再试",
                )
                if attempt == 0:
                    continue
                raise last_error
            resp.raise_for_status()
            body = resp.json()
            text = (
                body.get("choices", [{}])[0].get("message", {}).get("content", "") or ""
            ).strip()
            usage = body.get("usage")
            latency = int((time.perf_counter() - started) * 1000)
            if not text:
                raise AppError(errors.AI_FAILED, "AI 返回内容为空")
            return text, usage, latency
        except httpx.TimeoutException as exc:
            last_error = AppError(errors.AI_TIMEOUT, "AI 服务响应超时")
            if attempt == 0:
                continue
            raise last_error from exc
        except httpx.HTTPError as exc:
            last_error = AppError(errors.AI_FAILED, "AI 服务暂时不可用")
            if attempt == 0:
                continue
            raise last_error from exc

    raise last_error or AppError(errors.AI_FAILED, "AI 服务暂时不可用")


def _tokens(usage: dict[str, Any] | None, key: str) -> int | None:
    if not isinstance(usage, dict):
        return None
    value = usage.get(key)
    return int(value) if isinstance(value, (int, float)) else None


def synopsis_summary(
    db: Session,
    *,
    anime_id: int | None,
    force: bool = False,
    user: User | None = None,
    user_id: int | None = None,
) -> dict:
    cfg = _require_enabled(db, user)
    if anime_id is None:
        raise errors.invalid("请选择番剧")
    anime = animes_repo.get(db, int(anime_id))
    if anime is None:
        raise errors.not_found("番剧不存在")
    if not anime.synopsis:
        raise AppError(errors.AI_FAILED, "该番剧暂无可摘要的简介")

    # 模型也进 hash：换了服务商/模型就不会复用上一家的输出
    digest = input_hash(cfg.provider, cfg.model, anime.id, anime.synopsis)
    if not force:
        cached = ai_repo.find_cached(
            db, scene=SCENE_SUMMARY, prompt_version=PROMPT_VERSION, input_hash=digest
        )
        if cached and cached.result_text:
            return {
                "anime_id": anime.id,
                "summary": cached.result_text,
                "cached": True,
                "model": cached.model,
            }

    prompt = SYNOPSIS_SUMMARY.format(title=anime.title, synopsis=anime.synopsis[:2000])
    text, usage, latency = _call_model([{"role": "user", "content": prompt}], cfg)
    ai_repo.record(
        db,
        scene=SCENE_SUMMARY,
        prompt_version=PROMPT_VERSION,
        input_hash=digest,
        model=cfg.model,
        status="success",
        result_text=text,
        user_id=user_id,
        request_tokens=_tokens(usage, "prompt_tokens"),
        response_tokens=_tokens(usage, "completion_tokens"),
        latency_ms=latency,
    )
    db.commit()
    return {
        "anime_id": anime.id,
        "summary": text,
        "cached": False,
        "model": cfg.model,
    }


def recommend_reason(
    db: Session,
    user: User,
    *,
    anime_id: int | None,
    seed_track_id: int | None = None,
) -> dict:
    cfg = _require_enabled(db, user)
    if anime_id is None:
        raise errors.invalid("请选择番剧")
    target = animes_repo.get(db, int(anime_id))
    if target is None:
        raise errors.not_found("番剧不存在")

    seed_track = None
    if seed_track_id is not None:
        seed_track = tracks_repo.get(db, user.id, int(seed_track_id))
        if seed_track is None:
            raise errors.not_found("追番记录不存在")
    else:
        rows = tracks_repo.watching_with_anime(db, user.id)
        if rows:
            seed_track = rows[0][0]
    if seed_track is None:
        raise errors.invalid("请先加入至少一部追番，再生成推荐理由")

    seed_anime = animes_repo.get(db, seed_track.anime_id)
    if seed_anime is None:
        raise errors.not_found("番剧不存在")

    tags = animes_repo.tags_map(db, [target.id]).get(target.id, [])
    digest = input_hash(cfg.provider, cfg.model, seed_anime.id, target.id, ",".join(tags))
    cached = ai_repo.find_cached(
        db, scene=SCENE_REASON, prompt_version=PROMPT_VERSION, input_hash=digest
    )
    if cached and cached.result_text:
        reason = cached.result_text
        hit = True
    else:
        prompt = RECOMMEND_REASON.format(
            based_on=seed_anime.title,
            title=target.title,
            synopsis=(target.synopsis or "")[:1000],
            tags="、".join(tags) or "无",
        )
        reason, usage, latency = _call_model([{"role": "user", "content": prompt}], cfg)
        ai_repo.record(
            db,
            scene=SCENE_REASON,
            prompt_version=PROMPT_VERSION,
            input_hash=digest,
            model=cfg.model,
            status="success",
            result_text=reason,
            user_id=user.id,
            request_tokens=_tokens(usage, "prompt_tokens"),
            response_tokens=_tokens(usage, "completion_tokens"),
            latency_ms=latency,
        )
        db.commit()
        hit = False

    return {
        "anime_id": target.id,
        "reason": reason,
        "based_on": {"anime_id": seed_anime.id, "title": seed_anime.title},
        "cached": hit,
    }


def _parse_interpretation(text: str) -> dict | None:
    raw = text.strip()
    if raw.startswith("```"):
        raw = raw.strip("`")
        raw = raw.split("\n", 1)[-1] if "\n" in raw else raw
    start, end = raw.find("{"), raw.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(raw[start : end + 1])
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    tags = data.get("tags") or []
    return {
        "q": str(data.get("q") or "").strip(),
        "tags": [str(t).strip() for t in tags if str(t).strip()][:3],
        "year_from": data.get("year_from") if isinstance(data.get("year_from"), int) else None,
        "type": data.get("type") if data.get("type") in {"tv", "movie", "ova"} else None,
    }


def chat_search(
    db: Session,
    *,
    query: str,
    page: int = 1,
    page_size: int = 20,
    user: User | None = None,
    user_id: int | None = None,
) -> dict:
    cfg = _require_enabled(db, user)
    query = (query or "").strip()
    if not query:
        raise errors.invalid("请输入想要找的番剧")

    tag_names = [name for _, name, _ in animes_repo.filter_options(db)["tags"]]
    digest = input_hash(cfg.provider, cfg.model, query, ",".join(tag_names[:60]))
    cached = ai_repo.find_cached(
        db, scene=SCENE_SEARCH, prompt_version=PROMPT_VERSION, input_hash=digest
    )

    interpreted: dict | None = None
    if cached and cached.result_text:
        interpreted = _parse_interpretation(cached.result_text)
    if interpreted is None:
        prompt = SEARCH_INTERPRET.format(
            tag_names="、".join(tag_names[:60]) or "无", query=query
        )
        text, usage, latency = _call_model([{"role": "user", "content": prompt}], cfg)
        interpreted = _parse_interpretation(text)
        ai_repo.record(
            db,
            scene=SCENE_SEARCH,
            prompt_version=PROMPT_VERSION,
            input_hash=digest,
            model=cfg.model,
            status="success" if interpreted else "failed",
            result_text=text,
            error_code=None if interpreted else str(errors.AI_UNPARSABLE),
            user_id=user_id,
            request_tokens=_tokens(usage, "prompt_tokens"),
            response_tokens=_tokens(usage, "completion_tokens"),
            latency_ms=latency,
        )
        db.commit()

    if interpreted is None:
        # 模型输出不可解析 → 前端退回普通关键词搜索
        return {
            "interpreted": {"q": query, "tags": [], "year_from": None, "type": None},
            "items": [],
            "fallback": True,
            "page": 1,
            "page_size": page_size,
            "code": errors.AI_UNPARSABLE,
        }

    items, total, _hot = animes_repo.list_animes(
        db,
        q=interpreted["q"] or None,
        tag_names=interpreted["tags"] or None,
        year=None,
        status=None,
        page=max(1, int(page or 1)),
        page_size=min(max(1, int(page_size or 20)), 100),
    )
    if interpreted.get("year_from"):
        items = [a for a in items if (a.broadcast_year or 0) >= interpreted["year_from"]]
    if interpreted.get("type"):
        items = [a for a in items if a.type == interpreted["type"]]

    tags_map = animes_repo.tags_map(db, [a.id for a in items])
    return {
        "interpreted": interpreted,
        "items": [anime_dto(a, tags_map.get(a.id, [])) for a in items],
        "fallback": False,
        "page": max(1, int(page or 1)),
        "page_size": min(max(1, int(page_size or 20)), 100),
        "total": total,
    }


# ---------------------------------------------------------------------------
# 口味画像 + 整批推荐（GET 追番记录 -> 归纳偏好 -> 从库里挑候选 -> 模型写总结与理由）
#
# 与 recommend_reason 的区别：那个是「给某一部番写理由」，这个是「看整个人的画像，
# 推荐一批他没追过的番」。两者共用 ai_generations 的 scene 枚举（CHECK 约束里只有
# 三个值，加值要重建表），靠 prompt_version 区分，缓存键不会串。
# ---------------------------------------------------------------------------

SCENE_TASTE = SCENE_REASON
_TASTE_PROMPT_VERSION = TASTE_PROMPT_VERSION


def _year_like(name: str) -> bool:
    """过滤掉「2023」「2023年10月」这类年份标签，它们对口味归纳没有意义。"""
    return bool(name) and name[0].isdigit()


# 格式/来源类标签对「口味」没有信息量，进画像只会变成噪音
_TASTE_BLOCKED_TAGS = {
    "TV", "剧场版", "OVA", "动画电影", "WEB", "真人版",
    "新海誠", "新海诚", "芳文社",
}
# 同一维度的两种写法合并计数，避免 image 里出现两个近义 chip
_TASTE_TAG_ALIAS = {"漫改": "漫画改"}


def _taste_tag(name: str) -> str | None:
    """把原始标签归一成画像用的标签名；不值得进画像的返回 None。"""
    tag = _TASTE_TAG_ALIAS.get(name, name)
    if not tag or _year_like(tag) or tag in _TASTE_BLOCKED_TAGS:
        return None
    return tag


def _pick_candidates(
    db: Session, *, top_tags: list[str], watched_ids: set[int], limit: int, skip: int = 0
) -> list:
    """优先挑「命中偏好标签 + 高分」的未追番，不够再拿全库高分补齐。

    skip 用于「换一批」：在候选池里按顺序轮换起点（循环取），
    这样每次换一批拿到的是池子里下一档的番，而不是同 5 部重写理由。
    """
    pool: list = []
    seen: set[int] = set()
    if top_tags:
        items, _total, _hot = animes_repo.list_animes(
            db, tag_names=top_tags[:3], sort=animes_repo.SORT_SCORE, page=1, page_size=60
        )
        for a in items:
            if a.id in watched_ids or a.id in seen:
                continue
            seen.add(a.id)
            pool.append(a)
    if len(pool) < limit * 2:
        items, _total, _hot = animes_repo.list_animes(
            db, sort=animes_repo.SORT_SCORE, page=1, page_size=60
        )
        for a in items:
            if a.id in watched_ids or a.id in seen:
                continue
            seen.add(a.id)
            pool.append(a)
    if not pool:
        return []
    if skip > 0:
        cut = skip % len(pool)
        pool = pool[cut:] + pool[:cut]
    return pool[:limit]


def _parse_taste(text: str, expected: int) -> dict | None:
    raw = (text or "").strip()
    if raw.startswith("```"):
        raw = raw.strip("`")
        raw = raw.split("\n", 1)[-1] if "\n" in raw else raw
    start, end = raw.find("{"), raw.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(raw[start : end + 1])
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    summary = str(data.get("summary") or "").strip()
    raw_reasons = data.get("reasons")
    if not isinstance(raw_reasons, list):
        return None
    reasons = [str(r).strip() for r in raw_reasons if str(r).strip()]
    if not summary or not reasons:
        return None
    # 条数对不上时按顺序截断/补齐，避免整段结果作废
    reasons = reasons[:expected]
    return {"summary": summary, "reasons": reasons}


def taste_recommend(
    db: Session,
    user: User,
    *,
    limit: int = 5,
    page: int = 1,
    force: bool = False,
) -> dict:
    """按用户整体追番画像生成口味总结 + 一批未追番的推荐理由。

    page 用于「换一批」：在候选池里往后轮换起点，换批时换的是番而不只是文案。
    模型只负责写文字，推荐哪几部由数据库查询决定（与 SEARCH_INTERPRET 同一原则）。
    """
    cfg = _require_enabled(db, user)
    limit = max(1, min(int(limit or 5), 8))
    page = max(1, int(page or 1))

    done_rows = tracks_repo.completed_rows(db, user.id)[:10]
    watching_rows = tracks_repo.watching_with_anime(db, user.id)
    wanted_rows, _wanted_total = tracks_repo.list_tracks(
        db, user.id, status="wanted", page=1, page_size=10
    )

    if not done_rows and not watching_rows and not wanted_rows:
        raise errors.invalid("先加入至少一部追番，再来生成推荐")

    profile_animes = (
        [a for _, a in done_rows]
        + [a for _, a in watching_rows]
        + [a for _, a in wanted_rows]
    )
    profile_tags = animes_repo.tags_map(db, [a.id for a in profile_animes])

    weights: Counter = Counter()
    for anime in profile_animes:
        for tag in profile_tags.get(anime.id, []):
            name = _taste_tag(tag)
            if name is None:
                continue
            weights[name] += 1
    top_tags = [name for name, _ in weights.most_common(6)]

    # 已追过的一律排除（含想看 / 弃番），推荐只给没接触过的
    tracked_ids: set[int] = {a.id for _, a in wanted_rows}
    tracked_ids |= tracks_repo.watched_anime_ids(db, user.id)
    tracked_ids |= {a.id for _, a in done_rows}
    tracked_ids |= {a.id for _, a in watching_rows}

    candidates = _pick_candidates(
        db, top_tags=top_tags, watched_ids=tracked_ids, limit=limit, skip=(page - 1) * limit
    )
    if not candidates:
        raise errors.invalid("库里暂时没有可推荐的番剧，先同步一些数据再试")

    candidate_tags = animes_repo.tags_map(db, [a.id for a in candidates])
    digest = input_hash(
        user.id,
        cfg.provider,
        cfg.model,
        _TASTE_PROMPT_VERSION,
        ",".join(str(a.id) for a in candidates),
        ",".join(top_tags),
        len(done_rows),
        len(watching_rows),
    )

    cached = ai_repo.find_cached(
        db, scene=SCENE_TASTE, prompt_version=_TASTE_PROMPT_VERSION, input_hash=digest
    )
    parsed = None
    hit = False
    if cached and cached.result_text and not force:
        parsed = _parse_taste(cached.result_text, len(candidates))
        hit = parsed is not None

    if parsed is None:
        def _brief(anime) -> str:
            tags = "、".join(candidate_tags.get(anime.id, [])[:3]) or "无"
            score = f"{anime.score:.1f}" if anime.score is not None else "暂无评分"
            synopsis = (anime.synopsis or "").replace("\n", " ")[:120]
            return f"- 《{anime.title}》｜评分 {score}｜标签：{tags}｜简介：{synopsis or '无'}"

        prompt = TASTE_RECOMMEND.format(
            candidate_count=len(candidates),
            completed="、".join(a.title for a in (x for _, x in done_rows)) or "无",
            watching="、".join(a.title for a in (x for _, x in watching_rows)) or "无",
            wanted="、".join(a.title for a in (x for _, x in wanted_rows)) or "无",
            candidates="\n".join(_brief(a) for a in candidates),
        )
        text, usage, latency = _call_model([{"role": "user", "content": prompt}], cfg)
        parsed = _parse_taste(text, len(candidates))
        ai_repo.record(
            db,
            scene=SCENE_TASTE,
            prompt_version=_TASTE_PROMPT_VERSION,
            input_hash=digest,
            model=cfg.model,
            status="success" if parsed else "failed",
            result_text=text,
            error_code=None if parsed else str(errors.AI_UNPARSABLE),
            user_id=user.id,
            request_tokens=_tokens(usage, "prompt_tokens"),
            response_tokens=_tokens(usage, "completion_tokens"),
            latency_ms=latency,
        )
        db.commit()

    if parsed is None:
        # 模型输出不可解析 -> 用规则兜底，页面不至于空白
        topic = "、".join(top_tags[:3]) or "多种题材"
        parsed = {
            "summary": f"你最近看的作品集中在{topic}方向，口味偏好已经比较稳定，可以从同类里挑还没看过的接着补。",
            "reasons": [],
        }

    items = []
    for index, anime in enumerate(candidates):
        tags = candidate_tags.get(anime.id, [])
        reason = (
            parsed["reasons"][index]
            if index < len(parsed["reasons"])
            else f"与你常看的「{tags[0]}」题材接近，可以接着看。" if tags else "评分在库里靠前，可以试试。"
        )
        item = anime_dto(anime, tags)
        item["reason"] = reason
        items.append(item)

    return {
        "summary": parsed["summary"],
        "top_tags": top_tags,
        "profile": {
            "completed": len(done_rows),
            "watching": len(watching_rows),
            "wanted": len(wanted_rows),
        },
        "items": items,
        "cached": hit,
        "model": cfg.model,
    }