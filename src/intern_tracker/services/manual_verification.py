"""Provenance-tracked manual verification updater reusing EnrichmentRepository."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from intern_tracker.db.models import Company, CompanyEnrichment
from intern_tracker.schemas.enrichment import (
    PERMITTED_ATS_PROVIDERS,
    PERMITTED_JOB_SOURCE_TYPES,
    ATSDetectionResult,
    CareersDiscoveryResult,
    CompanyEnrichmentBundle,
    ConfidenceLevel,
    ContactDiscoveryResult,
    EnrichmentStatus,
    FieldEvidenceRecord,
    ResearchEnrichmentResult,
    VerificationStatus,
)
from intern_tracker.services.db_updater import EnrichmentRepository
from intern_tracker.services.deepseek_integration import (
    backup_sqlite_database,
    verify_sqlite_integrity,
)


class ManualVerificationItem(BaseModel):
    """Validated manual verification input for one company."""

    company_name: str
    careers_url: str
    careers_source_url: str | None = None
    ats_provider: str = "Unknown"
    ats_label: str | None = None
    ats_identifier: str | None = None
    ats_source_url: str | None = None
    job_source_type: str = "Unknown"
    job_source_label: str | None = None
    ats_verified: bool = True
    india_locations: list[str] = Field(default_factory=list)
    internship_eligible: str = "Unknown"
    notes: str | None = None
    extraction_method: str = "manual_verification"


def apply_manual_verifications(
    session_factory: sessionmaker[Session],
    items: list[ManualVerificationItem],
    *,
    dry_run: bool = True,
    db_path_for_backup: Path | None = None,
) -> dict[str, Any]:
    """Apply validated manual verifications via EnrichmentRepository with optional SQLite backup."""
    backup_path: Path | None = None
    if not dry_run and db_path_for_backup is not None and db_path_for_backup.exists():
        backup_path = backup_sqlite_database(db_path_for_backup)

    repo = EnrichmentRepository()
    run_id = uuid.uuid4()
    results: list[dict[str, Any]] = []

    with session_factory() as session:
        for item in items:
            if item.ats_provider not in PERMITTED_ATS_PROVIDERS:
                raise ValueError(f"Invalid ats_provider: {item.ats_provider}")
            if item.job_source_type not in PERMITTED_JOB_SOURCE_TYPES:
                raise ValueError(f"Invalid job_source_type: {item.job_source_type}")

            company = session.scalar(
                select(Company).where(Company.company_name == item.company_name)
            )
            if company is None:
                raise ValueError(f"Company not found in DB: {item.company_name}")

            enr = session.scalar(
                select(CompanyEnrichment).where(CompanyEnrichment.company_id == company.company_id)
            )
            prev_status = enr.enrichment_status if enr else "PENDING"

            careers_ev = FieldEvidenceRecord(
                field_name="careers_url",
                observed_value=item.careers_url,
                source_url=item.careers_source_url or item.careers_url,
                extraction_method=item.extraction_method,
                confidence_level=ConfidenceLevel.HIGH,
                verification_status=VerificationStatus.VERIFIED,
                notes=item.notes or "Manually verified official careers portal",
            )
            careers = CareersDiscoveryResult(
                careers_url=item.careers_url,
                verified=True,
                belongs_to_company=True,
                discovery_method=item.extraction_method,
                final_url=item.careers_url,
                evidence=[careers_ev],
            )

            ats_ev: list[FieldEvidenceRecord] = []
            ats_label = item.ats_label or item.ats_provider
            js_label = item.job_source_label or item.job_source_type
            ats_ver_status = (
                VerificationStatus.VERIFIED
                if (item.ats_provider != "Unknown" and item.ats_verified)
                else (
                    VerificationStatus.PARTIALLY_VERIFIED
                    if item.ats_provider != "Unknown"
                    else VerificationStatus.UNVERIFIED
                )
            )
            ats_conf = ConfidenceLevel.HIGH if ats_ver_status == VerificationStatus.VERIFIED else ConfidenceLevel.MEDIUM

            if item.ats_provider != "Unknown":
                ats_src = item.ats_source_url or item.careers_url
                ats_ev.extend(
                    [
                        FieldEvidenceRecord(
                            field_name="ats_provider",
                            observed_value={"ats_provider": item.ats_provider, "ats_label": ats_label},
                            source_url=ats_src,
                            extraction_method=item.extraction_method,
                            confidence_level=ats_conf,
                            verification_status=ats_ver_status,
                            notes=item.notes,
                        ),
                        FieldEvidenceRecord(
                            field_name="job_source_type",
                            observed_value={"job_source_type": item.job_source_type, "job_source_label": js_label},
                            source_url=ats_src,
                            extraction_method=item.extraction_method,
                            confidence_level=ats_conf,
                            verification_status=ats_ver_status,
                        ),
                    ]
                )
                if item.ats_identifier:
                    ats_ev.append(
                        FieldEvidenceRecord(
                            field_name="ats_identifier",
                            observed_value=item.ats_identifier,
                            source_url=ats_src,
                            extraction_method=item.extraction_method,
                            confidence_level=ats_conf,
                            verification_status=ats_ver_status,
                        )
                    )

            ats = ATSDetectionResult(
                ats_provider=item.ats_provider,
                ats_label=ats_label,
                ats_identifier=item.ats_identifier,
                job_source_type=item.job_source_type,
                job_source_label=js_label,
                endpoint_url=item.ats_source_url,
                endpoint_verified=(item.job_source_type == "API" and item.ats_verified),
                needs_manual_review=not (item.ats_provider != "Unknown" and item.ats_verified),
                notes=item.notes,
                evidence=ats_ev,
            )

            research_ev: list[FieldEvidenceRecord] = []
            if item.india_locations:
                research_ev.append(
                    FieldEvidenceRecord(
                        field_name="india_locations",
                        observed_value=item.india_locations,
                        source_url=item.careers_source_url or item.careers_url,
                        extraction_method=item.extraction_method,
                        confidence_level=ConfidenceLevel.HIGH,
                        verification_status=VerificationStatus.VERIFIED,
                    )
                )
            if item.internship_eligible != "Unknown":
                research_ev.append(
                    FieldEvidenceRecord(
                        field_name="internship_eligible",
                        observed_value=item.internship_eligible,
                        source_url=item.careers_source_url or item.careers_url,
                        extraction_method=item.extraction_method,
                        confidence_level=ConfidenceLevel.HIGH,
                        verification_status=VerificationStatus.VERIFIED,
                    )
                )
            research = ResearchEnrichmentResult(
                internship_eligible=item.internship_eligible,
                india_locations=item.india_locations,
                evidence=research_ev,
            )

            if item.ats_provider != "Unknown" and item.ats_verified:
                target_status = EnrichmentStatus.VERIFIED
                manual_reason = None
            else:
                target_status = EnrichmentStatus.PARTIALLY_VERIFIED
                manual_reason = item.notes

            bundle = CompanyEnrichmentBundle(
                company_id=company.company_id,
                company_name=company.company_name,
                status=target_status,
                careers=careers,
                ats=ats,
                research=research,
                contacts=ContactDiscoveryResult(),
                needs_manual_review_reason=manual_reason,
            )
            outcome = repo.apply_bundle(
                session,
                company,
                bundle,
                run_id=run_id,
                previous_status=prev_status,
                dry_run=dry_run,
            )
            results.append(outcome)

        integrity = verify_sqlite_integrity(session) if session.bind and session.bind.dialect.name == "sqlite" else {"passed": True}
        stats = repo.get_stats(session).model_dump()

    return {
        "run_id": str(run_id),
        "dry_run": dry_run,
        "backup_path": str(backup_path) if backup_path else None,
        "results": results,
        "stats_after": stats,
        "sqlite_integrity": integrity,
    }
