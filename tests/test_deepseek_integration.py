"""Regression tests for DeepSeek JSON discovery inspection, verification, and safe DB integration."""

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
from intern_tracker.services.deepseek_integration import (
    backup_sqlite_database,
    inspect_application_url,
    run_deepseek_integration,
)
from intern_tracker.services.seed_loader import load_companies_from_json


def test_url_inspection_extracts_workday_oracle_and_rejects_aggregators() -> None:
    wd = inspect_application_url(
        "Flexera",
        {
            "application_url_original": "https://flexerasoftware.wd1.myworkdayjobs.com/en-US/FlexeraSoftware/job/Bangalore/Software-Engineer---Trainee_11099-1",
            "source_message_id": 100,
            "needs_review": False,
        },
    )
    assert wd.url_category == "ats_url"
    assert wd.ats_provider == "Workday"
    assert wd.ats_identifier == "flexerasoftware"
    assert wd.workday_tenant == "flexerasoftware"
    assert wd.workday_site_id == "FlexeraSoftware"

    oc = inspect_application_url(
        "JPMorgan",
        {
            "application_url_original": "https://jpmc.fa.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1001/job/210033535",
            "source_message_id": 98,
            "needs_review": False,
        },
    )
    assert oc.url_category == "ats_url"
    assert oc.ats_provider == "Oracle"
    assert oc.oracle_host == "jpmc.fa.oraclecloud.com"
    assert oc.oracle_site_id == "CX_1001"
    assert oc.ats_identifier == "CX_1001"

    # Never guess Greenhouse slug from gh_jid query param
    rh = inspect_application_url(
        "Robinhood",
        {
            "application_url_original": "https://careers.robinhood.com/openings?gh_jid=2255039",
            "source_message_id": 18,
            "needs_review": False,
        },
    )
    assert rh.ats_provider == "Unknown"
    assert rh.ats_identifier is None
    assert rh.official_domain == "robinhood.com"

    # Reject LinkedIn, shorteners, Google Forms, and aggregators as official ATS/careers
    for url, expected_cat in (
        ("https://www.linkedin.com/jobs/view/2169950591", "aggregator_or_social"),
        ("https://bit.ly/3cbjV9Y", "shortened_link"),
        ("https://docs.google.com/forms/d/e/1FAIpQLSf/viewform", "form_or_doc"),
        ("https://craydesi.com/cisco-is-hiring-business-analyst-job/", "aggregator_or_social"),
        ("https://www.elitmus.com/jobs/32718-principal-global", "aggregator_or_social"),
    ):
        res = inspect_application_url(
            "TestCo",
            {"application_url_original": url, "source_message_id": 1, "needs_review": True},
        )
        assert res.url_category == expected_cat
        assert res.official_careers_candidate is None
        assert res.ats_provider == "Unknown"


@pytest.mark.anyio
async def test_deepseek_dry_run_and_persist_respects_rules_and_prevents_duplicates(
    session_factory, fast_settings, tmp_path: Path
) -> None:
    with session_factory() as session:
        load_companies_from_json(session, mode="insert-only")
        # Give Google a High-confidence verified careers_url to confirm preservation
        google_cid = uuid.UUID("77f19926-3322-5602-871d-febea455b335")
        google = session.get(Company, google_cid)
        assert google is not None
        google.careers_url = "https://careers.google.com/"
        google.data_confidence = "High"
        session.add(
            EnrichmentFieldEvidence(
                evidence_id=uuid.uuid4(),
                company_id=google_cid,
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

    sample_json = {
        "extraction_metadata": {"unique_companies": 4},
        "companies": [
            {
                "company_name": "Innovacer",
                "applications": [
                    {
                        "application_url_original": "https://www.innovaccer.com/careers/4914023002",
                        "source_message_id": 101,
                        "posted_at": "2020-10-12T17:26:43",
                        "needs_review": False,
                    }
                ],
            },
            {
                "company_name": "Verkada",
                "applications": [
                    {
                        "application_url_original": "https://jobs.lever.co/verkada/f09d38f7-00d6-4c6f-96e5-29cf35a823b6",
                        "source_message_id": 14,
                        "posted_at": "2020-07-28T15:49:11",
                        "needs_review": False,
                    }
                ],
            },
            {
                "company_name": "Remote Students",
                "applications": [
                    {
                        "application_url_original": "https://docs.google.com/forms/d/e/1FAIpQLSf/viewform",
                        "source_message_id": 18,
                        "posted_at": "2020-07-28T15:51:34",
                        "needs_review": True,
                        "review_reason": "Google Form application page",
                    }
                ],
            },
            {
                "company_name": "Fractal",
                "applications": [
                    {
                        "application_url_original": "https://bit.ly/CLL_Active_Job_list",
                        "source_message_id": 11,
                        "posted_at": "2020-07-27T09:21:11",
                        "needs_review": True,
                    }
                ],
            },
        ],
    }
    json_file = tmp_path / "ds.json"
    json_file.write_text(json.dumps(sample_json), encoding="utf-8")

    def handler(request: httpx.Request) -> httpx.Response:
        u = str(request.url)
        if u.endswith("/robots.txt"):
            return httpx.Response(404)
        if u == "https://innovaccer.com":
            return httpx.Response(200, text='<html><a href="/careers">Careers</a></html>')
        if u == "https://innovaccer.com/careers":
            return httpx.Response(
                200,
                text="<html><title>Innovaccer Careers</title><body><h1>Open Roles</h1><a href='/jobs/1'>SWE</a><a href='/jobs/2'>ML</a></body></html>",
            )
        if u == "https://jobs.lever.co/verkada":
            return httpx.Response(
                200,
                text="<html><title>Verkada Jobs</title><body><h1>Verkada Open Positions</h1></body></html>",
            )
        if u == "https://api.lever.co/v0/postings/verkada?mode=json":
            return httpx.Response(
                200,
                json=[{"text": "Software Engineer Intern", "categories": {"location": "Bengaluru"}}],
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)

    # 1. Dry-run must leave DB completely untouched
    dry = await run_deepseek_integration(
        session_factory, json_path=json_file, dry_run=True, settings=fast_settings, transport=transport
    )
    assert dry["database_unchanged"] is True
    assert dry["persisted_snapshot_after"]["stats"]["total_companies"] == 241
    assert dry["input_summary"]["existing_company_matches"] == 1
    assert dry["input_summary"]["genuinely_new_candidates"] == 2
    assert dry["input_summary"]["ambiguous_existing_overlaps_skipped"] == 1

    # 2. Persist updates
    applied = await run_deepseek_integration(
        session_factory, json_path=json_file, dry_run=False, settings=fast_settings, transport=transport
    )
    assert applied["persisted_snapshot_after"]["stats"]["total_companies"] == 243
    assert applied["sqlite_integrity"]["passed"] is True

    with session_factory() as session:
        # Innovacer matched existing Innovaccer (no duplicate created)
        innovaccer = session.scalar(select(Company).where(Company.company_name == "Innovaccer"))
        assert innovaccer is not None
        assert innovaccer.careers_url == "https://innovaccer.com/careers"
        assert innovaccer.enrichment is not None
        assert innovaccer.enrichment.enrichment_status == "PARTIALLY_VERIFIED"

        # Verkada inserted & verified via live Lever API
        verkada = session.scalar(select(Company).where(Company.company_name == "Verkada"))
        assert verkada is not None
        assert verkada.ats_provider == "Lever"
        assert verkada.ats_identifier == "verkada"
        assert verkada.enrichment is not None
        assert verkada.enrichment.enrichment_status == "VERIFIED"

        # Remote Students inserted as NEEDS_MANUAL_REVIEW without Google Form as careers_url
        rs = session.scalar(select(Company).where(Company.company_name == "Remote Students"))
        assert rs is not None
        assert rs.careers_url is None
        assert rs.ats_provider == "Unknown"
        assert rs.enrichment is not None
        assert rs.enrichment.enrichment_status == "NEEDS_MANUAL_REVIEW"

        # Fractal was NOT duplicated; conflicting evidence attached to Fractal Analytics
        assert session.scalar(select(Company).where(Company.company_name == "Fractal")) is None
        assert session.scalar(select(func.count()).select_from(EnrichmentFieldEvidence).where(EnrichmentFieldEvidence.field_name == "deepseek_application_url")) == 4
        assert session.scalar(select(func.count()).select_from(EnrichmentAuditLog)) >= 3


def test_sqlite_backup_creates_valid_copy(tmp_path: Path) -> None:
    src = tmp_path / "test.db"
    src.write_bytes(b"")
    import sqlite3

    conn = sqlite3.connect(str(src))
    conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY)")
    conn.execute("INSERT INTO t VALUES (1)")
    conn.commit()
    conn.close()

    bak = backup_sqlite_database(src, backup_dir=tmp_path / "backups")
    assert bak.exists()
    bconn = sqlite3.connect(str(bak))
    assert bconn.execute("SELECT id FROM t").fetchall() == [(1,)]
    bconn.close()
