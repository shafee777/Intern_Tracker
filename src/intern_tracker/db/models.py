"""SQLAlchemy 2.0 ORM models mapped to existing `companies` and additive enrichment tables."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    JSON,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID as PG_UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.types import CHAR, TypeDecorator


class GUID(TypeDecorator):
    """Platform-independent UUID type: native PostgreSQL UUID, CHAR(36) on SQLite."""

    impl = CHAR(36)
    cache_ok = True

    def load_dialect_impl(self, dialect: Any) -> Any:
        if dialect.name == "postgresql":
            return dialect.type_descriptor(PG_UUID(as_uuid=True))
        return dialect.type_descriptor(CHAR(36))

    def process_bind_param(self, value: Any, dialect: Any) -> Any:
        if value is None:
            return None
        parsed = value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
        return parsed if dialect.name == "postgresql" else str(parsed)

    def process_result_value(self, value: Any, dialect: Any) -> uuid.UUID | None:
        if value is None:
            return None
        return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


JSONVariant = JSON().with_variant(JSONB(), "postgresql")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    """Declarative base for Intern Tracker models."""


class Company(Base):
    """Mapped 1:1 to the existing `companies` table in data/companies_schema.sql."""

    __tablename__ = "companies"

    company_id: Mapped[uuid.UUID] = mapped_column(GUID(), primary_key=True)
    company_name: Mapped[str] = mapped_column(String(255), nullable=False)
    website: Mapped[str | None] = mapped_column(Text, nullable=True)
    industry: Mapped[str] = mapped_column(String(100), nullable=False, default="Unknown")
    company_type: Mapped[str] = mapped_column(String(100), nullable=False, default="Unknown")
    funding_stage: Mapped[str] = mapped_column(String(50), nullable=False, default="Unknown")
    employee_range: Mapped[str] = mapped_column(String(50), nullable=False, default="Unknown")
    india_locations: Mapped[list[str]] = mapped_column(JSONVariant, nullable=False, default=list)
    internship_eligible: Mapped[str] = mapped_column(String(20), nullable=False, default="Unknown")
    careers_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    ats_provider: Mapped[str] = mapped_column(String(50), nullable=False, default="Unknown")
    ats_identifier: Mapped[str | None] = mapped_column(String(255), nullable=True)
    job_source_type: Mapped[str] = mapped_column(String(30), nullable=False, default="Unknown")
    contact_source: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONVariant, nullable=False, default=list
    )
    priority: Mapped[str] = mapped_column(String(10), nullable=False, default="P1")
    last_verified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    original_category: Mapped[str | None] = mapped_column(String(150), nullable=True)
    original_location_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    data_confidence: Mapped[str] = mapped_column(String(20), nullable=False, default="Medium")
    data_source: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )

    enrichment: Mapped[CompanyEnrichment | None] = relationship(
        back_populates="company", uselist=False, cascade="all, delete-orphan"
    )
    evidences: Mapped[list[EnrichmentFieldEvidence]] = relationship(
        back_populates="company", cascade="all, delete-orphan"
    )
    audit_logs: Mapped[list[EnrichmentAuditLog]] = relationship(
        back_populates="company", cascade="all, delete-orphan"
    )

    __table_args__ = (
        UniqueConstraint("company_name", name="uq_companies_standardized_name"),
        UniqueConstraint("website", name="uq_companies_website"),
        CheckConstraint(
            "industry IN ('Software / SaaS','AI / Machine Learning','Data Science / Analytics',"
            "'FinTech / Payments','Banking / Financial Services','Cybersecurity',"
            "'Cloud / Infrastructure','Developer Tools','E-commerce / Consumer Technology',"
            "'Logistics / Mobility','Healthcare Technology','DeepTech / Robotics',"
            "'Semiconductors / Hardware','Enterprise Software','Telecommunications',"
            "'Consulting / IT Services','Media / Entertainment','Other','Unknown')",
            name="ck_companies_industry",
        ),
        CheckConstraint(
            "company_type IN ('Big Tech','Global Product Company','Indian Product Company',"
            "'Startup','GCC','FinTech','Consulting / IT Services','Hardware / Semiconductor',"
            "'DeepTech','Other','Unknown')",
            name="ck_companies_company_type",
        ),
        CheckConstraint(
            "funding_stage IN ('Bootstrapped','Seed','Series A','Series B','Series C',"
            "'Series D+','Public','Acquired','Unknown')",
            name="ck_companies_funding_stage",
        ),
        CheckConstraint(
            "employee_range IN ('1–10','11–50','51–200','201–500','501–1,000','1,001–5,000',"
            "'5,001–10,000','10,001+','Unknown')",
            name="ck_companies_employee_range",
        ),
        CheckConstraint(
            "internship_eligible IN ('Yes','No','Unknown')",
            name="ck_companies_internship_eligible",
        ),
        CheckConstraint(
            "ats_provider IN ('Greenhouse','Lever','Ashby','SmartRecruiters','Recruitee',"
            "'Workday','Oracle','Taleo','iCIMS','Other','Unknown')",
            name="ck_companies_ats_provider",
        ),
        CheckConstraint(
            "job_source_type IN ('API','JSON','HTML','GraphQL','Browser','Unknown')",
            name="ck_companies_job_source_type",
        ),
        CheckConstraint("priority IN ('P0','P1','P2')", name="ck_companies_priority"),
        CheckConstraint(
            "data_confidence IN ('High','Medium','Low')", name="ck_companies_data_confidence"
        ),
        Index("idx_companies_industry", "industry"),
        Index("idx_companies_company_type", "company_type"),
        Index("idx_companies_funding_stage", "funding_stage"),
        Index("idx_companies_priority", "priority"),
        Index("idx_companies_ats_provider", "ats_provider"),
    )


class CompanyEnrichment(Base):
    """Current enrichment state per company (additive table)."""

    __tablename__ = "company_enrichments"

    enrichment_id: Mapped[uuid.UUID] = mapped_column(GUID(), primary_key=True, default=uuid.uuid4)
    company_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("companies.company_id", ondelete="CASCADE"), nullable=False, unique=True
    )
    enrichment_status: Mapped[str] = mapped_column(String(30), nullable=False, default="PENDING")
    last_attempted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_succeeded_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    needs_manual_review_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    discovered_careers_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    detected_ats_label: Mapped[str | None] = mapped_column(String(100), nullable=True)
    detected_job_source_label: Mapped[str | None] = mapped_column(String(50), nullable=True)
    browser_fallback_used: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )

    company: Mapped[Company] = relationship(back_populates="enrichment")

    __table_args__ = (
        CheckConstraint(
            "enrichment_status IN ('PENDING','IN_PROGRESS','VERIFIED','PARTIALLY_VERIFIED',"
            "'FAILED','NEEDS_MANUAL_REVIEW')",
            name="ck_company_enrichments_status",
        ),
        Index("idx_company_enrichments_status", "enrichment_status"),
        Index("idx_company_enrichments_last_attempted", "last_attempted_at"),
    )


class EnrichmentFieldEvidence(Base):
    """Field-level provenance, observed values, source URLs, confidence, and verification state."""

    __tablename__ = "enrichment_field_evidence"

    evidence_id: Mapped[uuid.UUID] = mapped_column(GUID(), primary_key=True, default=uuid.uuid4)
    company_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("companies.company_id", ondelete="CASCADE"), nullable=False
    )
    field_name: Mapped[str] = mapped_column(String(100), nullable=False)
    observed_value: Mapped[Any] = mapped_column(JSONVariant, nullable=True)
    applied_value: Mapped[Any] = mapped_column(JSONVariant, nullable=True)
    source_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    extraction_method: Mapped[str] = mapped_column(String(50), nullable=False, default="unknown")
    confidence_level: Mapped[str] = mapped_column(String(20), nullable=False, default="Low")
    verification_status: Mapped[str] = mapped_column(
        String(30), nullable=False, default="UNVERIFIED"
    )
    was_applied: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    retrieved_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    company: Mapped[Company] = relationship(back_populates="evidences")

    __table_args__ = (
        CheckConstraint(
            "confidence_level IN ('High','Medium','Low')", name="ck_evidence_confidence_level"
        ),
        CheckConstraint(
            "verification_status IN ('VERIFIED','PARTIALLY_VERIFIED','UNVERIFIED',"
            "'CONFLICTING','REJECTED')",
            name="ck_evidence_verification_status",
        ),
        Index("idx_evidence_company_field", "company_id", "field_name"),
        Index("idx_evidence_verification_status", "verification_status"),
    )


class EnrichmentAuditLog(Base):
    """Execution history, retries, errors, and change summaries."""

    __tablename__ = "enrichment_audit_logs"

    audit_id: Mapped[uuid.UUID] = mapped_column(GUID(), primary_key=True, default=uuid.uuid4)
    company_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("companies.company_id", ondelete="CASCADE"), nullable=False
    )
    run_id: Mapped[uuid.UUID] = mapped_column(GUID(), nullable=False)
    action: Mapped[str] = mapped_column(String(50), nullable=False)
    previous_status: Mapped[str | None] = mapped_column(String(30), nullable=True)
    new_status: Mapped[str] = mapped_column(String(30), nullable=False)
    fields_updated: Mapped[list[str]] = mapped_column(JSONVariant, nullable=False, default=list)
    fields_skipped: Mapped[list[str]] = mapped_column(JSONVariant, nullable=False, default=list)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    dry_run: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    company: Mapped[Company] = relationship(back_populates="audit_logs")

    __table_args__ = (
        Index("idx_audit_logs_company_id", "company_id"),
        Index("idx_audit_logs_run_id", "run_id"),
        Index("idx_audit_logs_created_at", "created_at"),
    )


class JobDiscoveryRun(Base):
    """Per-company job discovery run with explicit sync-completeness tracking."""

    __tablename__ = "job_discovery_runs"

    run_id: Mapped[uuid.UUID] = mapped_column(GUID(), primary_key=True, default=uuid.uuid4)
    batch_run_id: Mapped[uuid.UUID] = mapped_column(GUID(), nullable=False)
    company_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("companies.company_id", ondelete="CASCADE"), nullable=False
    )
    source_provider: Mapped[str] = mapped_column(String(100), nullable=False, default="Unknown")
    connector_name: Mapped[str] = mapped_column(String(100), nullable=False)
    source_scope: Mapped[str] = mapped_column(String(255), nullable=False, default="default")
    source_endpoint: Mapped[str | None] = mapped_column(Text, nullable=True)
    discovery_status: Mapped[str] = mapped_column(String(30), nullable=False, default="FAILED")
    is_full_sync: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    pagination_complete: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    source_coverage: Mapped[str] = mapped_column(String(30), nullable=False, default="UNKNOWN")
    sync_started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    sync_completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    raw_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    normalized_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    new_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    updated_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    duplicate_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    rejected_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    dry_run: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    company: Mapped[Company] = relationship()

    __table_args__ = (
        CheckConstraint(
            "discovery_status IN ('SUCCESS','EMPTY_SUCCESS','PARTIAL','FAILED','BLOCKED','UNSUPPORTED')",
            name="ck_job_discovery_runs_status",
        ),
        CheckConstraint(
            "source_coverage IN ('FULL','PARTIAL','NONE','UNKNOWN')",
            name="ck_job_discovery_runs_coverage",
        ),
        Index(
            "idx_job_discovery_runs_company_scope_completed",
            "company_id",
            "source_scope",
            "sync_completed_at",
        ),
        Index("idx_job_discovery_runs_status", "discovery_status"),
        Index("idx_job_discovery_runs_batch", "batch_run_id"),
    )


class Job(Base):
    """Normalized job listing with independent classification, provenance, and safe status tracking."""

    __tablename__ = "jobs"

    id: Mapped[uuid.UUID] = mapped_column(GUID(), primary_key=True, default=uuid.uuid4)
    company_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("companies.company_id", ondelete="CASCADE"), nullable=False
    )
    external_job_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    source_provider: Mapped[str] = mapped_column(String(100), nullable=False, default="Unknown")
    connector_name: Mapped[str] = mapped_column(String(100), nullable=False)
    source_board_identifier: Mapped[str | None] = mapped_column(String(255), nullable=True)
    source_scope: Mapped[str] = mapped_column(String(255), nullable=False, default="default")
    last_seen_run_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID(), ForeignKey("job_discovery_runs.run_id", ondelete="SET NULL"), nullable=True
    )

    title: Mapped[str] = mapped_column(String(500), nullable=False)
    original_job_title: Mapped[str] = mapped_column(String(500), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    description_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    department: Mapped[str | None] = mapped_column(String(255), nullable=True)
    team: Mapped[str | None] = mapped_column(String(255), nullable=True)
    category: Mapped[str | None] = mapped_column(String(255), nullable=True)
    canonical_role: Mapped[str] = mapped_column(String(150), nullable=False, default="Unknown")
    role_family: Mapped[str] = mapped_column(
        String(100), nullable=False, default="Other Technical Roles"
    )
    role_specialization: Mapped[list[str]] = mapped_column(JSONVariant, nullable=False, default=list)
    role_classification_confidence: Mapped[str] = mapped_column(
        String(20), nullable=False, default="Low"
    )
    role_classification_method: Mapped[str] = mapped_column(
        String(50), nullable=False, default="unknown"
    )

    employment_type: Mapped[str] = mapped_column(String(30), nullable=False, default="UNKNOWN")
    experience_level: Mapped[str] = mapped_column(String(30), nullable=False, default="UNKNOWN")
    min_experience_years: Mapped[Decimal | None] = mapped_column(Numeric(4, 1), nullable=True)
    max_experience_years: Mapped[Decimal | None] = mapped_column(Numeric(4, 1), nullable=True)
    internship_duration: Mapped[str | None] = mapped_column(String(100), nullable=True)
    internship_type: Mapped[str | None] = mapped_column(String(100), nullable=True)
    work_schedule: Mapped[str | None] = mapped_column(String(100), nullable=True)

    graduation_year_eligibility: Mapped[str] = mapped_column(
        String(30), nullable=False, default="UNCLEAR"
    )
    degree_eligibility: Mapped[str] = mapped_column(String(30), nullable=False, default="UNCLEAR")
    fresher_eligible: Mapped[str] = mapped_column(String(30), nullable=False, default="UNCLEAR")
    location_eligibility: Mapped[str] = mapped_column(String(30), nullable=False, default="UNCLEAR")
    eligibility_confidence: Mapped[str] = mapped_column(
        String(20), nullable=False, default="Unknown"
    )

    location: Mapped[str | None] = mapped_column(Text, nullable=True)
    normalized_location: Mapped[str | None] = mapped_column(Text, nullable=True)
    country: Mapped[str | None] = mapped_column(String(100), nullable=True)
    workplace_type: Mapped[str] = mapped_column(String(20), nullable=False, default="UNKNOWN")
    remote_eligibility: Mapped[str] = mapped_column(String(30), nullable=False, default="UNKNOWN")
    relocation_support: Mapped[str] = mapped_column(String(20), nullable=False, default="UNKNOWN")

    job_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    application_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    source_url: Mapped[str | None] = mapped_column(Text, nullable=True)

    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    posted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    source_updated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    application_deadline: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    last_checked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_verified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    status: Mapped[str] = mapped_column(String(20), nullable=False, default="UNKNOWN")
    lifecycle_state: Mapped[str] = mapped_column(
        String(20), nullable=False, default="OPEN", server_default=text("'OPEN'")
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    closure_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    consecutive_missing_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status_changed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    lifecycle_changed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    raw_payload: Mapped[dict[str, Any]] = mapped_column(JSONVariant, nullable=False, default=dict)
    extraction_metadata: Mapped[dict[str, Any]] = mapped_column(
        JSONVariant, nullable=False, default=dict
    )
    field_provenance: Mapped[dict[str, Any]] = mapped_column(
        JSONVariant, nullable=False, default=dict
    )
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    canonical_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    deduplication_key: Mapped[str] = mapped_column(String(255), nullable=False)

    company: Mapped[Company] = relationship()
    status_history: Mapped[list[JobStatusHistory]] = relationship(
        back_populates="job", cascade="all, delete-orphan"
    )
    lifecycle_events: Mapped[list[JobLifecycleEvent]] = relationship(
        back_populates="job", cascade="all, delete-orphan"
    )
    application: Mapped[JobApplication | None] = relationship(
        back_populates="job", uselist=False, cascade="all, delete-orphan"
    )

    __table_args__ = (
        UniqueConstraint("company_id", "deduplication_key", name="uq_jobs_company_dedup_key"),
        Index(
            "uq_jobs_company_provider_external_id",
            "company_id",
            "source_provider",
            "external_job_id",
            unique=True,
            sqlite_where=text("external_job_id IS NOT NULL"),
            postgresql_where=text("external_job_id IS NOT NULL"),
        ),
        CheckConstraint(
            "role_classification_confidence IN ('High','Medium','Low')",
            name="ck_jobs_role_conf",
        ),
        CheckConstraint(
            "employment_type IN ('INTERNSHIP','FULL_TIME','PART_TIME','CONTRACT','APPRENTICESHIP','UNKNOWN')",
            name="ck_jobs_employment_type",
        ),
        CheckConstraint(
            "experience_level IN ('INTERNSHIP','STUDENT','GRADUATE','FRESHER','ENTRY_LEVEL','MID_LEVEL','SENIOR','UNKNOWN')",
            name="ck_jobs_experience_level",
        ),
        CheckConstraint(
            "graduation_year_eligibility IN ('ELIGIBLE','LIKELY_ELIGIBLE','UNCLEAR','NOT_ELIGIBLE')",
            name="ck_jobs_grad_year_elig",
        ),
        CheckConstraint(
            "degree_eligibility IN ('ELIGIBLE','LIKELY_ELIGIBLE','UNCLEAR','NOT_ELIGIBLE')",
            name="ck_jobs_degree_elig",
        ),
        CheckConstraint(
            "fresher_eligible IN ('ELIGIBLE','LIKELY_ELIGIBLE','UNCLEAR','NOT_ELIGIBLE')",
            name="ck_jobs_fresher_elig",
        ),
        CheckConstraint(
            "location_eligibility IN ('ELIGIBLE','LIKELY_ELIGIBLE','UNCLEAR','NOT_ELIGIBLE')",
            name="ck_jobs_location_elig",
        ),
        CheckConstraint(
            "eligibility_confidence IN ('High','Medium','Low','Unknown')",
            name="ck_jobs_elig_conf",
        ),
        CheckConstraint(
            "workplace_type IN ('ON_SITE','HYBRID','REMOTE','UNKNOWN')",
            name="ck_jobs_workplace_type",
        ),
        CheckConstraint(
            "remote_eligibility IN ('REMOTE_INDIA','REMOTE_RESTRICTED_OTHER','REMOTE_GLOBAL_UNVERIFIED','NOT_REMOTE','UNKNOWN')",
            name="ck_jobs_remote_eligibility",
        ),
        CheckConstraint(
            "relocation_support IN ('YES','NO','UNKNOWN')",
            name="ck_jobs_relocation_support",
        ),
        CheckConstraint(
            "status IN ('OPEN','CLOSED','EXPIRED','UNKNOWN')",
            name="ck_jobs_status",
        ),
        Index("idx_jobs_company_status", "company_id", "status"),
        Index("idx_jobs_lifecycle_state", "lifecycle_state"),
        Index("idx_jobs_company_canonical_url", "company_id", "canonical_url"),
        Index("idx_jobs_employment_experience", "employment_type", "experience_level"),
        Index("idx_jobs_role_family", "role_family"),
        Index("idx_jobs_source_provider", "source_provider"),
        Index("idx_jobs_last_seen_at", "last_seen_at"),
        Index("idx_jobs_remote_eligibility", "remote_eligibility"),
    )


class JobStatusHistory(Base):
    """Audit trail of job status transitions and closure reasons."""

    __tablename__ = "job_status_history"

    history_id: Mapped[uuid.UUID] = mapped_column(GUID(), primary_key=True, default=uuid.uuid4)
    job_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False
    )
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID(), ForeignKey("job_discovery_runs.run_id", ondelete="SET NULL"), nullable=True
    )
    previous_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    new_status: Mapped[str] = mapped_column(String(20), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    changed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    job: Mapped[Job] = relationship(back_populates="status_history")

    __table_args__ = (
        CheckConstraint(
            "new_status IN ('OPEN','CLOSED','EXPIRED','UNKNOWN')",
            name="ck_job_status_history_new_status",
        ),
        Index("idx_job_status_history_job_id", "job_id", "changed_at"),
    )


class DiscoveryBatchRun(Base):
    """Persistent parent record for each scheduled or manual batch discovery run."""

    __tablename__ = "discovery_batch_runs"

    batch_run_id: Mapped[uuid.UUID] = mapped_column(GUID(), primary_key=True, default=uuid.uuid4)
    trigger_type: Mapped[str] = mapped_column(String(20), nullable=False, default="manual")
    overall_status: Mapped[str] = mapped_column(String(30), nullable=False, default="RUNNING")
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    companies_targeted: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    companies_succeeded: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    companies_empty: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    companies_partial: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    companies_failed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    companies_blocked: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    companies_unsupported: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    raw_jobs_fetched: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    new_jobs_inserted: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    existing_jobs_updated: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    duplicate_jobs_detected: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    rejected_jobs_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    jobs_marked_aging: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    jobs_marked_stale: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    jobs_marked_closed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    jobs_reopened: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    http_429_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    http_403_captcha_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    dry_run: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    lifecycle_dry_run: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    error_summary: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONVariant, nullable=False, default=list
    )
    provider_summary: Mapped[dict[str, Any]] = mapped_column(
        JSONVariant, nullable=False, default=dict
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    __table_args__ = (
        CheckConstraint(
            "trigger_type IN ('scheduled','manual')",
            name="ck_discovery_batch_runs_trigger",
        ),
        CheckConstraint(
            "overall_status IN ('RUNNING','COMPLETED','COMPLETED_WITH_ERRORS','FAILED','CANCELLED')",
            name="ck_discovery_batch_runs_status",
        ),
        Index("idx_discovery_batch_runs_started_at", "started_at"),
        Index("idx_discovery_batch_runs_status", "overall_status"),
    )


class JobLifecycleEvent(Base):
    """Historical audit trail of job lifecycle transitions (OPEN/AGING/STALE/CLOSED/REOPENED)."""

    __tablename__ = "job_lifecycle_events"

    event_id: Mapped[uuid.UUID] = mapped_column(GUID(), primary_key=True, default=uuid.uuid4)
    job_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False
    )
    batch_run_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID(), ForeignKey("discovery_batch_runs.batch_run_id", ondelete="SET NULL"), nullable=True
    )
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID(), ForeignKey("job_discovery_runs.run_id", ondelete="SET NULL"), nullable=True
    )
    previous_state: Mapped[str | None] = mapped_column(String(20), nullable=True)
    new_state: Mapped[str] = mapped_column(String(20), nullable=False)
    previous_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    new_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    evidence: Mapped[dict[str, Any]] = mapped_column(JSONVariant, nullable=False, default=dict)
    dry_run: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    job: Mapped[Job] = relationship(back_populates="lifecycle_events")

    __table_args__ = (
        CheckConstraint(
            "new_state IN ('OPEN','AGING','STALE','CLOSED','REOPENED')",
            name="ck_job_lifecycle_events_new_state",
        ),
        Index("idx_job_lifecycle_events_job_id", "job_id", "created_at"),
        Index("idx_job_lifecycle_events_batch_run_id", "batch_run_id"),
    )


class ProviderSchedulerState(Base):
    """Persistent per-provider scheduling, cooldown, and observability counters."""

    __tablename__ = "provider_scheduler_states"

    provider_name: Mapped[str] = mapped_column(String(100), primary_key=True)
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    interval_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=60)
    last_attempted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_succeeded_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    consecutive_failures: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cooldown_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    total_runs: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_failures: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_429: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_403_captcha: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_retries: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )


class SchedulerControlState(Base):
    """Singleton persistent scheduler state and distributed/process lease lock."""

    __tablename__ = "scheduler_control_states"

    scheduler_name: Mapped[str] = mapped_column(String(50), primary_key=True, default="default")
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="STOPPED")
    is_paused: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    stop_requested: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    interval_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=60)
    active_batch_run_id: Mapped[uuid.UUID | None] = mapped_column(GUID(), nullable=True)
    active_owner_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    heartbeat_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_run_started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_run_completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    next_run_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    __table_args__ = (
        CheckConstraint(
            "status IN ('STOPPED','RUNNING','PAUSED','STOPPING')",
            name="ck_scheduler_control_status",
        ),
    )


class JobApplication(Base):
    """Phase 5 personal application tracker state per job posting."""

    __tablename__ = "job_applications"

    application_id: Mapped[uuid.UUID] = mapped_column(GUID(), primary_key=True, default=uuid.uuid4)
    job_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="SAVED")
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    applied_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    resume_version: Mapped[str | None] = mapped_column(String(100), nullable=True)
    saved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    applied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_status_changed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    job: Mapped[Job] = relationship(back_populates="application")
    history: Mapped[list[JobApplicationHistory]] = relationship(
        back_populates="application",
        cascade="all, delete-orphan",
        order_by="JobApplicationHistory.changed_at.desc()",
    )

    __table_args__ = (
        CheckConstraint(
            "status IN ('SAVED','APPLIED','INTERVIEW','OFFER','REJECTED','SKIPPED')",
            name="ck_job_applications_status",
        ),
        Index("idx_job_applications_status_changed", "status", "last_status_changed_at"),
    )


class JobApplicationHistory(Base):
    """Audit trail of personal application status and notes transitions."""

    __tablename__ = "job_application_history"

    history_id: Mapped[uuid.UUID] = mapped_column(GUID(), primary_key=True, default=uuid.uuid4)
    application_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("job_applications.application_id", ondelete="CASCADE"), nullable=False
    )
    job_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False
    )
    previous_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    new_status: Mapped[str] = mapped_column(String(20), nullable=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    changed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    application: Mapped[JobApplication] = relationship(back_populates="history")

    __table_args__ = (
        CheckConstraint(
            "new_status IN ('SAVED','APPLIED','INTERVIEW','OFFER','REJECTED','SKIPPED')",
            name="ck_job_application_history_new_status",
        ),
        Index("idx_job_application_history_job_id", "job_id", "changed_at"),
        Index("idx_job_application_history_app_id", "application_id", "changed_at"),
    )
