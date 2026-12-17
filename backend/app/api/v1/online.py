"""在线看番（M7）接口。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Path, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core import errors
from app.core.config import settings
from app.core.db import get_db
from app.core.errors import AppError, ok
from app.core.ratelimit import enforce
from app.models.entities import User
from app.services import online, online_proxy

router = APIRouter(prefix="/online")


class RuleImportIn(BaseModel):
    rules: list[dict[str, Any]] = Field(min_length=1, max_length=50)


class RulePatchIn(BaseModel):
    enabled: bool


class KeywordIn(BaseModel):
    keyword: str = Field(min_length=1, max_length=100)


class SearchAllIn(BaseModel):
    keyword: str = Field(min_length=1, max_length=100)
    limit: int = Field(default=6, ge=1, le=20)


class ProbeItem(BaseModel):
    rule_id: int = Field(ge=1)
    url: str = Field(min_length=1, max_length=2048)
    title: str = Field(default="", max_length=200)


class ProbeIn(BaseModel):
    anime_id: int = Field(ge=1)
    items: list[ProbeItem] = Field(min_length=1, max_length=8)


class BindingIn(BaseModel):
    rule_id: int = Field(ge=1)
    entry_url: str = Field(min_length=1, max_length=2048)
    entry_title: str = Field(min_length=1, max_length=200)


class ResolveIn(BaseModel):
    manual_url: str | None = Field(default=None, min_length=1, max_length=2048)
    refresh: bool = False


class ProgressIn(BaseModel):
    rule_id: int | None = Field(default=None, ge=1)
    position_ms: int = Field(ge=0, le=31_536_000_000)
    duration_ms: int | None = Field(default=None, ge=0)
    revision: int = Field(ge=0)


def _effective_owner() -> int:
    return settings.online_owner_user_id or settings.media_owner_user_id


def _enabled() -> bool:
    return bool(settings.online_enabled and _effective_owner())


def manager(user: User = Depends(get_current_user)) -> User:
    if user.id != _effective_owner():
        raise errors.not_found("资源不存在")
    if not _enabled():
        raise AppError(errors.ONLINE_DISABLED)
    return user


def viewer(user: User = Depends(get_current_user)) -> User:
    allowed = user.id == _effective_owner() or settings.online_view_scope == "all"
    if not allowed:
        raise errors.not_found("资源不存在")
    if not _enabled():
        raise AppError(errors.ONLINE_DISABLED)
    return user


@router.get("/rules")
def list_rules(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    user: User = Depends(viewer),
    db: Session = Depends(get_db),
):
    return ok(online.list_rules(db, user.id, page, page_size))


@router.post("/rules/import")
def import_rules(
    payload: RuleImportIn,
    user: User = Depends(manager),
    db: Session = Depends(get_db),
):
    return ok(online.import_rules(db, user.id, payload.rules))


@router.get("/rules/{rule_id}")
def get_rule(
    rule_id: int = Path(ge=1),
    user: User = Depends(manager),
    db: Session = Depends(get_db),
):
    return ok(online.get_rule(db, user.id, rule_id))


@router.patch("/rules/{rule_id}")
def patch_rule(
    payload: RulePatchIn,
    rule_id: int = Path(ge=1),
    user: User = Depends(manager),
    db: Session = Depends(get_db),
):
    return ok(online.set_rule_enabled(db, user.id, rule_id, payload.enabled))


@router.delete("/rules/{rule_id}")
def delete_rule(
    rule_id: int = Path(ge=1),
    user: User = Depends(manager),
    db: Session = Depends(get_db),
):
    return ok(online.delete_rule(db, user.id, rule_id))


@router.post("/rules/{rule_id}/test")
def test_rule(
    payload: KeywordIn,
    rule_id: int = Path(ge=1),
    user: User = Depends(manager),
    db: Session = Depends(get_db),
):
    enforce(f"online-test:{user.id}", settings.online_rate_limit)
    try:
        data = online.search(db, user.id, rule_id, payload.keyword, allow_disabled=True)
    except AppError as exc:
        online.record_test(db, user.id, rule_id, False, exc.message)
        raise
    online.record_test(db, user.id, rule_id, True, "")
    data.pop("rule_id", None)
    return ok(data)


@router.post("/rules/{rule_id}/search")
def search_rule(
    payload: KeywordIn,
    rule_id: int = Path(ge=1),
    user: User = Depends(viewer),
    db: Session = Depends(get_db),
):
    enforce(f"online-search:{user.id}", settings.online_rate_limit)
    return ok(online.search(db, user.id, rule_id, payload.keyword))


@router.post("/search-all")
def search_all_rules(
    payload: SearchAllIn,
    user: User = Depends(viewer),
    db: Session = Depends(get_db),
):
    enforce(f"online-search-all:{user.id}", settings.online_rate_limit)
    return ok(online.search_all(db, user.id, payload.keyword, limit=payload.limit))


@router.post("/probe")
def probe_sources(
    payload: ProbeIn,
    user: User = Depends(viewer),
    db: Session = Depends(get_db),
):
    enforce(f"online-probe:{user.id}", settings.online_rate_limit)
    return ok(
        online.probe_sources(
            db,
            user.id,
            payload.anime_id,
            [item.model_dump() for item in payload.items],
        )
    )


@router.put("/animes/{anime_id}/binding")
def bind(
    payload: BindingIn,
    anime_id: int = Path(ge=1),
    user: User = Depends(viewer),
    db: Session = Depends(get_db),
):
    enforce(f"online-bind:{user.id}", settings.online_rate_limit)
    return ok(
        online.bind(
            db, user.id, anime_id, payload.rule_id, payload.entry_url, payload.entry_title
        )
    )


@router.delete("/animes/{anime_id}/binding")
def unbind(
    anime_id: int = Path(ge=1),
    user: User = Depends(viewer),
    db: Session = Depends(get_db),
):
    return ok(online.delete_binding(db, user.id, anime_id))


@router.get("/animes/{anime_id}")
def get_view(
    anime_id: int = Path(ge=1),
    refresh: int = Query(default=0, ge=0, le=1),
    road: int | None = Query(default=None, ge=0, le=1000),
    user: User = Depends(viewer),
    db: Session = Depends(get_db),
):
    return ok(online.get_view(db, user.id, anime_id, refresh=bool(refresh), road=road))


@router.post("/animes/{anime_id}/episodes/{episode_key}/resolve")
def resolve(
    payload: ResolveIn,
    anime_id: int = Path(ge=1),
    episode_key: str = Path(min_length=1, max_length=80),
    user: User = Depends(viewer),
    db: Session = Depends(get_db),
):
    enforce(f"online-resolve:{user.id}", settings.online_rate_limit)
    return ok(online.resolve(db, user.id, anime_id, episode_key, payload.manual_url, refresh=payload.refresh))


@router.put("/animes/{anime_id}/episodes/{episode_key}/progress")
def save_progress(
    payload: ProgressIn,
    anime_id: int = Path(ge=1),
    episode_key: str = Path(min_length=1, max_length=80),
    user: User = Depends(viewer),
    db: Session = Depends(get_db),
):
    return ok(
        online.save_progress(
            db,
            user.id,
            anime_id,
            episode_key,
            payload.position_ms,
            payload.duration_ms,
            payload.revision,
            rule_id=payload.rule_id,
        )
    )


@router.head("/play/{token}", include_in_schema=False)
@router.get("/play/{token}")
async def play(
    request: Request,
    token: str = Path(min_length=8, max_length=8192),
    user: User = Depends(viewer),
):
    return await online_proxy.serve(
        token,
        user.id,
        method=request.method,
        range_header=request.headers.get("range"),
    )
