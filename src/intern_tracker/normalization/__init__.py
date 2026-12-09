"""Job normalization and conservative deduplication package."""

from intern_tracker.normalization.deduplication import (
    canonicalize_url,
    compute_content_hash,
    compute_deduplication_decision,
)
from intern_tracker.normalization.employment_normalizer import (
    normalize_employment_type,
    normalize_experience_level,
)
from intern_tracker.normalization.job_normalizer import normalize_job
from intern_tracker.normalization.location_normalizer import normalize_location
from intern_tracker.normalization.schemas import (
    DeduplicationDecision,
    DeduplicationMethod,
    FieldProvenance,
    NormalizedEmploymentType,
    NormalizedExperienceLevel,
    NormalizedJob,
    NormalizedLocation,
    ProvenanceSourceType,
    RawJobInput,
    RemoteEligibility,
    WorkplaceType,
    map_role_confidence_to_db,
)
from intern_tracker.normalization.title_normalizer import clean_description_html, normalize_title

__all__ = [
    "DeduplicationDecision",
    "DeduplicationMethod",
    "FieldProvenance",
    "NormalizedEmploymentType",
    "NormalizedExperienceLevel",
    "NormalizedJob",
    "NormalizedLocation",
    "ProvenanceSourceType",
    "RawJobInput",
    "RemoteEligibility",
    "WorkplaceType",
    "canonicalize_url",
    "clean_description_html",
    "compute_content_hash",
    "compute_deduplication_decision",
    "map_role_confidence_to_db",
    "normalize_employment_type",
    "normalize_experience_level",
    "normalize_job",
    "normalize_location",
    "normalize_title",
]
