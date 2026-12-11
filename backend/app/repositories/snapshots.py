"""热门榜快照与同步任务仓储。"""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.timeutil import now_iso
from app.models.entities import SyncJob, WeeklyHotSnapshot


def latest_snapshot_date(db: Session) -> str | None:
    return db.scalar(select(func.max(WeeklyHotSnapshot.snapshot_date)))


def snapshot_rows(db: Session, snapshot_date: str) -> list[WeeklyHotSnapshot]:
    return list(
        db.scalars(
            select(WeeklyHotSnapshot)
            .where(WeeklyHotSnapshot.snapshot_date == snapshot_date)
            .order_by(WeeklyHotSnapshot.rank_no.asc())
        ).all()
    )


def replace_snapshot(db: Session, snapshot_date: str, rows: list[tuple[int, int]]) -> None:
    """rows = [(anime_id, track_count_7d)]，按传入顺序作为 rank。"""
    for old in db.scalars(
        select(WeeklyHotSnapshot).where(WeeklyHotSnapshot.snapshot_date == snapshot_date)
    ).all():
        db.delete(old)
    db.flush()
    ts = now_iso()
    for index, (anime_id, count) in enumerate(rows, start=1):
        db.add(
            WeeklyHotSnapshot(
                snapshot_date=snapshot_date,
                anime_id=anime_id,
                rank_no=index,
                track_count_7d=int(count),
                created_at=ts,
            )
        )
    db.flush()


def last_sync_success_at(db: Session) -> str | None:
    return db.scalar(
        select(func.max(SyncJob.finished_at)).where(SyncJob.status.in_(["success", "partial"]))
    )


def create_job(db: Session, provider: str, job_type: str) -> SyncJob:
    ts = now_iso()
    job = SyncJob(
        provider=provider,
        job_type=job_type,
        status="running",
        started_at=ts,
        created_at=ts,
    )
    db.add(job)
    db.flush()
    return job


def finish_job(
    db: Session,
    job: SyncJob,
    *,
    status: str,
    fetched_count: int = 0,
    updated_count: int = 0,
    error_message: str | None = None,
) -> None:
    job.status = status
    job.fetched_count = fetched_count
    job.updated_count = updated_count
    job.finished_at = now_iso()
    job.error_message = error_message
    db.flush()