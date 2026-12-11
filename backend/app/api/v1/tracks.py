"""追番管理：API-15 ~ API-20。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core.db import get_db
from app.core.errors import ok
from app.models.entities import User
from app.schemas.requests import TrackCreateIn, TrackPatchIn
from app.services import tracks as tracks_service

router = APIRouter()


@router.post("/tracks")
def add_track(
    payload: TrackCreateIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return ok(tracks_service.add(db, user, payload))


@router.get("/tracks")
def list_tracks(
    status: str = Query(default="all"),
    q: str | None = Query(default=None),
    sort: str = Query(default="updated"),
    page: int = Query(default=1),
    page_size: int = Query(default=20),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return ok(
        tracks_service.list_tracks(
            db, user, status=status, q=q, sort=sort, page=page, page_size=page_size
        )
    )


@router.get("/tracks/completed")
def completed_tracks(
    year: int | None = Query(default=None),
    page: int = Query(default=1),
    page_size: int = Query(default=20),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return ok(
        tracks_service.completed(db, user, year=year, page=page, page_size=page_size)
    )


@router.get("/tracks/{track_id}")
def track_detail(
    track_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return ok(tracks_service.get_one(db, user, track_id))


@router.patch("/tracks/{track_id}")
def patch_track(
    track_id: int,
    payload: TrackPatchIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return ok(tracks_service.update(db, user, track_id, payload))


@router.delete("/tracks/{track_id}")
def delete_track(
    track_id: int,
    version: int | None = Query(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return ok(tracks_service.delete(db, user, track_id, version))