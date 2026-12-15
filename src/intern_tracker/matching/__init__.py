"""Phase 4 / 4.1 candidate-to-job matching package."""

from intern_tracker.matching.matcher import match_job, match_jobs, match_jobs_from_session
from intern_tracker.matching.schemas import (
    EmploymentCategory,
    FreshnessStatus,
    JobMatchResult,
    MatchBucket,
    MatchingReport,
    MatchTier,
    ScoreBreakdown,
)

__all__ = [
    "EmploymentCategory",
    "FreshnessStatus",
    "JobMatchResult",
    "MatchBucket",
    "MatchTier",
    "MatchingReport",
    "ScoreBreakdown",
    "match_job",
    "match_jobs",
    "match_jobs_from_session",
]
