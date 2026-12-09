"""End-to-end enrichment pipeline tests: precedence, provenance, dry-run, retry, and report."""

from __future__ import annotations

import json
import uuid
from pathlib import Path

import httpx
import pytest
from sqlalchemy import func, select

from intern_tracker.db import (
    Company,
    CompanyEnrichment,
    EnrichmentAuditLog,
    EnrichmentFieldEvidence,
)
from intern_tracker.schemas.enrichment import (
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
from intern_tracker.services import CompanyEnrichmentService, EnrichmentRepository, generate_enrichment_report
from intern_tracker.services.seed_loader import load_companies_from_json


@pytest.mark.anyio
async def test_dry_run_performs_zero_db_mutations(
    session_factory, fast_settings
) -> None:
    cid = uuid.UUID("77f19926-3322-5602-871d-febea455b335")
    with session_factory() as session:
        load_companies_from_json(session, mode="insert-only")

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == "https://www.google.com":
            return httpx.Response(200, text='<html><a href="/careers">Careers</a></html>')
        if url == "https://www.google.com/careers":
            return httpx.Response(
                200,
                text='<html><body><a href="/jobs/1">SWE Intern</a><a href="/jobs/2">ML Intern</a></body></html>',
            )
        return httpx.Response(404)

    svc = CompanyEnrichmentService(
        session_factory,
        settings=fast_settings,
        transport=httpx.MockTransport(handler),
    )
    res = await svc.enrich_company_record(cid, dry_run=True)
    assert res["dry_run"] is True
    assert "careers_url" in res["fields_updated"]

    with session_factory() as session:
        google = session.get(Company, cid)
        assert google is not None
        assert google.careers_url is None
        assert google.last_verified_at is None
        assert session.scalar(select(func.count()).select_from(EnrichmentFieldEvidence)) == 0
        assert session.scalar(select(func.count()).select_from(EnrichmentAuditLog)) == 0


def test_higher_confidence_verified_data_not_overwritten_by_weaker_evidence(
    session_factory,
) -> None:
    cid = uuid.UUID("77f19926-3322-5602-871d-febea455b335")
    with session_factory() as session:
        load_companies_from_json(session, mode="insert-only")
        company = session.get(Company, cid)
        assert company is not None
        company.careers_url = "https://careers.google.com/"
        company.ats_provider = "Other"
        company.data_confidence = "High"
        session.add(
            EnrichmentFieldEvidence(
                evidence_id=uuid.uuid4(),
                company_id=cid,
                field_name="careers_url",
                observed_value="https://careers.google.com/",
                applied_value="https://careers.google.com/",
                source_url="https://www.google.com",
                extraction_method="manual_verification",
                confidence_level="High",
                verification_status="VERIFIED",
                was_applied=True,
            )
        )
        session.commit()

        weaker_bundle = CompanyEnrichmentBundle(
            company_id=cid,
            company_name="Google",
            status=EnrichmentStatus.PARTIALLY_VERIFIED,
            careers=CareersDiscoveryResult(
                careers_url="https://www.google.com/about/careers",
                verified=True,
                belongs_to_company=True,
                evidence=[
                    FieldEvidenceRecord(
                        field_name="careers_url",
                        observed_value="https://www.google.com/about/careers",
                        source_url="https://www.google.com",
                        confidence_level=ConfidenceLevel.MEDIUM,
                        verification_status=VerificationStatus.PARTIALLY_VERIFIED,
                    )
                ],
            ),
            ats=ATSDetectionResult(),
            research=ResearchEnrichmentResult(),
            contacts=ContactDiscoveryResult(),
        )
        repo = EnrichmentRepository()
        res = repo.apply_bundle(
            session,
            company,
            weaker_bundle,
            run_id=uuid.uuid4(),
            previous_status="VERIFIED",
            dry_run=False,
        )
        assert "careers_url" not in res["fields_updated"]
        refreshed = session.get(Company, cid)
        assert refreshed is not None
        assert refreshed.careers_url == "https://careers.google.com/"


@pytest.mark.anyio
async def test_full_enrichment_provenance_retry_and_report(
    session_factory, fast_settings, tmp_path: Path
) -> None:
    with session_factory() as session:
        load_companies_from_json(session, mode="insert-only")
        # Pick two companies to enrich
        composio = session.scalar(select(Company).where(Company.company_name == "Composio"))
        portkey = session.scalar(select(Company).where(Company.company_name == "Portkey"))
        assert composio is not None and portkey is not None
        c_id, p_id = composio.company_id, portkey.company_id

    fail_portkey = True

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == "https://composio.dev":
            return httpx.Response(200, text='<html><a href="https://jobs.ashbyhq.com/composio">Careers</a></html>')
        if url == "https://jobs.ashbyhq.com/composio":
            return httpx.Response(200, text="<html><title>Composio Jobs</title><body>Composio</body></html>")
        if url == "https://api.ashbyhq.com/posting-api/job-board/composio":
            return httpx.Response(
                200,
                text=json.dumps(
                    {"jobs": [{"title": "AI Engineering Intern", "location": "Bengaluru, India"}]}
                ),
            )
        if url == "https://portkey.ai":
            if fail_portkey:
                return httpx.Response(503, text="Service Unavailable")
            return httpx.Response(200, text='<html><a href="/careers">Careers</a></html>')
        if url == "https://portkey.ai/careers":
            return httpx.Response(
                200,
                text="<html><title>Portkey Careers</title><body><h1>Join our team</h1><p>Explore open roles.</p></body></html>",
            )
        return httpx.Response(404)

    svc = CompanyEnrichmentService(
        session_factory,
        settings=fast_settings,
        transport=httpx.MockTransport(handler),
    )
    results = await svc.enrich_companies(company_ids=[c_id, p_id])
    assert len(results) == 2

    with session_factory() as session:
        comp_row = session.get(Company, c_id)
        comp_enr = session.scalar(select(CompanyEnrichment).where(CompanyEnrichment.company_id == c_id))
        port_enr = session.scalar(select(CompanyEnrichment).where(CompanyEnrichment.company_id == p_id))
        assert comp_row is not None and comp_enr is not None and port_enr is not None
        assert comp_enr.enrichment_status == "VERIFIED"
        assert comp_row.ats_provider == "Ashby"
        assert comp_row.ats_identifier == "composio"
        assert comp_row.internship_eligible == "Yes"
        assert port_enr.enrichment_status == "FAILED"

        # Every applied field has provenance
        applied_evs = session.scalars(
            select(EnrichmentFieldEvidence).where(
                EnrichmentFieldEvidence.company_id == c_id,
                EnrichmentFieldEvidence.was_applied.is_(True),
            )
        ).all()
        applied_fields = {e.field_name for e in applied_evs}
        assert {"careers_url", "ats_provider", "ats_identifier", "job_source_type", "internship_eligible"} <= applied_fields
        for ev in applied_evs:
            assert ev.source_url is not None
            assert ev.retrieved_at is not None

    # Retry failed
    fail_portkey = False
    retried = await svc.enrich_companies(statuses=["FAILED"])
    assert len(retried) == 1
    assert retried[0]["status"] == "PARTIALLY_VERIFIED"

    # Report generation
    report_path = tmp_path / "enrichment_report.md"
    with session_factory() as session:
        md = generate_enrichment_report(session, output_path=report_path)
    assert report_path.exists()
    assert "| `VERIFIED` | 1 |" in md
    assert "| `PARTIALLY_VERIFIED` | 1 |" in md
    assert "Composio" in md
    assert "Portkey" in md
