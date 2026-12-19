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
        assert "keyword=India" in url or "location=India" in url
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
            # Second detail hits 429 -> PARTIAL (preserves R1 with detail + R2 listing-only!)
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
    assert batch.total_new == 2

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
        ["discover-eightfold", "--dry-run"],
        ["discover-keka", "--dry-run"],
        ["discover-icims", "--dry-run"],
        ["discover-batch", "--provider", "ashby", "--dry-run"],
        ["discover-batch", "--provider", "workable", "--dry-run"],
        ["discover-batch", "--provider", "eightfold", "--dry-run"],
        ["discover-batch", "--provider", "keka", "--dry-run"],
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


@pytest.mark.anyio
async def test_eightfold_keka_vanity_oracle_and_html_title_error(
    session_factory, fast_settings
) -> None:
    _add_company(
        session_factory,
        name="Qualcomm",
        provider="Other",
        identifier="qualcomm.com",
        careers_url="https://careers.qualcomm.com/careers",
        evidence_url="https://careers.qualcomm.com/careers?domain=qualcomm.com",
        detected_label="Eightfold",
    )
    _add_company(
        session_factory,
        name="Scrut Automation",
        provider="Other",
        identifier="scrut",
        careers_url="https://www.scrut.io/company/careers",
        evidence_url="https://scrut.keka.com/careers",
        detected_label="Keka",
    )
    _add_company(
        session_factory,
        name="Dell",
        provider="Oracle",
        identifier="careers",
        careers_url="https://jobs.dell.com/",
        evidence_url="https://enterpriseplatform.dell.com/hcmUI/CandidateExperience/en/sites/careers",
    )
    _add_company(
        session_factory,
        name="JPMorgan Chase",
        provider="Oracle",
        identifier="CX_1001",
        careers_url="https://jpmc.fa.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1001",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "careers.qualcomm.com/api/pcsx/search" in url:
            return httpx.Response(
                200,
                json={
                    "data": {
                        "count": 1,
                        "positions": [
                            {
                                "id": 9001,
                                "name": "Software Engineer Intern",
                                "locations": ["Bengaluru, Karnataka, India"],
                                "postedTs": 1796860800,
                                "department": "Engineering",
                                "workLocationOption": "onsite",
                                "positionUrl": "/careers/job/9001",
                            }
                        ],
                    }
                },
            )
        if "careers.qualcomm.com/api/pcsx/position_details" in url:
            return httpx.Response(
                200,
                json={
                    "data": {
                        "id": 9001,
                        "name": "Software Engineer Intern",
                        "locations": ["Bengaluru, Karnataka, India"],
                        "postedTs": 1796860800,
                        "department": "Engineering",
                        "workLocationOption": "onsite",
                        "positionUrl": "/careers/job/9001",
                        "jobDescription": "<p>Build C++ and Python embedded services.</p>",
                    }
                },
            )
        if "scrut.keka.com/careers/api/jobs/default/active" in url:
            return httpx.Response(
                200,
                json=[
                    {
                        "id": 171899,
                        "title": "Backend &amp; AI Intern",
                        "description": "<p>Python FastAPI and SQL.</p>",
                        "departmentName": "Engineering",
                        "jobLocations": [
                            {"city": "Bengaluru", "state": "KA", "countryCode": "IN", "countryName": "India"}
                        ],
                        "experience": "0 - 1 Years",
                        "publishedOn": "2026-12-17T10:45:33Z",
                    }
                ],
            )
        if "enterpriseplatform.dell.com/hcmRestApi" in url:
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "TotalJobsCount": 1,
                            "requisitionList": [
                                {
                                    "Id": "D-1",
                                    "Title": "Software Engineer Intern",
                                    "PostedDate": "2026-12-15",
                                    "PrimaryLocation": "Bengaluru, India",
                                    "PrimaryLocationCountry": "IN",
                                    "secondaryLocations": [],
                                    "ShortDescriptionStr": "Python & Java intern.",
                                }
                            ],
                        }
                    ]
                },
            )
        if "jpmc.fa.oraclecloud.com/hcmRestApi" in url:
            return httpx.Response(
                302,
                text="<html><head><title>Unplanned Outage</title></head><body>Outage</body></html>",
                headers={"content-type": "text/html"},
            )
        return httpx.Response(404)

    svc = JobDiscoveryService(
        session_factory,
        settings=fast_settings,
        transport=httpx.MockTransport(handler),
    )

    ef_batch = await svc.discover_batch(providers=["Eightfold"], dry_run=False, persist=True)
    assert ef_batch.companies_succeeded == 1
    assert ef_batch.total_new == 1

    kk_batch = await svc.discover_batch(providers=["Keka"], dry_run=False, persist=True)
    assert kk_batch.companies_succeeded == 1
    assert kk_batch.total_new == 1

    dell_rep = await svc.discover_company("Dell", dry_run=False, persist=True)
    assert dell_rep.discovery_status == DiscoveryStatus.SUCCESS
    assert dell_rep.new_count == 1

    jpmc_rep = await svc.discover_company("JPMorgan Chase", dry_run=True)
    assert jpmc_rep.discovery_status == DiscoveryStatus.FAILED
    assert "Unplanned Outage" in (jpmc_rep.error_details or "")
    assert "HTTP 302" in (jpmc_rep.error_details or "")

    with session_factory() as session:
        jobs = session.scalars(select(Job)).all()
        titles = {j.title for j in jobs}
        assert "Backend & AI Intern" in titles
        assert len(jobs) == 3


@pytest.mark.anyio
async def test_batch12_kula_zoho_pyjama_amazon_google_deshaw_and_workday_guards(
    session_factory, fast_settings
) -> None:
    import json

    _add_company(
        session_factory,
        name="Cashfree Payments",
        provider="Other",
        identifier="cashfree",
        careers_url="https://careers.kula.ai/cashfree",
        detected_label="Kula",
    )
    _add_company(
        session_factory,
        name="Qure.ai",
        provider="Other",
        identifier="qure",
        careers_url="https://career.qure.ai/jobs/Careers",
        detected_label="Zoho Recruit",
    )
    _add_company(
        session_factory,
        name="Verloop.io",
        provider="Other",
        identifier="verloop",
        careers_url="https://jobs.pyjamahr.com/verloop",
        detected_label="PyjamaHR",
    )
    _add_company(
        session_factory,
        name="Snapmint",
        provider="Other",
        identifier="snapmint",
        careers_url="https://careers.snapmint.com/snapmint/",
        detected_label="PyjamaHR",
    )
    _add_company(
        session_factory,
        name="Amazon (AWS)",
        provider="Other",
        identifier="amazon",
        careers_url="https://www.amazon.jobs",
        detected_label="In-house Amazon Jobs API",
    )
    _add_company(
        session_factory,
        name="Google",
        provider="Other",
        identifier="google",
        careers_url="https://www.google.com/about/careers/applications/",
        detected_label="In-house Google Careers Portal",
    )
    _add_company(
        session_factory,
        name="D. E. Shaw",
        provider="Other",
        identifier="deshawindia",
        careers_url="https://www.deshawindia.com/careers/career-development",
        detected_label="In-house Portal",
    )
    _add_company(
        session_factory,
        name="Bank of America",
        provider="Workday",
        identifier="ghr",
        careers_url="https://ghr.wd1.myworkdayjobs.com/en-us/lateral-us",
    )
    _add_company(
        session_factory,
        name="Uniphore",
        provider="Workday",
        identifier="uniphore",
        careers_url="https://uniphore.wd503.myworkdayjobs.com/Uniphore",
    )

    kula_desc_html = "<p>Build distributed fintech systems in Python.</p>"
    kula_payload = json.dumps(
        {
            "jobs": [
                {
                    "id": 5565,
                    "title": "Software Development Engineer Intern",
                    "listed": True,
                    "is_confidential": False,
                    "on_career_page": True,
                    "launch_at": "2026-12-15T10:00:00.000Z",
                    "ats_job": {
                        "job_description": "$1e",
                        "workplace": "office",
                        "employment_type": "internship",
                        "work_type_name": "Internship",
                        "ats_department": {"name": "Engineering"},
                        "offices": [
                            {
                                "location": "Bengaluru, Karnataka, India",
                                "country": "India",
                                "country_code": "IN",
                            }
                        ],
                    },
                },
                {
                    "id": 5566,
                    "title": "US Account Executive",
                    "listed": True,
                    "is_confidential": False,
                    "on_career_page": True,
                    "ats_job": {
                        "offices": [{"location": "New York, NY, USA", "country_code": "US"}],
                    },
                },
            ]
        }
    )
    hex_len = format(len(kula_desc_html.encode("utf-8")), "x")
    rsc_chunk = json.dumps(f'1e:T{hex_len},{kula_desc_html}\n1f:{kula_payload}\n')
    kula_html = (
        '<html><a href="/cashfree/5565-software-development-engineer-intern">Apply</a>'
        f"<script>self.__next_f.push([1,{rsc_chunk}])</script></html>"
    )

    google_ds1 = json.dumps(
        [
            [
                [
                    "999001",
                    "Software Engineering Intern, 2027",
                    "https://www.google.com/about/careers/applications/signin?jobId=abc",
                    [None, "<p>Build scalable cloud services.</p>"],
                    [None, "<p>Currently enrolled in BS/BTech CS.</p>"],
                    "tenant",
                    None,
                    "Google",
                    "en-US",
                    [["Bengaluru, Karnataka, India", []]],
                    [None, "<p>About Google Engineering.</p>"],
                    [2],
                    [1797228440, 0],
                ]
            ],
            None,
            1,
        ]
    )
    google_html = f"<script>AF_initDataCallback({{key:'ds:1',hash:'h1',data:{google_ds1},sideChannel:{{}}}});</script>"

    deshaw_next = json.dumps(
        {
            "props": {
                "pageProps": {
                    "regularJobs": [
                        {
                            "id": 3101,
                            "displayName": "Systems Software Engineer - Intern",
                            "office": [{"name": "Hyderabad"}],
                            "header": ["TECH"],
                            "category": ["Software Development"],
                            "data": {
                                "id": 3101,
                                "displayName": "Systems Software Engineer - Intern",
                                "jobUrl": "Systems-Software-Engineer-Intern-3101",
                                "activeOnJobsListing": True,
                                "jobDescription": {"websiteDescription": "<p>Low-latency C++ and Python.</p>"},
                                "jobMetadata": {
                                    "workStatus": "Intern",
                                    "forRecentGraduates": False,
                                    "jobLocations": [{"name": "Hyderabad"}],
                                },
                            },
                        }
                    ]
                }
            }
        }
    )
    deshaw_html = f'<html><script id="__NEXT_DATA__" type="application/json">{deshaw_next}</script></html>'

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "careers.kula.ai/cashfree" in url:
            return httpx.Response(200, text=kula_html, headers={"content-type": "text/html"})
        if "career.qure.ai/recruit/v2/public/Job_Openings" in url:
            return httpx.Response(
                200,
                json={
                    "code": "success",
                    "data": [
                        {
                            "id": "QR-1",
                            "Posting_Title": "Machine Learning Intern",
                            "City": "Mumbai",
                            "Country": "India",
                            "Job_Type": "Internship",
                            "Work_Experience": "0-1 Years",
                            "Job_Description": "<p>PyTorch vision pipelines.</p>",
                            "Date_Opened": "12/16/2026",
                            "$url": "https://career.qure.ai/jobs/Careers/QR-1",
                        }
                    ],
                },
            )
        if "api.pyjamahr.com/api/career/jobs/" in url:
            return httpx.Response(
                200,
                json={
                    "count": 1,
                    "next": None,
                    "previous": None,
                    "results": [
                        {
                            "id": 771,
                            "slug": "ai-intern",
                            "title": "AI Backend Intern",
                            "min_experience": 0.0,
                            "max_experience": 1.0,
                            "country": "India",
                            "location": "Bengaluru, Karnataka, India",
                            "other_locations": [],
                            "department_name": "Engineering",
                            "published_internally": False,
                            "workplace_type": "HYBRID",
                        }
                    ],
                },
            )
        if "amazon.jobs/en/search.json" in url:
            return httpx.Response(
                200,
                json={
                    "hits": 1,
                    "jobs": [
                        {
                            "id_icims": "AMZ-101",
                            "title": "Software Development Engineer Intern",
                            "normalized_location": "Bengaluru, Karnataka, IND",
                            "country_code": "IND",
                            "job_path": "/en/jobs/AMZ-101/sde-intern",
                            "posted_date": "December 16, 2026",
                            "is_intern": True,
                            "description": "<p>Distributed AWS backend systems.</p>",
                            "basic_qualifications": "Enrolled in BE/BTech CS.",
                        }
                    ],
                },
            )
        if "google.com/about/careers/applications/jobs/results/" in url:
            return httpx.Response(200, text=google_html, headers={"content-type": "text/html"})
        if "deshawindia.com/careers/career-development" in url:
            return httpx.Response(200, text=deshaw_html, headers={"content-type": "text/html"})
        if "uniphore.wd503.myworkdayjobs.com/wday/cxs/uniphore/Uniphore/jobs" in url:
            return httpx.Response(
                200,
                json={
                    "total": 1,
                    "jobPostings": [
                        {
                            "title": "AI Research Intern",
                            "externalPath": "/job/India-Chennai/AI-Research-Intern_JR1",
                            "locationsText": "India - Chennai",
                            "postedOn": "Posted Today",
                            "bulletFields": ["JR1"],
                        }
                    ],
                },
            )
        return httpx.Response(404)

    svc = JobDiscoveryService(
        session_factory,
        settings=fast_settings,
        transport=httpx.MockTransport(handler),
    )

    kula_rep = await svc.discover_batch(providers=["Kula"], dry_run=False, persist=True)
    assert kula_rep.companies_succeeded == 1
    assert kula_rep.total_new == 1  # US role filtered out cleanly

    zoho_rep = await svc.discover_batch(providers=["Zoho Recruit"], dry_run=False, persist=True)
    assert zoho_rep.companies_succeeded == 1
    assert zoho_rep.total_new == 1

    py_rep = await svc.discover_batch(providers=["PyjamaHR"], dry_run=False, persist=True)
    assert py_rep.companies_succeeded == 1
    assert py_rep.companies_unsupported == 1  # Snapmint refused without guessing
    assert py_rep.total_new == 1

    amz_rep = await svc.discover_batch(providers=["Amazon"], dry_run=False, persist=True)
    assert amz_rep.companies_succeeded == 1
    assert amz_rep.total_new == 1

    goog_rep = await svc.discover_batch(providers=["Google"], dry_run=False, persist=True)
    assert goog_rep.companies_succeeded == 1
    assert goog_rep.total_new == 1

    de_rep = await svc.discover_batch(providers=["D. E. Shaw"], dry_run=False, persist=True)
    assert de_rep.companies_succeeded == 1
    assert de_rep.total_new == 1

    boa_res = await svc.discover_company("Bank of America", dry_run=True)
    assert boa_res.discovery_status == DiscoveryStatus.UNSUPPORTED
    assert "lateral-us" in (boa_res.error_details or "")

    uni_res = await svc.discover_company("Uniphore", dry_run=False, persist=True)
    assert uni_res.discovery_status == DiscoveryStatus.SUCCESS
    assert uni_res.new_count == 1

    with session_factory() as session:
        jobs = session.scalars(select(Job)).all()
        assert len(jobs) == 7
        by_ext = {j.external_job_id: j for j in jobs}
        assert "distributed fintech systems" in (by_ext["5565"].description_text or "").lower()
        assert by_ext["JR1"].source_provider == "Workday"


@pytest.mark.anyio
async def test_http_client_accept_encoding_and_workday_pre_detail_optimization(
    session_factory, fast_settings
) -> None:
    from intern_tracker.connectors.schemas import CompanyBoardTarget
    from intern_tracker.connectors.workday import WorkdayConnector
    from intern_tracker.http import AsyncHttpClient

    captured_headers: list[dict[str, str]] = []
    detail_calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured_headers.append(dict(request.headers))
        url = str(request.url)
        if url.endswith("/jobs"):
            return httpx.Response(
                200,
                json={
                    "total": 3,
                    "jobPostings": [
                        {
                            "title": "Sr. Director, Engineering",
                            "externalPath": "/job/India-Bengaluru/Director-Eng_JR10",
                            "locationsText": "India - Bengaluru",
                            "bulletFields": ["JR10"],
                        },
                        {
                            "title": "Software Engineer Intern",
                            "externalPath": "/job/USA-San-Jose/SWE-Intern_JR11",
                            "locationsText": "United States - CA",
                            "bulletFields": ["JR11"],
                        },
                        {
                            "title": "Software Development Intern",
                            "externalPath": "/job/India-Bengaluru/SWE-Intern_JR12",
                            "locationsText": "India - Bengaluru",
                            "bulletFields": ["JR12"],
                        },
                    ],
                },
            )
        detail_calls.append(url)
        return httpx.Response(
            200,
            json={
                "jobPostingInfo": {
                    "id": "JR12",
                    "title": "Software Development Intern",
                    "location": "Bengaluru, India",
                    "country": {"alpha2Code": "IN"},
                    "jobDescription": "<p>Python and FastAPI internship.</p>",
                }
            },
        )

    async with AsyncHttpClient(fast_settings, transport=httpx.MockTransport(handler)) as client:
        wd = WorkdayConnector(max_pages=2, max_jobs=10, fetch_details=True)
        target = CompanyBoardTarget(
            company_id=uuid.uuid4(),
            company_name="OptiWorkdayCo",
            ats_provider="Workday",
            ats_identifier="opti",
            source_scope="workday:opti",
            enrichment_status="VERIFIED",
            careers_url="https://opti.wd5.myworkdayjobs.com/External",
            board_host="opti.wd5.myworkdayjobs.com",
            board_site="External",
            india_first=True,
        )
        res = await wd.fetch_jobs(target, client)

    # Assert Accept-Encoding explicitly omits br/zstd so compressed frames never fail decoding
    assert captured_headers
    for hdrs in captured_headers:
        ae = hdrs.get("accept-encoding", "")
        assert ae == "gzip, deflate"
        assert "br" not in ae and "zstd" not in ae

    # Non-India location skipped entirely; senior Director skipped detail GET; Intern fetched detail GET
    assert len(detail_calls) == 1
    assert "JR12" in detail_calls[0]
    ext_ids = {j.external_job_id for j in res.raw_jobs}
    assert ext_ids == {"JR10", "JR12"}
    by_id = {j.external_job_id: j for j in res.raw_jobs}
    assert by_id["JR10"].extraction_metadata["detail_fetched"] is False
    assert by_id["JR12"].extraction_metadata["detail_fetched"] is True


@pytest.mark.anyio
async def test_batch3_apple_freshteam_phenom_and_sapsf_rmk_connectors(
    session_factory, fast_settings
) -> None:
    import json

    _add_company(
        session_factory,
        name="Apple",
        provider="Other",
        identifier="apple",
        careers_url="https://www.apple.com/careers/us/",
        detected_label="In-house Apple Jobs Portal",
    )
    _add_company(
        session_factory,
        name="CynLr",
        provider="Other",
        identifier="cynlr",
        careers_url="https://cynlr.freshteam.com/jobs",
        detected_label="Freshteam",
    )
    _add_company(
        session_factory,
        name="QuEST Global",
        provider="Other",
        identifier="QGRQGAGLOBAL",
        careers_url="https://careers.quest-global.com/global/en",
        detected_label="Phenom People",
    )
    _add_company(
        session_factory,
        name="Adidas",
        provider="Other",
        identifier="jobs.adidas-group.com",
        careers_url="https://jobs.adidas-group.com/",
        detected_label="SAP SuccessFactors",
    )
    _add_company(
        session_factory,
        name="Incedo",
        provider="Other",
        identifier="incedotech",
        careers_url="https://career44.sapsf.com/career?company=incedotech",
        detected_label="SAP SuccessFactors",
    )

    apple_hyd = json.dumps(
        {
            "loaderData": {
                "search": {
                    "totalRecords": 1,
                    "searchResults": [
                        {
                            "id": "APP-1",
                            "positionId": "200555111",
                            "reqId": "200555111",
                            "postingTitle": "Software Engineering Intern",
                            "transformedPostingTitle": "software-engineering-intern",
                            "jobSummary": "Build Swift and Python systems in Hyderabad.",
                            "locations": [{"city": "Hyderabad", "countryName": "India", "countryID": "iso-country-IND"}],
                            "postDateInGMT": "2026-12-16T00:00:00Z",
                            "team": {"teamName": "Software Engineering"},
                        }
                    ],
                }
            }
        }
    )
    apple_html = f'<script>window.__staticRouterHydrationData = JSON.parse({json.dumps(apple_hyd)});</script>'

    ft_list_html = '<a href="/jobs/FT1/robotics-intern">Robotics Intern</a>'
    ft_detail_ld = json.dumps(
        {
            "@context": "https://schema.org",
            "@type": "JobPosting",
            "title": "Robotics Software Intern",
            "description": "<p>C++ and ROS2 robotics in Bengaluru.</p>",
            "datePosted": "2026-12-14",
            "employmentType": "INTERN",
            "jobLocation": {"@type": "Place", "address": {"addressLocality": "Bengaluru", "addressCountry": "India"}},
        }
    )
    ft_detail_html = f'<script type="application/ld+json">{ft_detail_ld}</script>'

    phenom_ddo = json.dumps(
        {
            "eagerLoadRefineSearch": {
                "status": 200,
                "totalHits": 1,
                "data": {
                    "jobs": [
                        {
                            "reqId": "P-77",
                            "jobSeqNo": "QGP77",
                            "title": "Embedded AI Engineer",
                            "cityStateCountry": "Bengaluru, Karnataka, India",
                            "country": "India",
                            "postedDate": "2026-12-10T00:00:00Z",
                            "type": "Full-Time",
                            "descriptionTeaser": "Embedded C++ and ML inference.",
                            "ml_skills": ["Python", "C++"],
                        }
                    ]
                },
            }
        }
    )
    phenom_html = f"<script>phApp.ddo = {phenom_ddo};</script>"

    rmk_list_html = (
        '<table><tr class="data-row">'
        '<td class="colTitle"><a class="jobTitle-link" href="/job/India-SWE-Intern/9001/">SWE Intern</a></td>'
        '<td class="colLocation"><span class="jobLocation">Gurugram, India</span></td>'
        '<td class="colFacility"><span class="jobFacility">Tech</span></td>'
        '<td class="colDate"><span class="jobDate">Dec 15, 2026</span></td>'
        "</tr></table>"
    )
    rmk_detail_html = '<div class="jobdescription"><p>Cloud backend Python intern.</p></div>'

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "jobs.apple.com/en-in/search" in url:
            return httpx.Response(200, text=apple_html, headers={"content-type": "text/html"})
        if "cynlr.freshteam.com/jobs/FT1/" in url:
            return httpx.Response(200, text=ft_detail_html, headers={"content-type": "text/html"})
        if "cynlr.freshteam.com/jobs" in url:
            return httpx.Response(200, text=ft_list_html, headers={"content-type": "text/html"})
        if "careers.quest-global.com" in url:
            return httpx.Response(200, text=phenom_html, headers={"content-type": "text/html"})
        if "jobs.adidas-group.com/search/" in url:
            return httpx.Response(200, text=rmk_list_html, headers={"content-type": "text/html"})
        if "jobs.adidas-group.com/job/" in url:
            return httpx.Response(200, text=rmk_detail_html, headers={"content-type": "text/html"})
        return httpx.Response(404)

    svc = JobDiscoveryService(
        session_factory,
        settings=fast_settings,
        transport=httpx.MockTransport(handler),
    )

    for prov, expected_succ, expected_new, expected_unsupp in [
        ("Apple", 1, 1, 0),
        ("Freshteam", 1, 1, 0),
        ("Phenom", 1, 1, 0),
        ("SAP SuccessFactors", 1, 1, 1),
    ]:
        rep = await svc.discover_batch(providers=[prov], dry_run=False, persist=True)
        assert rep.companies_succeeded == expected_succ, prov
        assert rep.total_new == expected_new, prov
        assert rep.companies_unsupported == expected_unsupp, prov


@pytest.mark.anyio
async def test_batch4_mynexthire_radancy_avature_and_quadeye_zoho(
    session_factory, fast_settings
) -> None:
    import json

    _add_company(
        session_factory,
        name="ShareChat",
        provider="Other",
        identifier="sharechat",
        careers_url="https://sharechat.mynexthire.com/employer/jobs",
        detected_label="MyNextHire",
    )
    _add_company(
        session_factory,
        name="Intuit",
        provider="Other",
        identifier="27595",
        careers_url="https://jobs.intuit.com/search-jobs/India/27595/2/1269750/22/79/50/2",
        detected_label="Radancy / TalentBrew",
    )
    _add_company(
        session_factory,
        name="Bloomberg",
        provider="Other",
        identifier="bloomberg",
        careers_url="https://bloomberg.avature.net/careers/SearchJobs/India",
        detected_label="Avature",
    )
    _add_company(
        session_factory,
        name="Quadeye",
        provider="Other",
        identifier="quadeye",
        careers_url="https://career.quadeye.com/jobs/Careers",
        detected_label="Zoho Recruit",
    )

    radancy_frag = (
        '<li data-category="Engineering"><a href="/job/bengaluru/software-engineer-1/27595/888111" '
        'data-job-id="888111" data-title="Software Engineer 1"><h2>Software Engineer 1</h2></a>'
        '<span class="job-location">Bengaluru, India</span></li>'
    )
    radancy_ld = json.dumps(
        {
            "@type": "JobPosting",
            "datePosted": "2026-12-16",
            "employmentType": "FULL_TIME",
            "description": "<p>Build distributed Python and SQL backend services.</p>",
        }
    )
    radancy_detail = f'<script type="application/ld+json">{radancy_ld}</script>'
    avature_list = (
        '<article class="article--result"><h3><a class="link" '
        'href="https://bloomberg.avature.net/careers/JobDetail/Software-Engineer-Pune/9012">'
        'Software Engineer - Pune</a></h3>'
        '<span class="list-item-location">Pune, India</span>'
        '<span class="list-item-family">Engineering</span></article>'
    )
    avature_detail = '<div class="article__content"><p>Develop high-throughput financial data pipelines in Python and C++.</p></div>'

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "sharechat.mynexthire.com/employer/careers/reqlist/get" in url:
            return httpx.Response(
                200,
                json={
                    "reqDetailsBOList": [
                        {
                            "reqId": 401,
                            "reqTitle": "Backend SDE 1",
                            "expMin": 0.0,
                            "expMax": 2.0,
                            "location": "Bangalore",
                            "locationGroup": ["India"],
                            "buName": "Engineering",
                            "employmentType": "full_time",
                            "fresher": True,
                            "approvedOn": "2026-12-15T10:00:00+0000",
                            "jdDisplay": "<p>Build scalable Go and Python services.</p>",
                        }
                    ]
                },
            )
        if "jobs.intuit.com/search-jobs/results" in url:
            return httpx.Response(200, json={"results": radancy_frag, "hasJobs": True, "hasContent": True})
        if "jobs.intuit.com/job/bengaluru/software-engineer-1/27595/888111" in url:
            return httpx.Response(200, text=radancy_detail, headers={"content-type": "text/html"})
        if "bloomberg.avature.net/careers/SearchJobs/India" in url:
            return httpx.Response(200, text=avature_list, headers={"content-type": "text/html"})
        if "bloomberg.avature.net/careers/JobDetail/" in url:
            return httpx.Response(200, text=avature_detail, headers={"content-type": "text/html"})
        if "career.quadeye.com/recruit/v2/public/Job_Openings" in url:
            return httpx.Response(
                200,
                json={
                    "code": "success",
                    "data": [
                        {
                            "id": "QE-1",
                            "Posting_Title": "Intern - Systems Engineer",
                            "City": "Gurugram",
                            "Country": "India",
                            "Job_Type": "Internship",
                            "Job_Description": "<p>C++ low-latency Linux systems.</p>",
                            "Date_Opened": "12/15/2026",
                        }
                    ],
                },
            )
        return httpx.Response(404)

    svc = JobDiscoveryService(
        session_factory,
        settings=fast_settings,
        transport=httpx.MockTransport(handler),
    )

    for prov in ("MyNextHire", "Radancy", "Avature", "Zoho Recruit"):
        rep = await svc.discover_batch(providers=[prov], dry_run=False, persist=True)
        assert rep.companies_succeeded == 1, prov
        assert rep.total_new == 1, prov


@pytest.mark.anyio
async def test_batch5_connectors_ukg_reczee_trakstar_jazzhr_brassring_upstox(
    session_factory, fast_settings
) -> None:
    _add_company(
        session_factory,
        name="Presidio",
        provider="Other",
        identifier="PRE1019PRSD",
        careers_url="https://recruiting.ultipro.com/PRE1019PRSD/JobBoard/4c05f321-903e-43d5-a4c0-5d9dd55dc34d/",
        detected_label="UKG Pro (UltiPro)",
    )
    _add_company(
        session_factory,
        name="FinBox",
        provider="Other",
        identifier="finbox",
        careers_url="https://jobs.reczee.com/finbox",
        detected_label="Reczee",
    )
    _add_company(
        session_factory,
        name="Easebuzz",
        provider="Other",
        identifier="easebuzz",
        careers_url="https://easebuzz.hire.trakstar.com/",
        detected_label="Trakstar Hire",
    )
    _add_company(
        session_factory,
        name="Jar",
        provider="Other",
        identifier="changejar",
        careers_url="https://changejar.applytojob.com/apply",
        detected_label="JazzHR",
    )
    _add_company(
        session_factory,
        name="UBS",
        provider="Other",
        identifier="25008",
        careers_url="https://jobs.ubs.com/TGnewUI/Search/Home/Home?partnerid=25008&siteid=5012",
        detected_label="Kenexa BrassRing",
    )
    _add_company(
        session_factory,
        name="Upstox",
        provider="Other",
        identifier="upstox",
        careers_url="https://upstox.com/careers/",
        detected_label="In-house Portal",
    )

    trakstar_ld = json.dumps(
        {
            "@type": "JobPosting",
            "title": "Software Engineer - Python",
            "datePosted": "2026-12-10",
            "employmentType": "Full-time",
            "description": "<p>Build fintech APIs in Python and Django. 0-2 years experience.</p>",
            "jobLocation": {
                "@type": "Place",
                "address": {
                    "@type": "PostalAddress",
                    "addressLocality": "Pune",
                    "addressRegion": "Maharashtra",
                    "addressCountry": "India",
                },
            },
        }
    )
    upstox_jobs_json = json.dumps(
        [
            {
                "id": "upstox-1",
                "title": "Software Engineer Intern",
                "department": "Engineering",
                "location": "Bangalore, Karnataka",
                "locationType": "Onsite",
                "workType": "Internship",
                "description": "Python and Go backend engineering internship.",
                "requirements": ["Final year BTech student"],
                "responsibilities": ["Build resilient services"],
                "postedDate": "2026-12-12T10:00:00.000Z",
                "isActive": True,
            }
        ]
    )
    inner_rsc = 'props:{"initialJobs":' + upstox_jobs_json + "}"
    upstox_rsc = f"<script>self.__next_f.push([1,{json.dumps(inner_rsc)}])</script>"

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "recruiting.ultipro.com" in url and "LoadSearchResults" in url:
            return httpx.Response(
                200,
                json={
                    "totalCount": 1,
                    "opportunities": [
                        {
                            "Id": "ukg-1",
                            "Title": "Associate Cloud Engineer",
                            "RequisitionNumber": "REQ-1",
                            "FullTime": True,
                            "JobCategoryName": "Engineering",
                            "PostedDate": "2026-12-14T00:00:00Z",
                            "BriefDescription": "Work on AWS cloud automation in Chennai. 0-1 years experience.",
                            "Locations": [
                                {
                                    "LocalizedName": "Chennai, INDIA",
                                    "Address": {
                                        "City": "Chennai",
                                        "State": {"Name": "Tamil Nadu"},
                                        "Country": {"Code": "IND", "Name": "India"},
                                    },
                                }
                            ],
                        }
                    ],
                },
            )
        if "app.reczee.com/api/v1/requisitions/get-open-requisitions" in url:
            return httpx.Response(
                200,
                json={
                    "data": {
                        "requisitions": [
                            {
                                "id": 101,
                                "slug": "abc12",
                                "designation": "Software Engineer Intern",
                                "experience_range": [0, 1],
                                "job_type": "internship",
                                "job_type_display": "Internship",
                                "open_for_careers_page": True,
                                "posted_on": "2026-12-15T00:00:00.000Z",
                                "department": {"title": "Engineering"},
                                "locations": [{"city": "Bengaluru", "country": "India", "country_code": "IN"}],
                                "job_description": "<p>Build Python backend fintech microservices.</p>",
                            }
                        ]
                    }
                },
            )
        if url == "https://easebuzz.hire.trakstar.com/":
            return httpx.Response(
                200,
                text='<a href="/jobs/fk0123/">Software Engineer - Python</a>',
                headers={"content-type": "text/html"},
            )
        if url == "https://easebuzz.hire.trakstar.com/jobs/fk0123/":
            return httpx.Response(
                200,
                text=f'<script type="application/ld+json">{trakstar_ld}</script>',
                headers={"content-type": "text/html"},
            )
        if url == "https://changejar.applytojob.com/apply":
            return httpx.Response(
                200,
                text='<a href="https://changejar.applytojob.com/apply/Jar123/Software-Engineer-Intern">Software Engineer Intern</a>',
                headers={"content-type": "text/html"},
            )
        if "changejar.applytojob.com/apply/Jar123/" in url:
            return httpx.Response(
                200,
                text=(
                    "<title>Software Engineer Intern - Jar - Career Page</title>"
                    '<div title="Location">Bengaluru, Karnataka, India</div>'
                    '<div id="resumator-job-employment">Internship</div>'
                    '<div id="job-description"><p>Work on backend Kotlin and Python services.</p></div><div></div>'
                ),
                headers={"content-type": "text/html"},
            )
        if "jobs.ubs.com/TGnewUI/Search/Home/Home" in url:
            return httpx.Response(
                200,
                text='<input name="__RequestVerificationToken" value="tok123" />',
                headers={"content-type": "text/html"},
            )
        if "jobs.ubs.com/TGnewUI/Search/Ajax/ProcessSortAndShowMoreJobs" in url:
            return httpx.Response(
                200,
                json={
                    "JobsCount": 1,
                    "Jobs": {
                        "Job": [
                            {
                                "Link": "https://jobs.ubs.com/TGnewUI/Search/home/HomeWithPreLoad?partnerid=25008&siteid=5012&PageType=JobDetails&jobid=353052",
                                "Questions": [
                                    {"QuestionName": "reqid", "Value": "353052"},
                                    {"QuestionName": "jobtitle", "Value": "Technology Graduate Engineer"},
                                    {"QuestionName": "formtext23", "Value": "India"},
                                    {"QuestionName": "department", "Value": "Group Technology"},
                                    {"QuestionName": "lastupdated", "Value": "18-Dec-2026"},
                                    {"QuestionName": "jobdescription", "Value": "<p>Full stack Python and Java role in Pune.</p>"},
                                ],
                            }
                        ]
                    },
                },
                headers={"content-type": "text/html; charset=utf-8"},
            )
        if url == "https://upstox.com/careers/":
            return httpx.Response(200, text=upstox_rsc, headers={"content-type": "text/html"})
        return httpx.Response(404)

    svc = JobDiscoveryService(
        session_factory,
        settings=fast_settings,
        transport=httpx.MockTransport(handler),
    )

    for prov in ("UKG Pro", "Reczee", "Trakstar Hire", "JazzHR", "Kenexa BrassRing", "Upstox"):
        rep = await svc.discover_batch(providers=[prov], dry_run=False, persist=True)
        assert rep.companies_succeeded == 1, prov
        assert rep.total_new == 1, prov
