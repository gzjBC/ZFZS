"""项目内看番接口。"""

from fastapi import APIRouter, Depends, Path, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core.db import get_db
from app.core.errors import ok
from app.core.ratelimit import enforce
from app.models.entities import User
from app.services import media

router = APIRouter(prefix="/media")
_FILE_HEADERS = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}


class SourceIn(BaseModel):
    source: str = Field(min_length=1, max_length=500)


class EpisodeIn(BaseModel):
    candidate_token: str = Field(min_length=1, max_length=32_768)


class ProgressIn(BaseModel):
    position_ms: int = Field(ge=0, le=31_536_000_000)
    revision: int = Field(ge=0)


def access(user: User = Depends(get_current_user)) -> int:
    media.require_access(user.id)
    return media.library_owner_id(user.id)


def viewer_id(user: User = Depends(get_current_user)) -> int:
    return user.id


@router.get("/animes/{anime_id}")
def library(
    anime_id: int,
    user_id: int = Depends(access),
    progress_user: int = Depends(viewer_id),
    db: Session = Depends(get_db),
):
    return ok(media.library(db, user_id, anime_id, progress_user))


@router.put("/animes/{anime_id}/source")
def bind_source(
    anime_id: int, payload: SourceIn, user_id: int = Depends(access), db: Session = Depends(get_db)
):
    return ok(media.bind_source(db, user_id, anime_id, payload.source))


@router.get("/animes/{anime_id}/resources")
def resources(anime_id: int, user_id: int = Depends(access), db: Session = Depends(get_db)):
    return ok(media.resources(db, user_id, anime_id))


@router.post("/animes/{anime_id}/source/discover")
def discover_source(
    anime_id: int,
    user_id: int = Depends(access),
    progress_user: int = Depends(viewer_id),
    db: Session = Depends(get_db),
):
    enforce(f"mikan-source:{progress_user}", 12)
    return ok(media.discover_source(db, user_id, anime_id))


@router.get("/animes/{anime_id}/candidates")
def candidates(
    anime_id: int,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    user_id: int = Depends(access),
    db: Session = Depends(get_db),
):
    return ok(media.candidates(db, user_id, anime_id, page, page_size))


@router.put("/animes/{anime_id}/episodes/{episode_no}")
def attach(
    anime_id: int,
    payload: EpisodeIn,
    episode_no: int = Path(ge=1, le=100_000),
    user_id: int = Depends(access),
    db: Session = Depends(get_db),
):
    return ok(media.attach(db, user_id, anime_id, episode_no, payload.candidate_token))


@router.head("/episodes/{episode_id}/video", include_in_schema=False)
@router.get("/episodes/{episode_id}/video", response_class=FileResponse)
def video(episode_id: int, user_id: int = Depends(access), db: Session = Depends(get_db)):
    path, info = media.locate(db, user_id, episode_id)
    return FileResponse(path, media_type="video/mp4", headers=_FILE_HEADERS, stat_result=info)


@router.get("/episodes/{episode_id}/subtitle", response_class=FileResponse)
def subtitle(episode_id: int, user_id: int = Depends(access), db: Session = Depends(get_db)):
    path, info = media.locate(db, user_id, episode_id, subtitle=True)
    return FileResponse(path, media_type="text/vtt", headers=_FILE_HEADERS, stat_result=info)


@router.put("/episodes/{episode_id}/progress")
def save_progress(
    episode_id: int,
    payload: ProgressIn,
    user_id: int = Depends(access),
    progress_user: int = Depends(viewer_id),
    db: Session = Depends(get_db),
):
    return ok(
        media.save_progress(
            db, user_id, episode_id, payload.position_ms, payload.revision, progress_user
        )
    )
