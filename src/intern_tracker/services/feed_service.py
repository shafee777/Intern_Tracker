"""Phase 5 freshness-first personal job feed and job detail service."""

from __future__ import annotations

import uuid
from datetime import datetime
from enum import Enum

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from intern_tracker.config.candidate_profile import CandidateProfile, get_candidate_profile
from intern_tracker.db.models import Job
from intern_tracker.matching import (
    EmploymentCategory,
    FreshnessStatus,
    JobMatchResult,
    MatchBucket,
    MatchTier,
    ScoreBreakdown,
    match_job,
    match_jobs_from_session,
)
from intern_tracker.services.application_service import (
    PIPELINE_HIDDEN_FROM_DISCOVERY,
    ApplicationHistoryEntry,
    ApplicationRecord,
    JobApplicationService,
    PipelineSummary,
)

_FRESHNESS_SORT_RANK: dict[FreshnessStatus, int] = {
    FreshnessStatus.FRESH: 0,
    FreshnessStatus.RECENT: 1,
    FreshnessStatus.AGING: 2,
    FreshnessStatus.UNKNOWN: 3,
    FreshnessStatus.STALE: 4,
}

_INTERN_AND_NEW_GRAD_CATEGORIES = frozenset(
    {
        EmploymentCategory.INTERNSHIP,
        EmploymentCategory.NEW_GRAD_FULL_TIME,
        EmploymentCategory.APPRENTICESHIP,
    }
)


class FeedTrack(str, Enum):
    """High-level Phase 5 candidate track split."""

    ALL = "ALL"
    INTERNSHIP_AND_NEW_GRAD = "INTERNSHIP_AND_NEW_GRAD"
    ENTRY_FULL_TIME = "ENTRY_FULL_TIME"


class FeedFilter(BaseModel):
    """Query options controlling PersonalFeedService ranking and filtering."""

    track: FeedTrack = FeedTrack.ALL
    include_unknown_exp: bool = False
    include_stale: bool = False
    include_evergreen: bool = True
    include_non_tech: bool = False
    include_remote_global: bool = False
    collapse_variants: bool = True
    hide_tracked: bool = True
    min_score: int = 0
    company: str | None = None
    role_family: str | None = None
    limit: int | None = 50
    offset: int = 0


class FeedItem(BaseModel):
    """Single feed entry combining match metadata with personal tracking state."""

    job_id: str
    company_id: str
    company_name: str
    title: str
    canonical_role: str
    role_family: str
    employment_type: str
    employment_category: EmploymentCategory
    experience_level: str
    min_experience_years: float | None = None
    location: str | None = None
    country: str | None = None
    workplace_type: str
    remote_eligibility: str
    apply_url: str | None = None
    published_at: datetime | None = None
    published_age_days: float | None = None
    freshness_status: FreshnessStatus
    lifecycle_state: str = "OPEN"
    is_evergreen: bool = False
    location_variant_count: int = 1
    alternate_locations: list[str] = Field(default_factory=list)
    canonical_group_title: str | None = None
    alternate_apply_urls: dict[str, str] = Field(default_factory=dict)
    bucket: MatchBucket
    tier: MatchTier
    score: int
    breakdown: ScoreBreakdown
    matched_skills: dict[str, list[str]] = Field(default_factory=dict)
    reasons: list[str] = Field(default_factory=list)
    application_status: str | None = None
    application_notes: str | None = None
    saved_at: datetime | None = None
    applied_at: datetime | None = None
    last_status_changed_at: datetime | None = None


class FeedResponse(BaseModel):
    """Paginated freshness-first personal job feed payload."""

    total_jobs_evaluated: int = 0
    india_or_remote_jobs: int = 0
    total_matching_items: int = 0
    hidden_tracked_count: int = 0
    freshness_counts: dict[str, int] = Field(default_factory=dict)
    track_counts: dict[str, int] = Field(default_factory=dict)
    pipeline: PipelineSummary = Field(default_factory=PipelineSummary)
    items: list[FeedItem] = Field(default_factory=list)


class FeedJobDetail(BaseModel):
    """Detailed view for a single job posting including full text & application history."""

    item: FeedItem
    description_text: str | None = None
    source_provider: str
    source_url: str | None = None
    first_seen_at: datetime
    last_seen_at: datetime
    application: ApplicationRecord | None = None
    history: list[ApplicationHistoryEntry] = Field(default_factory=list)


def _assign_feed_track(category: EmploymentCategory) -> FeedTrack:
    if category in _INTERN_AND_NEW_GRAD_CATEGORIES:
        return FeedTrack.INTERNSHIP_AND_NEW_GRAD
    return FeedTrack.ENTRY_FULL_TIME


def _build_feed_item(
    match: JobMatchResult,
    app: ApplicationRecord | None,
) -> FeedItem:
    return FeedItem(
        job_id=match.job_id,
        company_id=match.company_id,
        company_name=match.company_name,
        title=match.title,
        canonical_role=match.canonical_role,
        role_family=match.role_family,
        employment_type=match.employment_type,
        employment_category=match.employment_category,
        experience_level=match.experience_level,
        min_experience_years=match.min_experience_years,
        location=match.location,
        country=match.country,
        workplace_type=match.workplace_type,
        remote_eligibility=match.remote_eligibility,
        apply_url=match.apply_url,
        published_at=match.published_at,
        published_age_days=match.published_age_days,
        freshness_status=match.freshness_status,
        lifecycle_state=match.lifecycle_state,
        is_evergreen=match.is_evergreen,
        location_variant_count=match.location_variant_count,
        alternate_locations=match.alternate_locations,
        canonical_group_title=match.canonical_group_title,
        alternate_apply_urls=match.alternate_apply_urls,
        bucket=match.bucket,
        tier=match.tier,
        score=match.score,
        breakdown=match.breakdown,
        matched_skills=match.matched_skills,
        reasons=match.reasons,
        application_status=app.status if app is not None else None,
        application_notes=app.notes if app is not None else None,
        saved_at=app.saved_at if app is not None else None,
        applied_at=app.applied_at if app is not None else None,
        last_status_changed_at=app.last_status_changed_at if app is not None else None,
    )


def _freshness_sort_key(item: FeedItem) -> tuple[int, int, float, str, str]:
    rank = _FRESHNESS_SORT_RANK.get(item.freshness_status, 3)
    age = item.published_age_days if item.published_age_days is not None else 99999.0
    return (rank, -item.score, age, item.company_name.lower(), item.title.lower())


class PersonalFeedService:
    """Ranks eligible matches by freshness and enriches them with application tracking."""

    def __init__(self, app_service: JobApplicationService | None = None) -> None:
        self._app_service = app_service or JobApplicationService()

    def get_feed(
        self,
        session: Session,
        *,
        profile: CandidateProfile | None = None,
        feed_filter: FeedFilter | None = None,
    ) -> FeedResponse:
        flt = feed_filter or FeedFilter()
        resolved_profile = profile or get_candidate_profile()

        report = match_jobs_from_session(
            session,
            profile=resolved_profile,
            include_unknown_exp=flt.include_unknown_exp,
            include_non_tech=flt.include_non_tech,
            include_remote_global=flt.include_remote_global,
            exclude_stale=not flt.include_stale,
            exclude_evergreen=not flt.include_evergreen,
            min_score=flt.min_score,
            company_filter=flt.company,
            role_family_filter=flt.role_family,
            collapse_variants=flt.collapse_variants,
            limit=None,
        )

        status_map = self._app_service.get_status_map(session)
        pipeline_summary = self._app_service.get_pipeline_summary(session)

        visible_before_track: list[FeedItem] = []
        hidden_tracked = 0
        for m in report.matches:
            app = status_map.get(m.job_id)
            if flt.hide_tracked and app is not None and app.status in PIPELINE_HIDDEN_FROM_DISCOVERY:
                hidden_tracked += 1
                continue
            visible_before_track.append(_build_feed_item(m, app))

        track_counts = {
            FeedTrack.ALL.value: len(visible_before_track),
            FeedTrack.INTERNSHIP_AND_NEW_GRAD.value: 0,
            FeedTrack.ENTRY_FULL_TIME.value: 0,
        }
        freshness_counts = {status.value: 0 for status in FreshnessStatus}

        filtered_items: list[FeedItem] = []
        for item in visible_before_track:
            item_track = _assign_feed_track(item.employment_category)
            track_counts[item_track.value] += 1
            if flt.track != FeedTrack.ALL and item_track != flt.track:
                continue
            freshness_counts[item.freshness_status.value] += 1
            filtered_items.append(item)

        filtered_items.sort(key=_freshness_sort_key)

        total_items = len(filtered_items)
        offset = max(0, flt.offset)
        paged_items = (
            filtered_items[offset : offset + flt.limit]
            if flt.limit is not None and flt.limit > 0
            else filtered_items[offset:]
        )

        return FeedResponse(
            total_jobs_evaluated=report.total_jobs_evaluated,
            india_or_remote_jobs=report.india_or_remote_jobs,
            total_matching_items=total_items,
            hidden_tracked_count=hidden_tracked,
            freshness_counts=freshness_counts,
            track_counts=track_counts,
            pipeline=pipeline_summary,
            items=paged_items,
        )

    def get_job_detail(
        self,
        session: Session,
        job_id: str | uuid.UUID,
        *,
        profile: CandidateProfile | None = None,
    ) -> FeedJobDetail:
        job_uuid = uuid.UUID(str(job_id).strip())
        job = session.scalar(
            select(Job).options(joinedload(Job.company)).where(Job.id == job_uuid)
        )
        if job is None:
            raise LookupError(f"Job '{job_uuid}' not found.")

        resolved_profile = profile or get_candidate_profile()
        company_name = job.company.company_name if job.company is not None else "Unknown"
        match_res = match_job(
            job, company_name, resolved_profile, include_unknown_exp=True
        )
        app = self._app_service.get_by_job_id(session, job_uuid)
        history = self._app_service.get_history(session, job_uuid)
        desc = job.description_text or job.description
        return FeedJobDetail(
            item=_build_feed_item(match_res, app),
            description_text=desc,
            source_provider=job.source_provider,
            source_url=job.source_url,
            first_seen_at=job.first_seen_at,
            last_seen_at=job.last_seen_at,
            application=app,
            history=history,
        )
