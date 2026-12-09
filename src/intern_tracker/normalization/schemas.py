"""Pydantic v2 schemas for job normalization, field provenance, and conservative deduplication."""

from __future__ import annotations

import uuid
from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class ProvenanceSourceType(str, Enum):
    EXPLICIT = "EXPLICIT"
    INFERRED = "INFERRED"
    UNKNOWN = "UNKNOWN"


class NormalizedEmploymentType(str, Enum):
    INTERNSHIP = "INTERNSHIP"
    FULL_TIME = "FULL_TIME"
    CONTRACT = "CONTRACT"
    PART_TIME = "PART_TIME"
    APPRENTICESHIP = "APPRENTICESHIP"
    UNKNOWN = "UNKNOWN"


class NormalizedExperienceLevel(str, Enum):
    INTERNSHIP = "INTERNSHIP"
    STUDENT = "STUDENT"
    GRADUATE = "GRADUATE"
    FRESHER = "FRESHER"
    ENTRY_LEVEL = "ENTRY_LEVEL"
    MID_LEVEL = "MID_LEVEL"
    SENIOR = "SENIOR"
    UNKNOWN = "UNKNOWN"


class WorkplaceType(str, Enum):
    ONSITE = "ONSITE"
    HYBRID = "HYBRID"
    REMOTE = "REMOTE"
    UNKNOWN = "UNKNOWN"

    def to_db_value(self) -> str:
        """Map to Checkpoint 1 `jobs.workplace_type` CHECK constraint value."""
        if self == WorkplaceType.ONSITE:
            return "ON_SITE"
        return self.value


class RemoteEligibility(str, Enum):
    INDIA = "INDIA"
    WORLDWIDE = "WORLDWIDE"
    COUNTRY_RESTRICTED = "COUNTRY_RESTRICTED"
    UNKNOWN = "UNKNOWN"

    def to_db_value(self) -> str:
        """Map to Checkpoint 1 `jobs.remote_eligibility` CHECK constraint value."""
        mapping = {
            RemoteEligibility.INDIA: "REMOTE_INDIA",
            RemoteEligibility.WORLDWIDE: "REMOTE_GLOBAL_UNVERIFIED",
            RemoteEligibility.COUNTRY_RESTRICTED: "REMOTE_RESTRICTED_OTHER",
            RemoteEligibility.UNKNOWN: "UNKNOWN",
        }
        return mapping[self]


def map_role_confidence_to_db(confidence: str) -> str:
    """Map taxonomy confidence ('HIGH'|'MEDIUM'|'LOW'|'UNKNOWN') to Checkpoint 1 DB CHECK values."""
    normalized = (confidence or "").strip().upper()
    mapping = {
        "HIGH": "High",
        "MEDIUM": "Medium",
        "LOW": "Low",
        "UNKNOWN": "Low",
    }
    return mapping.get(normalized, "Low")


class FieldProvenance(BaseModel):
    """Tracks whether a normalized value was explicitly stated, inferred, or unknown."""

    value: Any = None
    source_type: ProvenanceSourceType
    evidence: str | None = None
    reason: str


class RawJobInput(BaseModel):
    """Raw job input produced by a source connector (or synthetic fixture)."""

    model_config = ConfigDict(extra="allow")

    company_id: uuid.UUID
    source_provider: str | None = None
    connector_name: str
    source_board_identifier: str | None = None
    source_scope: str | None = None
    external_job_id: str | None = None

    original_title: str | None = None
    original_description: str | None = None
    original_location: str | None = None

    department: str | None = None
    team: str | None = None
    category: str | None = None

    employment_type_raw: str | None = None
    experience_raw: str | None = None
    workplace_raw: str | None = None

    published_at: datetime | str | None = None
    application_deadline: datetime | str | None = None

    original_job_url: str | None = None
    application_url: str | None = None
    source_url: str | None = None

    raw_payload: dict[str, Any] = Field(default_factory=dict)
    extraction_metadata: dict[str, Any] = Field(default_factory=dict)


class NormalizedLocation(BaseModel):
    """Structured location separating workplace arrangement from remote geography."""

    original_location: str | None = None
    city: str | None = None
    state_region: str | None = None
    country: str | None = None
    workplace_type: WorkplaceType = WorkplaceType.UNKNOWN
    remote_eligibility: RemoteEligibility = RemoteEligibility.UNKNOWN
    formatted_location: str | None = None

    @property
    def db_workplace_type(self) -> str:
        return self.workplace_type.to_db_value()

    @property
    def db_remote_eligibility(self) -> str:
        return self.remote_eligibility.to_db_value()


class DeduplicationMethod(str, Enum):
    EXTERNAL_ID = "EXTERNAL_ID"
    CANONICAL_URL = "CANONICAL_URL"
    FALLBACK_FINGERPRINT = "FALLBACK_FINGERPRINT"


class DeduplicationDecision(BaseModel):
    """Deterministic deduplication result with source identity and explanation."""

    deduplication_key: str
    method: DeduplicationMethod
    confidence: str
    source_identity: dict[str, str | None]
    canonical_url: str | None = None
    explanation: str
    limitations: list[str] = Field(default_factory=list)


class NormalizedJob(BaseModel):
    """Normalized job representation preserving all raw values and field provenance."""

    # Identity and source
    company_id: uuid.UUID
    source_provider: str
    connector_name: str
    source_board_identifier: str | None = None
    source_scope: str
    external_job_id: str | None = None
    original_job_url: str | None = None
    application_url: str | None = None
    source_url: str | None = None
    canonical_url: str | None = None

    # Job information
    original_title: str
    normalized_title: str
    canonical_role: str | None = None
    role_family: str | None = None
    specializations: list[str] = Field(default_factory=list)
    role_classification_confidence: str = "UNKNOWN"
    role_classification_method: str = "INSUFFICIENT_EVIDENCE"

    original_description: str | None = None
    description_text: str = ""
    department: str | None = None
    team: str | None = None
    category: str | None = None

    employment_type: NormalizedEmploymentType = NormalizedEmploymentType.UNKNOWN
    experience_level: NormalizedExperienceLevel = NormalizedExperienceLevel.UNKNOWN
    min_experience_years: float | None = None
    max_experience_years: float | None = None

    workplace_type: WorkplaceType = WorkplaceType.UNKNOWN
    normalized_location: NormalizedLocation
    remote_eligibility: RemoteEligibility = RemoteEligibility.UNKNOWN

    published_at: datetime | None = None
    application_deadline: datetime | None = None

    # Evidence and provenance
    raw_payload: dict[str, Any] = Field(default_factory=dict)
    field_provenance: dict[str, FieldProvenance] = Field(default_factory=dict)
    extraction_metadata: dict[str, Any] = Field(default_factory=dict)
    content_hash: str
    deduplication_key: str
    deduplication_decision: DeduplicationDecision
    normalization_warnings: list[str] = Field(default_factory=list)

    @property
    def db_workplace_type(self) -> str:
        return self.workplace_type.to_db_value()

    @property
    def db_remote_eligibility(self) -> str:
        return self.remote_eligibility.to_db_value()

    @property
    def db_role_classification_confidence(self) -> str:
        return map_role_confidence_to_db(self.role_classification_confidence)
