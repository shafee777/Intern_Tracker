"""Tests for manual verification batch persistence."""

from __future__ import annotations

from pathlib import Path

from sqlalchemy import func, select

from intern_tracker.db import Company, EnrichmentAuditLog, EnrichmentFieldEvidence
from intern_tracker.services.manual_verification import (
    ManualVerificationItem,
    apply_manual_verifications,
)
from intern_tracker.services.seed_loader import load_companies_from_json


def test_manual_verification_dry_run_and_persist(session_factory, tmp_path: Path) -> None:
    with session_factory() as session:
        load_companies_from_json(session, mode="insert-only")

    items = [
        ManualVerificationItem(
            company_name="Cisco",
            careers_url="https://careers.cisco.com/global/en/home",
            ats_provider="Workday",
            ats_identifier="cisco",
            job_source_type="Browser",
            ats_verified=True,
        ),
        ManualVerificationItem(
            company_name="Oracle",
            careers_url="https://careers.oracle.com/",
            ats_provider="Oracle",
            ats_identifier="jobsearch",
            job_source_type="HTML",
            ats_verified=False,
            notes="PlannedOutage maintenance observed",
        ),
    ]

    dry = apply_manual_verifications(session_factory, items, dry_run=True)
    assert dry["dry_run"] is True
    with session_factory() as session:
        cisco = session.scalar(select(Company).where(Company.company_name == "Cisco"))
        assert cisco is not None
        assert cisco.careers_url is None
        assert session.scalar(select(func.count()).select_from(EnrichmentAuditLog)) == 0

    applied = apply_manual_verifications(session_factory, items, dry_run=False)
    assert applied["dry_run"] is False
    assert applied["sqlite_integrity"]["passed"] is True
    with session_factory() as session:
        cisco = session.scalar(select(Company).where(Company.company_name == "Cisco"))
        oracle = session.scalar(select(Company).where(Company.company_name == "Oracle"))
        assert cisco is not None and cisco.careers_url == "https://careers.cisco.com/global/en/home"
        assert cisco.ats_provider == "Workday" and cisco.ats_identifier == "cisco"
        assert cisco.enrichment is not None and cisco.enrichment.enrichment_status == "VERIFIED"

        assert oracle is not None and oracle.careers_url == "https://careers.oracle.com/"
        assert oracle.ats_provider == "Oracle" and oracle.ats_identifier == "jobsearch"
        assert oracle.enrichment is not None and oracle.enrichment.enrichment_status == "PARTIALLY_VERIFIED"
        assert session.scalar(select(func.count()).select_from(EnrichmentFieldEvidence)) >= 6
        assert session.scalar(select(func.count()).select_from(EnrichmentAuditLog)) == 2
