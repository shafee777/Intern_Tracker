"""Pydantic v2 schemas and controlled vocabularies for Phase 2 enrichment."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field, field_validator


class EnrichmentStatus(str, Enum):
    PENDING = "PENDING"
    IN_PROGRESS = "IN_PROGRESS"
    VERIFIED = "VERIFIED"
    PARTIALLY_VERIFIED = "PARTIALLY_VERIFIED"
    FAILED = "FAILED"
    NEEDS_MANUAL_REVIEW = "NEEDS_MANUAL_REVIEW"


class ConfidenceLevel(str, Enum):
    HIGH = "High"
    MEDIUM = "Medium"
    LOW = "Low"


class VerificationStatus(str, Enum):
    VERIFIED = "VERIFIED"
    PARTIALLY_VERIFIED = "PARTIALLY_VERIFIED"
    UNVERIFIED = "UNVERIFIED"
    CONFLICTING = "CONFLICTING"
    REJECTED = "REJECTED"


CONFIDENCE_RANK: dict[str, int] = {
    "Low": 1,
    "Medium": 2,
    "High": 3,
}

PERMITTED_ATS_PROVIDERS = {
    "Greenhouse",
    "Lever",
    "Ashby",
    "SmartRecruiters",
    "Recruitee",
    "Workday",
    "Oracle",
    "Taleo",
    "iCIMS",
    "Other",
    "Unknown",
}

PERMITTED_JOB_SOURCE_TYPES = {
    "API",
    "JSON",
    "HTML",
    "GraphQL",
    "Browser",
    "Unknown",
}

PERMITTED_FUNDING_STAGES = {
    "Bootstrapped",
    "Seed",
    "Series A",
    "Series B",
    "Series C",
    "Series D+",
    "Public",
    "Acquired",
    "Unknown",
}

PERMITTED_EMPLOYEE_RANGES = {
    "1–10",
    "11–50",
    "51–200",
    "201–500",
    "501–1,000",
    "1,001–5,000",
    "5,001–10,000",
    "10,001+",
    "Unknown",
}

PERMITTED_INTERNSHIP_ELIGIBLE = {"Yes", "No", "Unknown"}


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class FieldEvidenceRecord(BaseModel):
    """Provenance record for a single observed or inferred field."""

    field_name: str
    observed_value: Any
    source_url: str | None = None
    extraction_method: str = "http_html"
    confidence_level: ConfidenceLevel = ConfidenceLevel.LOW
    verification_status: VerificationStatus = VerificationStatus.UNVERIFIED
    notes: str | None = None
    retrieved_at: datetime = Field(default_factory=utcnow)


class CareersDiscoveryResult(BaseModel):
    """Outcome of official careers page discovery."""

    careers_url: str | None = None
    verified: bool = False
    belongs_to_company: bool = False
    discovery_method: str = "unknown"
    html_content: str | None = None
    final_url: str | None = None
    status_code: int | None = None
    browser_fallback_used: bool = False
    blocked_reason: str | None = None
    needs_manual_review: bool = False
    evidence: list[FieldEvidenceRecord] = Field(default_factory=list)


class ATSDetectionResult(BaseModel):
    """Outcome of ATS and job source identification."""

    ats_provider: str = "Unknown"
    ats_label: str = "Unknown"
    ats_identifier: str | None = None
    job_source_type: str = "Unknown"
    job_source_label: str = "Unknown"
    endpoint_url: str | None = None
    endpoint_verified: bool = False
    payload_sample: Any = None
    needs_manual_review: bool = False
    notes: str | None = None
    evidence: list[FieldEvidenceRecord] = Field(default_factory=list)

    @field_validator("ats_provider")
    @classmethod
    def validate_ats_provider(cls, value: str) -> str:
        if value not in PERMITTED_ATS_PROVIDERS:
            raise ValueError(f"Unsupported ats_provider enum value: {value}")
        return value

    @field_validator("job_source_type")
    @classmethod
    def validate_job_source_type(cls, value: str) -> str:
        if value not in PERMITTED_JOB_SOURCE_TYPES:
            raise ValueError(f"Unsupported job_source_type enum value: {value}")
        return value


class ResearchEnrichmentResult(BaseModel):
    """Outcome of public company research enrichment."""

    funding_stage: str = "Unknown"
    employee_range: str = "Unknown"
    internship_eligible: str = "Unknown"
    india_locations: list[str] = Field(default_factory=list)
    remote_india_verified: bool | None = None
    evidence: list[FieldEvidenceRecord] = Field(default_factory=list)

    @field_validator("funding_stage")
    @classmethod
    def validate_funding_stage(cls, value: str) -> str:
        if value not in PERMITTED_FUNDING_STAGES:
            raise ValueError(f"Unsupported funding_stage enum value: {value}")
        return value

    @field_validator("employee_range")
    @classmethod
    def validate_employee_range(cls, value: str) -> str:
        if value not in PERMITTED_EMPLOYEE_RANGES:
            raise ValueError(f"Unsupported employee_range enum value: {value}")
        return value

    @field_validator("internship_eligible")
    @classmethod
    def validate_internship_eligible(cls, value: str) -> str:
        if value not in PERMITTED_INTERNSHIP_ELIGIBLE:
            raise ValueError(f"Unsupported internship_eligible enum value: {value}")
        return value


class ContactRecord(BaseModel):
    """Structured publicly sourced contact entry."""

    contact_type: str
    name: str | None = None
    title: str | None = None
    email: str | None = None
    source_url: str | None = None
    verified: bool = False


class ContactDiscoveryResult(BaseModel):
    """Outcome of public contact discovery."""

    contacts: list[ContactRecord] = Field(default_factory=list)
    evidence: list[FieldEvidenceRecord] = Field(default_factory=list)


class CompanyEnrichmentBundle(BaseModel):
    """Combined verification and enrichment output for one company."""

    company_id: uuid.UUID
    company_name: str
    status: EnrichmentStatus
    careers: CareersDiscoveryResult
    ats: ATSDetectionResult
    research: ResearchEnrichmentResult
    contacts: ContactDiscoveryResult
    error_message: str | None = None
    needs_manual_review_reason: str | None = None
    duration_ms: int = 0


class EnrichmentStats(BaseModel):
    """Aggregated enrichment counters."""

    total_companies: int = 0
    pending: int = 0
    in_progress: int = 0
    verified: int = 0
    partially_verified: int = 0
    failed: int = 0
    needs_manual_review: int = 0
    careers_verified: int = 0
    ats_identified: int = 0
    internship_yes: int = 0
