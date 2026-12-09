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
    application_deadline: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    last_verified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )

    status: Mapped[str] = mapped_column(String(20), nullable=False, default="UNKNOWN")
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    closure_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    consecutive_missing_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status_changed_at: Mapped[datetime | None] = mapped_column(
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
