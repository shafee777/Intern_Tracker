"""Shared Pydantic v2 schemas for Checkpoint 4.5 benchmark runs, jobs, and manifests."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class ManifestCompanyEntry(BaseModel):
    """Single company in the fixed 50-company benchmark manifest."""

    company_id: str
    company_name: str
    website: str | None = None
    company_type: str = "Unknown"
    industry: str = "Unknown"
    priority: str = "P1"
    persisted_enrichment_status: str = "PENDING"
    dry_run_enrichment_status: str | None = None
    dry_run_coverage_status: str | None = None
    official_careers_url: str | None = None
    benchmark_target_url: str | None = None
    target_url_origin: str = "unknown"
    careers_url_verified: bool = False
    careers_url_verification_method: str = "unverified"
    careers_url_evidence: str | None = None
    careers_url_final: str | None = None
    careers_url_verification_status: str = "UNVERIFIED"
    current_proposed_ats_provider: str = "Unknown"
    current_proposed_ats_label: str = "Unknown"
    current_proposed_ats_identifier: str | None = None
    current_proposed_job_source_type: str = "Unknown"
    india_locations_persisted: list[str] = Field(default_factory=list)
    india_listings_accessible: str = "UNKNOWN"
    india_evaluation_notes: str | None = None
    selection_reason: str
    expected_provider: str | None = None
    expected_provider_evidence_url: str | None = None
    replaced_company_name: str | None = None
    replacement_reason: str | None = None
    unresolved_issues: list[str] = Field(default_factory=list)


class BenchmarkManifest(BaseModel):
    """Fixed 50-company manifest generated before benchmarking."""

    manifest_version: str = "2.0"
    generated_at: str
    source_database: str
    source_dry_run_report: str
    total_companies: int
    status_quotas: dict[str, int]
    replacements: list[dict[str, str]] = Field(default_factory=list)
    quota_limitations: list[str] = Field(default_factory=list)
    companies: list[ManifestCompanyEntry]


class RelevanceIndicators(BaseModel):
    """Strict source-evidenced relevance flags against candidate profile & taxonomy."""

    internship_explicitly_mentioned: bool = False
    graduate_early_career_explicitly_mentioned: bool = False
    fresher_entry_level_explicitly_mentioned: bool = False
    sde_software_relevant: bool = False
    ai_ml_relevant: bool = False
    data_relevant: bool = False
    cloud_platform_devops_relevant: bool = False
    india_location_explicitly_supported: bool = False
    remote_india_explicitly_supported: bool = False
    grad_2027_explicitly_stated: bool = False
    candidate_relevant_overall: bool = False
    evidence_notes: list[str] = Field(default_factory=list)


class NormalizedJobSummary(BaseModel):
    """In-memory output from `intern_tracker.normalization.normalize_job`."""

    normalized_title: str
    canonical_role: str | None = None
    role_family: str | None = None
    role_classification_confidence: str = "UNKNOWN"
    role_classification_method: str = "INSUFFICIENT_EVIDENCE"
    employment_type: str = "UNKNOWN"
    experience_level: str = "UNKNOWN"
    workplace_type: str = "UNKNOWN"
    remote_eligibility: str = "UNKNOWN"
    formatted_location: str | None = None
    canonical_url: str | None = None
    deduplication_key: str
    deduplication_method: str
    deduplication_confidence: str
    normalization_warnings: list[str] = Field(default_factory=list)


class ExtractedJobRecord(BaseModel):
    """Normalized benchmark representation of one extracted job listing."""

    original_title: str | None = None
    original_job_url: str | None = None
    application_url: str | None = None
    external_job_id: str | None = None
    location: str | None = None
    description: str | None = None
    employment_type: str | None = None
    department_team: str | None = None
    posted_date: str | None = None
    source_page_url: str | None = None
    extraction_method: str
    evidence_snippets: list[str] = Field(default_factory=list)
    missing_fields: list[str] = Field(default_factory=list)
    raw_source_data: dict[str, Any] = Field(default_factory=dict)

    validation_status: str = "UNVALIDATED"
    validation_flags: list[str] = Field(default_factory=list)
    in_manual_sample: bool = False
    manual_review_verdict: str | None = None

    normalized: NormalizedJobSummary | None = None
    relevance: RelevanceIndicators = Field(default_factory=RelevanceIndicators)


class LibraryRunResult(BaseModel):
    """Shared benchmark outcome schema for baseline, openroles, and strata-harvest."""

    benchmark_id: str
    company_id: str
    company_name: str
    library_name: str
    library_version: str
    execution_status: str
    official_careers_url: str | None = None
    target_url_used: str | None = None
    detected_provider: str = "Unknown"
    detected_board_identifier: str | None = None
    provider_detection_method: str = "unknown"
    board_identifier_source_url: str | None = None
    http_status: int | None = None
    final_url_after_redirects: str | None = None
    duration_ms: int = 0
    number_of_pages: int = 0
    number_of_jobs: int = 0
    pagination_complete: bool = False
    extraction_error: str | None = None
    blocked_reason: str | None = None
    llm_used: bool = False
    llm_cost_usd: float = 0.0
    browser_used: bool = False
    http_request_count: int = 0
    rate_limit_events: int = 0
    jobs: list[ExtractedJobRecord] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
