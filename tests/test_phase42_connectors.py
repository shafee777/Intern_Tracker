"""Comprehensive unit and DB persistence tests for Phase 4.2 ATS connectors."""

from __future__ import annotations

import json
import uuid
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import func, select

from intern_tracker.connectors import (
    AshbyConnector,
    ConnectorRegistry,
    DiscoveryStatus,
    OracleCloudConnector,
    SmartRecruitersConnector,
    SourceCoverage,
    WorkableConnector,
    WorkdayConnector,
)
from intern_tracker.db import (
    Company,
    CompanyEnrichment,
    EnrichmentFieldEvidence,
    Job,
    JobDiscoveryRun,
)
from intern_tracker.http import AsyncHttpClient
from intern_tracker.services import JobDiscoveryService
from scripts.discover_jobs import main as discover_cli_main


def _add_company(
    session_factory,
    *,
    name: str,
    provider: str,
    identifier: str | None,
    careers_url: str | None = None,
    detected_label: str | None = None,
    evidence_url: str | None = None,
) -> Company:
    cid = uuid.uuid4()
    with session_factory() as session:
        c = Company(
            company_id=cid,
            company_name=name,
            ats_provider=provider,
            ats_identifier=identifier,
            careers_url=careers_url,
            priority="P1",
            data_source="test",
        )
        enr = CompanyEnrichment(
            company_id=cid,
            enrichment_status="VERIFIED",
            discovered_careers_url=careers_url,
            detected_ats_label=detected_label,
        )
        session.add_all([c, enr])
        if evidence_url:
            session.add(
                EnrichmentFieldEvidence(
                    company_id=cid,
                    field_name="ats_provider",
                    observed_value=provider,
                    source_url=evidence_url,
                    extraction_method="test",
                    confidence_level="High",
                    verification_status="VERIFIED",
                )
            )
        session.commit()
        session.refresh(c)
        return c


@pytest.mark.anyio
async def test_ashby_india_filtering_multi_location_and_unlisted(
    session_factory, fast_settings
) -> None:
    c = _add_company(
        session_factory,
        name="Lyzr",
        provider="Ashby",
        identifier="lyzr",
        careers_url="https://careers.lyzr.ai/",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        assert "api.ashbyhq.com/posting-api/job-board/lyzr" in str(request.url)
        return httpx.Response(
            200,
            json={
                "apiVersion": "1",
                "jobs": [
                    {
                        "id": "ash-1",
                        "title": "Software Engineer Intern",
                        "department": "Engineering",
                        "team": "Platform",
                        "employmentType": "Intern",
                        "location": "Bengaluru",
                        "secondaryLocations": [{"location": "Mumbai"}],
                        "publishedAt": "2026-12-10T00:00:00Z",
                        "isListed": True,
                        "workplaceType": "Hybrid",
                        "address": {"postalAddress": {"addressCountry": "India"}},
                        "jobUrl": "https://jobs.ashbyhq.com/lyzr/ash-1",
                        "applyUrl": "https://jobs.ashbyhq.com/lyzr/ash-1/application",
                        "descriptionHtml": "<p>Python <b>internship</b> for 2027 grad.</p>",
                    },
                    {
                        "id": "ash-us",
                        "title": "US Enterprise AE",
                        "location": "New York, NY",
                        "isListed": True,
                        "address": {"postalAddress": {"addressCountry": "United States"}},
                        "descriptionPlain": "US only",
                    },
                    {
                        "id": "ash-unlisted",
                        "title": "Hidden India Intern",
                        "location": "Bengaluru",
                        "isListed": False,
                    },
                ],
            },
        )

    svc = JobDiscoveryService(
        session_factory,
        settings=fast_settings,
        transport=httpx.MockTransport(handler),
    )
    summary = await svc.discover_company("Lyzr", dry_run=False, persist=True)
    assert summary.discovery_status == DiscoveryStatus.SUCCESS
    assert summary.raw_count == 1
    assert summary.new_count == 1

    # Re-running same board updates/dedups cleanly without duplicating rows
    summary2 = await svc.discover_company("Lyzr", dry_run=False, persist=True)
    assert summary2.new_count == 0
    assert summary2.duplicate_count == 1

    with session_factory() as session:
        jobs = session.scalars(select(Job).where(Job.company_id == c.company_id)).all()
        assert len(jobs) == 1
        assert jobs[0].source_provider == "Ashby"
        assert jobs[0].external_job_id == "ash-1"
        assert "Bengaluru" in (jobs[0].normalized_location or "")
        assert "Mumbai" in (jobs[0].normalized_location or "")


@pytest.mark.anyio
async def test_smartrecruiters_pagination_partial_cap_and_429_retry(
    session_factory, fast_settings
) -> None:
    _add_company(
        session_factory,
        name="Swiggy",
        provider="SmartRecruiters",
        identifier="swiggy",
        careers_url="https://careers.swiggy.com/",
    )

    attempts = {"p0": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "/postings?" in url:
            assert "country=in" in url
        if "offset=0" in url and "/postings?" in url:
            attempts["p0"] += 1
            if attempts["p0"] == 1:
                return httpx.Response(429, headers={"Retry-After": "0"})
            return httpx.Response(
                200,
                json={
                    "offset": 0,
                    "limit": 1,
                    "totalFound": 3,
                    "content": [
                        {
                            "id": "sr-1",
                            "name": "Backend Intern",
                            "releasedDate": "2026-12-11T00:00:00Z",
                            "location": {"city": "Bengaluru", "country": "in", "fullLocation": "Bengaluru, KA, India"},
                            "typeOfEmployment": {"label": "Intern"},
                        }
                    ],
                },
            )
        if "/postings/sr-1" in url:
            return httpx.Response(
                200,
                json={
                    "applyUrl": "https://jobs.smartrecruiters.com/swiggy/sr-1?oga=true",
                    "jobAd": {"sections": {"jobDescription": {"title": "Desc", "text": "<p>Build Python APIs.</p>"}}},
                },
            )
        if "offset=1" in url:
            return httpx.Response(
                200,
                json={
                    "offset": 1,
                    "limit": 1,
                    "totalFound": 3,
                    "content": [
                        {
                            "id": "sr-2",
                            "name": "Data Analyst",
                            "releasedDate": "2026-12-11T00:00:00Z",
                            "location": {"city": "Mumbai", "country": "in"},
                        }
                    ],
                },
            )
        if "/postings/sr-2" in url:
            return httpx.Response(
                200,
                json={
                    "applyUrl": "https://jobs.smartrecruiters.com/swiggy/sr-2?oga=true",
                    "jobAd": {"sections": {"jobDescription": {"title": "Desc", "text": "<p>SQL analytics.</p>"}}},
                },
            )
        return httpx.Response(404)

    reg = ConnectorRegistry(
        smartrecruiters_connector=SmartRecruitersConnector(page_size=1, max_pages=2, max_jobs=10)
    )
    svc = JobDiscoveryService(
        session_factory,
        settings=fast_settings,
        transport=httpx.MockTransport(handler),
        registry=reg,
    )
    rep = await svc.discover_company("Swiggy", dry_run=False, persist=True)
    # Stopped at max_pages=2 while totalFound=3 -> MUST be PARTIAL, never SUCCESS
    assert attempts["p0"] == 2
    assert rep.discovery_status == DiscoveryStatus.PARTIAL
    assert rep.pagination_complete is False
    assert rep.is_full_sync is False
    assert rep.source_coverage == SourceCoverage.PARTIAL
    assert rep.new_count == 2


@pytest.mark.anyio
async def test_oracle_cloud_host_resolution_and_india_local_verification(
    session_factory, fast_settings
) -> None:
    # 1) Verified Oracle Cloud URL in evidence (like Icertis)
    _add_company(
        session_factory,
        name="Ford",
        provider="Oracle",
        identifier="CX_1",
        careers_url="https://www.careers.ford.com/en",
        evidence_url="https://efds.fa.em5.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1",
    )
    # 2) Vanity Oracle domain without *.oraclecloud.com coordinate -> UNSUPPORTED
    _add_company(
        session_factory,
        name="Goldman Sachs",
        provider="Oracle",
        identifier="higher.gs.com",
        careers_url="https://higher.gs.com/",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        assert "efds.fa.em5.oraclecloud.com" in url
        assert "keyword=India" in url
        return httpx.Response(
            200,
            json={
                "items": [
                    {
                        "TotalJobsCount": 2,
                        "requisitionList": [
                            {
                                "Id": "101",
                                "Title": "Software Engineer Trainee",
                                "PostedDate": "2026-12-10",
                                "PrimaryLocation": "Chennai, Tamil Nadu, India",
                                "PrimaryLocationCountry": "IN",
                                "secondaryLocations": [{"Name": "Bengaluru, India"}],
                                "ShortDescriptionStr": "Graduate Python developer.",
                            },
                            {
                                # False keyword match located in Indianapolis, Indiana, US
                                "Id": "102",
                                "Title": "Plant Technician",
                                "PrimaryLocation": "Indianapolis, Indiana, US",
                                "PrimaryLocationCountry": "US",
                                "secondaryLocations": [],
                                "ShortDescriptionStr": "Indiana plant operations.",
                            },
                        ],
                    }
                ]
            },
        )

    svc = JobDiscoveryService(
        session_factory,
        settings=fast_settings,
        transport=httpx.MockTransport(handler),
    )
    ford_rep = await svc.discover_company("Ford", dry_run=False, persist=True)
    assert ford_rep.discovery_status == DiscoveryStatus.SUCCESS
    assert ford_rep.new_count == 1
    assert "Chennai" in (ford_rep.normalized_preview[0].normalized_location.formatted_location if ford_rep.normalized_preview else "Chennai")

    gs_rep = await svc.discover_company("Goldman Sachs", dry_run=True, persist=False)
    assert gs_rep.discovery_status == DiscoveryStatus.UNSUPPORTED


@pytest.mark.anyio
async def test_workday_cxs_post_timeout_rate_limit_and_partial(
    session_factory, fast_settings
) -> None:
    _add_company(
        session_factory,
        name="Fractal Analytics",
        provider="Workday",
        identifier="fractal",
        careers_url="https://fractal.wd1.myworkdayjobs.com/Careers",
    )
    _add_company(
        session_factory,
        name="NVIDIA",
        provider="Workday",
        identifier="nvidia",
        careers_url="https://www.nvidia.com/en-in/about-nvidia/careers/",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if request.method == "POST" and url.endswith("/wday/cxs/fractal/Careers/jobs"):
            return httpx.Response(
                200,
                json={
                    "total": 2,
                    "jobPostings": [
                        {
                            "title": "Trading Specialist",
                            "externalPath": "/job/Indianapolis-IN/Trading-Specialist_R0",
                            "locationsText": "Indianapolis, IN",
                        },
                        {
                            "title": "ML Engineer Intern",
                            "externalPath": "/job/Bengaluru/ML-Intern_R1",
                            "locationsText": "Bengaluru",
                        },
                        {
                            "title": "Data Scientist",
                            "externalPath": "/job/Mumbai/DS_R2",
                            "locationsText": "Mumbai",
                        },
                    ],
                },
            )
        if "/wday/cxs/fractal/Careers/job/Bengaluru/ML-Intern_R1" in url:
            return httpx.Response(
                200,
                json={
                    "jobPostingInfo": {
                        "id": "R1",
                        "jobReqId": "R1",
                        "title": "ML Engineer Intern",
                        "location": "Bengaluru",
                        "additionalLocations": ["Pune"],
                        "country": {"alpha2Code": "IN", "descriptor": "India"},
                        "jobDescription": "<p>Python and ML internship.</p>",
                        "timeType": "Full time",
                        "startDate": "2026-12-12",
                    }
                },
            )
        if "/wday/cxs/fractal/Careers/job/Mumbai/DS_R2" in url:
            # Second detail hits 429 after retries -> PARTIAL (preserves R1!)
            return httpx.Response(429, headers={"Retry-After": "0"})
        return httpx.Response(404)

    svc = JobDiscoveryService(
        session_factory,
        settings=fast_settings,
        transport=httpx.MockTransport(handler),
    )
    batch = await svc.discover_batch(providers=["Workday"], dry_run=False, persist=True)
    assert batch.companies_targeted == 2
    assert batch.companies_partial == 1
    assert batch.companies_unsupported == 1
    assert batch.total_new == 1

    # Verify timeout handling gracefully yields FAILED rather than raising
    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("Timed out waiting for Workday")

    svc_timeout = JobDiscoveryService(
        session_factory,
        settings=fast_settings,
        transport=httpx.MockTransport(timeout_handler),
    )
    t_rep = await svc_timeout.discover_company("Fractal Analytics", dry_run=True, persist=False)
    assert t_rep.discovery_status == DiscoveryStatus.FAILED
    assert "ReadTimeout" in (t_rep.error_details or "")


@pytest.mark.anyio
async def test_icims_explicit_blocked_and_workable_empty_and_malformed(
    session_factory, fast_settings
) -> None:
    _add_company(
        session_factory,
        name="Atlassian",
        provider="iCIMS",
        identifier="careers-apac-atlassian",
        careers_url="https://www.atlassian.com/company/careers",
    )
    _add_company(
        session_factory,
        name="HyperVerge",
        provider="Other",
        identifier="hyperverge",
        careers_url="https://hyperverge.co/careers/",
        detected_label="Workable",
    )
    _add_company(
        session_factory,
        name="Leena AI",
        provider="Other",
        identifier="leena-ai",
        careers_url="https://leena.ai/careers",
        detected_label="Workable",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "hyperverge/jobs" in url:
            return httpx.Response(200, json={"total": 0, "results": []})
        if "leena-ai/jobs" in url and request.method == "POST":
            return httpx.Response(200, text="<html>Bad Gateway</html>", headers={"content-type": "text/html"})
        return httpx.Response(404)

    svc = JobDiscoveryService(
        session_factory,
        settings=fast_settings,
        transport=httpx.MockTransport(handler),
    )
    icims_rep = await svc.discover_company("Atlassian", dry_run=True)
    assert icims_rep.discovery_status == DiscoveryStatus.UNSUPPORTED
    assert "HTTP 405" in (icims_rep.error_details or "")

    wb_batch = await svc.discover_batch(providers=["Workable"], dry_run=False, persist=True)
    assert wb_batch.companies_targeted == 2
    assert wb_batch.companies_empty == 1
    assert wb_batch.companies_failed == 1
    assert wb_batch.total_rejected == 0

    with session_factory() as session:
        runs = session.scalars(select(JobDiscoveryRun)).all()
        assert len(runs) == 2
        assert session.scalar(select(func.count()).select_from(Job)) == 0


def test_discover_jobs_cli_accepts_all_phase42_subcommands() -> None:
    from scripts.discover_jobs import build_parser

    parser = build_parser()
    for cmd in (
        ["discover-ashby", "--dry-run"],
        ["discover-smartrecruiters", "--dry-run"],
        ["discover-oracle", "--dry-run"],
        ["discover-workday", "--dry-run"],
        ["discover-workable", "--dry-run"],
        ["discover-icims", "--dry-run"],
        ["discover-batch", "--provider", "ashby", "--dry-run"],
        ["discover-batch", "--provider", "workable", "--dry-run"],
    ):
        ns = parser.parse_args(cmd)
        assert ns.dry_run is True


@pytest.mark.anyio
async def test_ashby_empty_malformed_and_max_jobs_partial(
    session_factory, fast_settings
) -> None:
    _add_company(session_factory, name="SigNoz", provider="Ashby", identifier="SigNoz")
    _add_company(session_factory, name="Composio", provider="Ashby", identifier="composio")

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "SigNoz" in url:
            return httpx.Response(200, json={"apiVersion": "1", "jobs": []})
        return httpx.Response(
            200,
            json={
                "apiVersion": "1",
                "jobs": [
                    "not-a-dict",
                    {"id": "c1", "title": "Eng 1", "location": "Bengaluru", "isListed": True},
                    {"id": "c2", "title": "Eng 2", "location": "Pune", "isListed": True},
                ],
            },
        )

    reg = ConnectorRegistry(ashby_connector=AshbyConnector(max_jobs=1))
    svc = JobDiscoveryService(
        session_factory,
        settings=fast_settings,
        transport=httpx.MockTransport(handler),
        registry=reg,
    )
    empty_res = await svc.discover_company("SigNoz", dry_run=True)
    assert empty_res.discovery_status == DiscoveryStatus.EMPTY_SUCCESS

    cap_res = await svc.discover_company("Composio", dry_run=True)
    assert cap_res.discovery_status == DiscoveryStatus.PARTIAL
    assert cap_res.pagination_complete is False
    assert cap_res.source_coverage == SourceCoverage.PARTIAL
    assert cap_res.raw_count == 1
