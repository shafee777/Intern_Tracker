"""Phase 5 personal application tracking service and audit trail."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Iterable

from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload

from intern_tracker.db.models import Job, JobApplication, JobApplicationHistory

APPLICATION_STATUSES: tuple[str, ...] = (
    "SAVED",
    "APPLIED",
    "INTERVIEW",
    "OFFER",
    "REJECTED",
    "SKIPPED",
)
PIPELINE_HIDDEN_FROM_DISCOVERY: frozenset[str] = frozenset(
    {"APPLIED", "INTERVIEW", "OFFER", "REJECTED", "SKIPPED"}
)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _parse_job_uuid(job_id: str | uuid.UUID) -> uuid.UUID:
    if isinstance(job_id, uuid.UUID):
        return job_id
    try:
        return uuid.UUID(str(job_id).strip())
    except ValueError as exc:
        raise ValueError(f"Invalid job_id UUID: '{job_id}'") from exc


def validate_application_status(status: str) -> str:
    normalized = (status or "").strip().upper()
    if normalized not in APPLICATION_STATUSES:
        allowed = ", ".join(APPLICATION_STATUSES)
        raise ValueError(f"Invalid application status '{status}'. Allowed: {allowed}")
    return normalized


class ApplicationRecord(BaseModel):
    """Serialized state of a tracked job application."""

    application_id: str
    job_id: str
    status: str
    notes: str | None = None
    applied_url: str | None = None
    resume_version: str | None = None
    saved_at: datetime | None = None
    applied_at: datetime | None = None
    last_status_changed_at: datetime
    created_at: datetime
    updated_at: datetime


class ApplicationHistoryEntry(BaseModel):
    """Single status transition event for an application."""

    history_id: str
    application_id: str
    job_id: str
    previous_status: str | None = None
    new_status: str
    notes: str | None = None
    changed_at: datetime


class TrackedJobRecord(BaseModel):
    """Application record enriched with job and company details for pipeline views."""

    application: ApplicationRecord
    company_id: str
    company_name: str
    title: str
    location: str | None = None
    country: str | None = None
    employment_type: str
    experience_level: str
    role_family: str
    lifecycle_state: str
    apply_url: str | None = None
    published_at: datetime | None = None


class PipelineSummary(BaseModel):
    """Aggregated counts across all tracked application statuses."""

    total_tracked: int = 0
    counts: dict[str, int] = Field(
        default_factory=lambda: {status: 0 for status in APPLICATION_STATUSES}
    )


def _to_application_record(row: JobApplication) -> ApplicationRecord:
    return ApplicationRecord(
        application_id=str(row.application_id),
        job_id=str(row.job_id),
        status=row.status,
        notes=row.notes,
        applied_url=row.applied_url,
        resume_version=row.resume_version,
        saved_at=row.saved_at,
        applied_at=row.applied_at,
        last_status_changed_at=row.last_status_changed_at,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


class JobApplicationService:
    """Service layer for managing per-job application statuses, notes, and history."""

    def upsert_status(
        self,
        session: Session,
        job_id: str | uuid.UUID,
        *,
        status: str,
        notes: str | None = None,
        applied_url: str | None = None,
        resume_version: str | None = None,
    ) -> ApplicationRecord:
        job_uuid = _parse_job_uuid(job_id)
        normalized_status = validate_application_status(status)

        job = session.scalar(select(Job).where(Job.id == job_uuid))
        if job is None:
            raise LookupError(f"Job '{job_uuid}' not found.")

        now = utcnow()
        clean_notes = notes.strip() if isinstance(notes, str) and notes.strip() else None
        clean_url = (
            applied_url.strip()
            if isinstance(applied_url, str) and applied_url.strip()
            else (job.application_url or job.job_url)
        )
        clean_resume = (
            resume_version.strip()
            if isinstance(resume_version, str) and resume_version.strip()
            else None
        )

        existing = session.scalar(
            select(JobApplication).where(JobApplication.job_id == job_uuid)
        )
        if existing is None:
            app_row = JobApplication(
                job_id=job_uuid,
                status=normalized_status,
                notes=clean_notes,
                applied_url=clean_url,
                resume_version=clean_resume,
                saved_at=now if normalized_status == "SAVED" else None,
                applied_at=now if normalized_status == "APPLIED" else None,
                last_status_changed_at=now,
                created_at=now,
                updated_at=now,
            )
            session.add(app_row)
            session.flush()
            session.add(
                JobApplicationHistory(
                    application_id=app_row.application_id,
                    job_id=job_uuid,
                    previous_status=None,
                    new_status=normalized_status,
                    notes=clean_notes,
                    changed_at=now,
                )
            )
            session.flush()
            return _to_application_record(app_row)

        prev_status = existing.status
        prev_notes = existing.notes
        existing.status = normalized_status
        if notes is not None:
            existing.notes = clean_notes
        if applied_url is not None:
            existing.applied_url = clean_url
        if resume_version is not None:
            existing.resume_version = clean_resume
        if normalized_status == "SAVED" and existing.saved_at is None:
            existing.saved_at = now
        if normalized_status == "APPLIED" and existing.applied_at is None:
            existing.applied_at = now
        if prev_status != normalized_status:
            existing.last_status_changed_at = now
        existing.updated_at = now

        if prev_status != normalized_status or (notes is not None and prev_notes != existing.notes):
            latest_hist_ts = session.scalar(
                select(func.max(JobApplicationHistory.changed_at)).where(
                    JobApplicationHistory.application_id == existing.application_id
                )
            )
            hist_ts = now
            if latest_hist_ts is not None:
                cmp_latest = (
                    latest_hist_ts.replace(tzinfo=timezone.utc)
                    if latest_hist_ts.tzinfo is None
                    else latest_hist_ts.astimezone(timezone.utc)
                )
                if hist_ts <= cmp_latest:
                    hist_ts = cmp_latest + timedelta(microseconds=1)
            session.add(
                JobApplicationHistory(
                    application_id=existing.application_id,
                    job_id=job_uuid,
                    previous_status=prev_status,
                    new_status=normalized_status,
                    notes=existing.notes,
                    changed_at=hist_ts,
                )
            )
        session.flush()
        return _to_application_record(existing)

    def remove_tracking(self, session: Session, job_id: str | uuid.UUID) -> bool:
        job_uuid = _parse_job_uuid(job_id)
        existing = session.scalar(
            select(JobApplication).where(JobApplication.job_id == job_uuid)
        )
        if existing is None:
            return False
        session.delete(existing)
        session.flush()
        return True

    def get_by_job_id(
        self, session: Session, job_id: str | uuid.UUID
    ) -> ApplicationRecord | None:
        job_uuid = _parse_job_uuid(job_id)
        row = session.scalar(select(JobApplication).where(JobApplication.job_id == job_uuid))
        return _to_application_record(row) if row is not None else None

    def get_status_map(
        self, session: Session, job_ids: Iterable[str | uuid.UUID] | None = None
    ) -> dict[str, ApplicationRecord]:
        stmt = select(JobApplication)
        if job_ids is not None:
            uuids = [_parse_job_uuid(jid) for jid in job_ids]
            if not uuids:
                return {}
            stmt = stmt.where(JobApplication.job_id.in_(uuids))
        rows = session.scalars(stmt).all()
        return {str(row.job_id): _to_application_record(row) for row in rows}

    def get_history(
        self, session: Session, job_id: str | uuid.UUID
    ) -> list[ApplicationHistoryEntry]:
        job_uuid = _parse_job_uuid(job_id)
        rows = session.scalars(
            select(JobApplicationHistory)
            .where(JobApplicationHistory.job_id == job_uuid)
            .order_by(JobApplicationHistory.changed_at.desc())
        ).all()
        return [
            ApplicationHistoryEntry(
                history_id=str(row.history_id),
                application_id=str(row.application_id),
                job_id=str(row.job_id),
                previous_status=row.previous_status,
                new_status=row.new_status,
                notes=row.notes,
                changed_at=row.changed_at,
            )
            for row in rows
        ]

    def list_tracked(
        self,
        session: Session,
        *,
        statuses: Iterable[str] | None = None,
        limit: int | None = None,
    ) -> list[TrackedJobRecord]:
        stmt = (
            select(JobApplication)
            .options(joinedload(JobApplication.job).joinedload(Job.company))
            .order_by(JobApplication.last_status_changed_at.desc())
        )
        if statuses:
            normalized = [validate_application_status(s) for s in statuses]
            stmt = stmt.where(JobApplication.status.in_(normalized))
        if limit is not None and limit > 0:
            stmt = stmt.limit(limit)

        rows = session.scalars(stmt).all()
        items: list[TrackedJobRecord] = []
        for row in rows:
            job = row.job
            if job is None:
                continue
            company_name = job.company.company_name if job.company is not None else "Unknown"
            items.append(
                TrackedJobRecord(
                    application=_to_application_record(row),
                    company_id=str(job.company_id),
                    company_name=company_name,
                    title=job.title,
                    location=job.normalized_location or job.location,
                    country=job.country,
                    employment_type=job.employment_type,
                    experience_level=job.experience_level,
                    role_family=job.role_family,
                    lifecycle_state=job.lifecycle_state,
                    apply_url=row.applied_url or job.application_url or job.job_url,
                    published_at=job.published_at or job.posted_at,
                )
            )
        return items

    def get_pipeline_summary(self, session: Session) -> PipelineSummary:
        counts = {status: 0 for status in APPLICATION_STATUSES}
        rows = session.execute(
            select(JobApplication.status, func.count(JobApplication.application_id)).group_by(
                JobApplication.status
            )
        ).all()
        total = 0
        for status_val, cnt in rows:
            if status_val in counts:
                counts[status_val] = int(cnt)
                total += int(cnt)
        return PipelineSummary(total_tracked=total, counts=counts)
