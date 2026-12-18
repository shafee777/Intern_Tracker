"""Pydantic schemas for deterministic Phase 4 / 4.1 candidate-to-job matching."""

from __future__ import annotations

from datetime import datetime
from enum import Enum

from pydantic import BaseModel, Field


class MatchBucket(str, Enum):
    """Eligibility bucket assigned to an evaluated job."""

    ELIGIBLE_EARLY_CAREER = "ELIGIBLE_EARLY_CAREER"
    LIKELY_ENTRY_TITLE = "LIKELY_ENTRY_TITLE"
    UNKNOWN_EXPERIENCE = "UNKNOWN_EXPERIENCE"
    EXCLUDED = "EXCLUDED"


class MatchTier(str, Enum):
    """Qualitative fit tier derived from the normalized 0-100 suitability score."""

    STRONG = "STRONG"
    GOOD = "GOOD"
    FAIR = "FAIR"
    LOW = "LOW"


class EmploymentCategory(str, Enum):
    """Candidate-facing employment and seniority classification."""

    INTERNSHIP = "Internship"
    NEW_GRAD_FULL_TIME = "New Grad Full-time"
    FRESHER_FULL_TIME = "Fresher Full-time"
    APPRENTICESHIP = "Apprenticeship"
    EXPERIENCED_FULL_TIME = "Experienced Full-time"
    CONTRACT = "Contract"
    UNKNOWN = "Unknown"


class FreshnessStatus(str, Enum):
    """Posting age bucket based on published_at timestamp."""

    FRESH = "FRESH"
    RECENT = "RECENT"
    AGING = "AGING"
    STALE = "STALE"
    UNKNOWN = "UNKNOWN"


class ScoreBreakdown(BaseModel):
    """Component-level suitability score breakdown summing to total (0-100)."""

    geography: int = 0
    early_career: int = 0
    role_alignment: int = 0
    skill_match: int = 0
    total: int = 0


class JobMatchResult(BaseModel):
    """Deterministic match assessment for a single job posting."""

    job_id: str
    company_id: str
    company_name: str
    title: str
    canonical_role: str
    role_family: str
    employment_type: str
    employment_category: EmploymentCategory = EmploymentCategory.UNKNOWN
    experience_level: str
    min_experience_years: float | None = None
    location: str | None = None
    country: str | None = None
    workplace_type: str
    remote_eligibility: str
    apply_url: str | None = None
    published_at: datetime | None = None
    published_age_days: float | None = None
    freshness_status: FreshnessStatus = FreshnessStatus.UNKNOWN
    freshness_date_source: str | None = None
    lifecycle_state: str = "OPEN"
    is_evergreen: bool = False
    location_variant_count: int = 1
    alternate_locations: list[str] = Field(default_factory=list)
    canonical_group_title: str | None = None
    alternate_apply_urls: dict[str, str] = Field(default_factory=dict)
    is_technical_role: bool = True
    technical_classification_reason: str | None = None
    eligible: bool
    bucket: MatchBucket
    tier: MatchTier
    score: int = Field(ge=0, le=100)
    breakdown: ScoreBreakdown
    matched_skills: dict[str, list[str]] = Field(default_factory=dict)
    matched_skill_count: int = 0
    reasons: list[str] = Field(default_factory=list)
    exclusion_reasons: list[str] = Field(default_factory=list)


class MatchingReport(BaseModel):
    """Aggregated matching report across all evaluated jobs."""

    profile_version: str
    total_jobs_evaluated: int = 0
    india_or_remote_jobs: int = 0
    eligible_count: int = 0
    early_career_count: int = 0
    likely_entry_count: int = 0
    unknown_experience_count: int = 0
    excluded_count: int = 0
    evergreen_count: int = 0
    multi_location_groups: int = 0
    freshness_summary: dict[str, int] = Field(default_factory=dict)
    exclusion_summary: dict[str, int] = Field(default_factory=dict)
    matches: list[JobMatchResult] = Field(default_factory=list)
