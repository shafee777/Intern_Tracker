"""Typed schemas for Phase 3 Checkpoint 4 job discovery connectors and orchestration."""

from __future__ import annotations

import uuid
from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field

from intern_tracker.normalization.schemas import NormalizedJob, RawJobInput


class DiscoveryStatus(str, Enum):
    """Matches Checkpoint 1 `job_discovery_runs.discovery_status` CHECK constraint."""

    SUCCESS = "SUCCESS"
    EMPTY_SUCCESS = "EMPTY_SUCCESS"
    PARTIAL = "PARTIAL"
    FAILED = "FAILED"
    BLOCKED = "BLOCKED"
    UNSUPPORTED = "UNSUPPORTED"


class SourceCoverage(str, Enum):
    """Matches Checkpoint 1 `job_discovery_runs.source_coverage` CHECK constraint."""

    FULL = "FULL"
    PARTIAL = "PARTIAL"
    NONE = "NONE"
    UNKNOWN = "UNKNOWN"


class CompanyBoardTarget(BaseModel):
    """Resolved verified company ATS board target passed to a connector."""

    company_id: uuid.UUID
    company_name: str
    ats_provider: str
    ats_identifier: str | None = None
    source_scope: str = "default"
    enrichment_status: str = "PENDING"
    careers_url: str | None = None
    board_host: str | None = None
    board_site: str | None = None
    detected_ats_label: str | None = None
    india_first: bool = True


class DiscoveredRawJob(BaseModel):
    """Raw job record produced by an ATS connector prior to normalization."""

    company_id: uuid.UUID
    source_provider: str
    connector_name: str
    source_board_identifier: str | None = None
    source_scope: str = "default"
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

    def to_raw_job_input(self) -> RawJobInput:
        """Convert to Checkpoint 3 RawJobInput without losing raw payload or metadata."""
        return RawJobInput(**self.model_dump())


class ConnectorDiscoveryResult(BaseModel):
    """Structured outcome returned by every JobBoardConnector."""

    company_id: uuid.UUID
    company_name: str
    provider: str
    connector_name: str
    board_identifier: str | None = None
    source_scope: str = "default"
    source_endpoint: str | None = None
    discovery_status: DiscoveryStatus
    is_full_sync: bool = False
    pagination_complete: bool = False
    source_coverage: SourceCoverage = SourceCoverage.UNKNOWN
    raw_jobs: list[DiscoveredRawJob] = Field(default_factory=list)
    fetched_count: int = 0
    http_status: int | None = None
    error_details: str | None = None
    duration_ms: int = 0
    sync_started_at: datetime
    sync_completed_at: datetime
    pages_fetched: int = 0
    warnings: list[str] = Field(default_factory=list)


class CompanyDiscoverySummary(BaseModel):
    """Per-company output after connector fetch, normalization, and optional persistence."""

    run_id: uuid.UUID | None = None
    company_id: uuid.UUID
    company_name: str
    provider: str
    connector_name: str
    board_identifier: str | None = None
    source_scope: str = "default"
    source_endpoint: str | None = None
    discovery_status: DiscoveryStatus
    is_full_sync: bool = False
    pagination_complete: bool = False
    source_coverage: SourceCoverage = SourceCoverage.UNKNOWN
    raw_count: int = 0
    normalized_count: int = 0
    new_count: int = 0
    updated_count: int = 0
    duplicate_count: int = 0
    rejected_count: int = 0
    http_status: int | None = None
    error_details: str | None = None
    duration_ms: int = 0
    persisted: bool = False
    dry_run: bool = True
    normalized_preview: list[NormalizedJob] = Field(default_factory=list)


class DiscoveryBatchReport(BaseModel):
    """Aggregate summary across a batch discovery execution."""

    batch_run_id: uuid.UUID
    dry_run: bool
    persisted: bool
    companies_targeted: int
    companies_succeeded: int
    companies_empty: int
    companies_partial: int
    companies_failed: int
    companies_blocked: int
    companies_unsupported: int
    total_raw: int
    total_normalized: int
    total_new: int
    total_updated: int
    total_duplicates: int
    total_rejected: int
    results: list[CompanyDiscoverySummary] = Field(default_factory=list)
