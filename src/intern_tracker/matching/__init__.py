"""Phase 4 candidate-to-job matching package."""

from intern_tracker.matching.matcher import match_job, match_jobs, match_jobs_from_session
from intern_tracker.matching.schemas import (
    JobMatchResult,
    MatchBucket,
    MatchingReport,
    MatchTier,
    ScoreBreakdown,
)

__all__ = [
    "JobMatchResult",
    "MatchBucket",
    "MatchTier",
    "MatchingReport",
    "ScoreBreakdown",
    "match_job",
    "match_jobs",
    "match_jobs_from_session",
]
