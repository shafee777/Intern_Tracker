"""Regression tests for coverage recovery, description backfill, config sync, and matching noise."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from uuid import uuid4

import httpx
import pytest

from intern_tracker.config.automation import load_automation_config
from intern_tracker.config.candidate_profile import get_candidate_profile
from intern_tracker.config.settings import Settings
from intern_tracker.connectors.kula import KulaConnector
from intern_tracker.connectors.oracle_cloud import OracleCloudConnector
from intern_tracker.connectors.phenom import PhenomConnector
from intern_tracker.connectors.registry import ConnectorRegistry
from intern_tracker.connectors.schemas import CompanyBoardTarget, DiscoveryStatus
from intern_tracker.connectors.workday import WorkdayConnector
from intern_tracker.db.models import Company, CompanyEnrichment, EnrichmentFieldEvidence, Job
from intern_tracker.http import AsyncHttpClient
from intern_tracker.matching.matcher import match_job
from intern_tracker.matching.schemas import MatchBucket


def _fast_settings() -> Settings:
    return Settings(
        database_url="sqlite:///:memory:",
        http_timeout_seconds=10.0,
        http_max_retries=0,
        http_backoff_base_seconds=0.01,
        http_backoff_max_seconds=0.01,
        per_domain_concurrency=4,
        per_domain_min_delay_seconds=0.0,
        global_concurrency=8,
        user_agent="InternTrackerTest/1.0",
        enable_browser_fallback=False,
        browser_timeout_ms=5000,
        log_level="WARNING",
    )


def _make_job(title: str, *, emp_type: str = "INTERNSHIP", exp: str = "INTERNSHIP", desc: str = "") -> Job:
    now = datetime.now(timezone.utc)
    return Job(
        id=f"job-{abs(hash(title))}",
        company_id="co-1",
        source_provider="Test",
        connector_name="test",
        source_board_identifier="test",
        source_scope="test:1",
        title=title,
        original_job_title=title,
        description_text=desc or f"{title} role in Bengaluru, India.",
        canonical_role="Unclassified",
        role_family="Other Technical Roles",
        employment_type=emp_type,
        experience_level=exp,
        location="Bengaluru, Karnataka, India",
        normalized_location="Bengaluru, Karnataka, India",
        country="India",
        workplace_type="ONSITE",
        remote_eligibility="UNKNOWN",
        job_url="https://example.com/job/1",
        canonical_url="https://example.com/job/1",
        source_url="https://example.com/careers",
        posted_at=now,
        published_at=now,
        first_seen_at=now,
        last_seen_at=now,
        last_checked_at=now,
        lifecycle_state="OPEN",
        status="OPEN",
        is_active=True,
        deduplication_key=f"dk-{abs(hash(title))}",
    )


def test_automation_config_includes_wave1_providers() -> None:
    cfg = load_automation_config()
    for provider in ("Goldman Sachs", "Atlassian", "JSON-LD"):
        assert provider in cfg.providers, f"Missing provider policy for {provider}"
        assert cfg.providers[provider].enabled is True
    assert cfg.lifecycle.dry_run is True
    assert cfg.lifecycle.allow_auto_closure is False


def test_registry_resolves_virtusa_phenom_and_panw_searchtype_1() -> None:
    reg = ConnectorRegistry()

    virtusa_id = uuid4()
    virtusa = Company(
        company_id=virtusa_id,
        company_name="Virtusa",
        ats_provider="Other",
        ats_identifier="virtusa",
        careers_url="https://www.virtusa.com/careers",
    )
    virtusa.evidences = [
        EnrichmentFieldEvidence(
            company_id=virtusa_id,
            field_name="ats_provider",
            observed_value='{"ats_provider": "Other", "ats_label": "Phenom"}',
            source_url="https://www.virtusa.com/careers/job-search/global/en",
        )
    ]
    virtusa_enr = CompanyEnrichment(
        company_id=virtusa_id,
        enrichment_status="VERIFIED",
        discovered_careers_url="https://www.virtusa.com/careers",
        detected_ats_label="Phenom",
    )
    target, connector, err = reg.resolve_company_target(virtusa, virtusa_enr)
    assert err is None
    assert connector is not None
    assert target.ats_provider == "Phenom"
    assert target.board_host == "www.virtusa.com"
    assert target.board_site == "/careers/job-search/global/en"

    panw_id = uuid4()
    panw = Company(
        company_id=panw_id,
        company_name="Palo Alto Networks",
        ats_provider="Other",
        ats_identifier="paloaltonetworks",
        careers_url="https://jobs.paloaltonetworks.com/en/search-jobs",
    )
    panw_enr = CompanyEnrichment(
        company_id=panw_id,
        enrichment_status="VERIFIED",
        discovered_careers_url="https://jobs.paloaltonetworks.com/en/search-jobs",
        detected_ats_label="Radancy / TalentBrew",
    )
    ptarget, pconn, perr = reg.resolve_company_target(panw, panw_enr)
    assert perr is None
    assert pconn is not None
    assert ptarget.board_site == "/en/search-jobs|1|Section 29 - Search Results"


@pytest.mark.anyio
async def test_oracle_merges_keyword_and_location_india_passes() -> None:
    target = CompanyBoardTarget(
        company_id=uuid4(),
        company_name="DTCC",
        ats_provider="Oracle",
        ats_identifier="CX_1",
        source_scope="oracle:CX_1",
        enrichment_status="VERIFIED",
        board_host="ebxr.fa.us2.oraclecloud.com",
        board_site="CX_1",
        india_first=True,
    )

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "keyword=India" in url:
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "TotalJobsCount": 1,
                            "requisitionList": [
                                {
                                    "Id": "1001",
                                    "Title": "Software Engineer I",
                                    "PrimaryLocation": "Hyderabad, India",
                                    "PrimaryLocationCountry": "IN",
                                }
                            ],
                        }
                    ]
                },
            )
        if "location=India" in url:
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "TotalJobsCount": 2,
                            "requisitionList": [
                                {
                                    "Id": "1001",
                                    "Title": "Software Engineer I",
                                    "PrimaryLocation": "Hyderabad, India",
                                    "PrimaryLocationCountry": "IN",
                                },
                                {
                                    "Id": "1002",
                                    "Title": "Data Engineer Intern",
                                    "PrimaryLocation": "Chennai, Tamil Nadu, India",
                                    "PrimaryLocationCountry": "IN",
                                },
                            ],
                        }
                    ]
                },
            )
        return httpx.Response(404)

    async with AsyncHttpClient(settings=_fast_settings(), transport=httpx.MockTransport(handler)) as client:
        res = await OracleCloudConnector().fetch_jobs(target, client)

    assert res.discovery_status == DiscoveryStatus.SUCCESS
    assert sorted(j.external_job_id for j in res.raw_jobs) == ["1001", "1002"]


@pytest.mark.anyio
async def test_kula_backfills_description_from_jsonld_detail_page() -> None:
    target = CompanyBoardTarget(
        company_id=uuid4(),
        company_name="Neysa",
        ats_provider="Kula",
        ats_identifier="neysa",
        source_scope="kula:neysa",
        enrichment_status="VERIFIED",
        board_host="careers.kula.ai",
        board_site="neysa",
        india_first=True,
    )
    jobs_payload = {
        "jobs": [
            {
                "id": 51661,
                "title": "Software Engineer Intern",
                "listed": True,
                "on_career_page": True,
                "is_confidential": False,
                "ats_job": {
                    "job_description": "$missing_ref",
                    "offices": [{"location": "Mumbai, India", "country_code": "IN"}],
                },
            }
        ]
    }
    rsc_str = json.dumps(json.dumps(jobs_payload))
    list_html = (
        f'<a href="/neysa/51661-software-engineer-intern">SE Intern</a>'
        f"<script>self.__next_f.push([1,{rsc_str}])</script>"
    )
    detail_ld = json.dumps(
        {
            "@context": "https://schema.org/",
            "@type": "JobPosting",
            "title": "Software Engineer Intern",
            "description": "<p>Build distributed Python and Kubernetes services in Mumbai.</p>",
        }
    )
    detail_html = f'<script type="application/ld+json">{detail_ld}</script>'

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == "https://careers.kula.ai/neysa":
            return httpx.Response(200, text=list_html, headers={"content-type": "text/html"})
        if str(request.url) == "https://careers.kula.ai/neysa/51661-software-engineer-intern":
            return httpx.Response(200, text=detail_html, headers={"content-type": "text/html"})
        return httpx.Response(404)

    async with AsyncHttpClient(settings=_fast_settings(), transport=httpx.MockTransport(handler)) as client:
        res = await KulaConnector().fetch_jobs(target, client)

    assert res.discovery_status == DiscoveryStatus.SUCCESS
    assert len(res.raw_jobs) == 1
    assert "distributed Python and Kubernetes" in (res.raw_jobs[0].original_description or "")
    assert res.raw_jobs[0].extraction_metadata.get("description_source") == "jsonld_detail"


@pytest.mark.parametrize(
    "title,emp_type,exp",
    [
        ("CA Intern", "INTERNSHIP", "INTERNSHIP"),
        ("Young Apprentice - Legal", "APPRENTICESHIP", "ENTRY_LEVEL"),
        ("Citi India Apprenticeship Program - Investment Banking", "APPRENTICESHIP", "ENTRY_LEVEL"),
        ("Creative Scriptwriter Intern", "INTERNSHIP", "INTERNSHIP"),
        ("Growth Intern", "INTERNSHIP", "INTERNSHIP"),
        ("Finance Analyst, Processor", "FULL_TIME", "FRESHER"),
        ("Intern - Product Marketing (Checkout) - 6 months Internship", "INTERNSHIP", "INTERNSHIP"),
        ("Asset & Wealth Management - Ayco WSS - Analyst : CA Fresher - Bengaluru", "FULL_TIME", "FRESHER"),
        ("Human Capital Management - Analyst - HRIS - Bengaluru", "FULL_TIME", "FRESHER"),
        ("Wealth Management-Bengaluru-Chat Process -Digital Operations - Specialist", "FULL_TIME", "FRESHER"),
        ("Case Mgr, MLOA [S], Disability and Leave Services", "FULL_TIME", "FRESHER"),
        ("Investigation Specialist - EN (KYC)", "FULL_TIME", "FRESHER"),
        ("Seller Success Associate, SmartHub", "FULL_TIME", "FRESHER"),
        ("SPS Associate, SPS", "FULL_TIME", "FRESHER"),
        ("Reference Data Services Representative", "FULL_TIME", "FRESHER"),
    ],
)
def test_matcher_excludes_digest_non_tech_noise(title: str, emp_type: str, exp: str) -> None:
    job = _make_job(title, emp_type=emp_type, exp=exp)
    res = match_job(job, "TestCo", get_candidate_profile(), include_unknown_exp=False)
    assert res.bucket == MatchBucket.EXCLUDED, f"Expected EXCLUDED for '{title}', got {res.bucket}"


@pytest.mark.parametrize(
    "title",
    [
        "Software Engineer - Investment Banking",
        "Data Engineer, Wealth Management",
        "Machine Learning Engineer, Fraud (Crypto & Debit Card)",
        "SDE I Intern, Amazon University Talent Acquisition",
    ],
)
def test_matcher_preserves_protected_tech_roles_with_domain_terms(title: str) -> None:
    job = _make_job(title, emp_type="INTERNSHIP", exp="INTERNSHIP")
    res = match_job(job, "TestCo", get_candidate_profile(), include_unknown_exp=False)
    assert res.bucket != MatchBucket.EXCLUDED, f"Unexpectedly excluded protected tech role '{title}'"


@pytest.mark.anyio
async def test_phenom_widgets_uses_custom_base_path_for_virtusa() -> None:
    target = CompanyBoardTarget(
        company_id=uuid4(),
        company_name="Virtusa",
        ats_provider="Phenom",
        ats_identifier="virtusa",
        source_scope="phenom:virtusa",
        enrichment_status="VERIFIED",
        board_host="www.virtusa.com",
        board_site="/careers/job-search/global/en",
        india_first=True,
    )
    called_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        called_urls.append(url)
        if request.method == "GET":
            ddo = json.dumps({"eagerLoadRefineSearch": {"totalHits": 2216, "data": {"jobs": []}}})
            return httpx.Response(200, text=f"<script>phApp.ddo = {ddo};</script>", headers={"content-type": "text/html"})
        if url == "https://www.virtusa.com/careers/job-search/widgets":
            return httpx.Response(
                200,
                json={
                    "refineSearch": {
                        "totalHits": 1,
                        "data": {
                            "jobs": [
                                {
                                    "reqId": "V-1",
                                    "jobSeqNo": "VIR1",
                                    "title": "Software Engineer",
                                    "country": "India",
                                    "cityStateCountry": "Bengaluru, Karnataka, India",
                                }
                            ]
                        },
                    }
                },
            )
        return httpx.Response(404)

    async with AsyncHttpClient(settings=_fast_settings(), transport=httpx.MockTransport(handler)) as client:
        res = await PhenomConnector(max_pages=2, max_jobs=50).fetch_jobs(target, client)

    assert res.discovery_status == DiscoveryStatus.SUCCESS
    assert len(res.raw_jobs) == 1
    assert "https://www.virtusa.com/careers/job-search/widgets" in called_urls


@pytest.mark.anyio
async def test_workday_sitemap_filters_india_and_parses_jsonld() -> None:
    target = CompanyBoardTarget(
        company_id=uuid4(),
        company_name="Postman",
        ats_provider="Workday",
        ats_identifier="postman",
        source_scope="workday:postman",
        enrichment_status="VERIFIED",
        board_host="postman.wd108.myworkdayjobs.com",
        board_site="careers",
        india_first=True,
    )
    sitemap_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        "<urlset>"
        "<url><loc>https://postman.wd108.myworkdayjobs.com/careers/job/NYC-NY-US/AI-Engineer_JR1</loc></url>"
        "<url><loc>https://postman.wd108.myworkdayjobs.com/careers/job/Bangalore-India/SDE-Intern_JR2</loc></url>"
        "</urlset>"
    )
    job_ld = json.dumps(
        {
            "@type": "JobPosting",
            "title": "Software Engineer Intern",
            "description": "<p>Build API platform tooling in Python and Go.</p>",
            "datePosted": "2026-12-18",
            "employmentType": "INTERN",
            "jobLocation": {
                "@type": "Place",
                "address": {"addressLocality": "Bengaluru", "addressCountry": "India"},
            },
        }
    )
    detail_calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/siteMap.xml"):
            return httpx.Response(200, text=sitemap_xml, headers={"content-type": "application/xml"})
        detail_calls.append(url)
        return httpx.Response(
            200,
            text=f'<script type="application/ld+json">{job_ld}</script>',
            headers={"content-type": "text/html"},
        )

    async with AsyncHttpClient(settings=_fast_settings(), transport=httpx.MockTransport(handler)) as client:
        res = await WorkdayConnector(use_sitemap=True, fetch_details=True).fetch_jobs(target, client)

    assert res.discovery_status == DiscoveryStatus.SUCCESS
    assert len(res.raw_jobs) == 1
    assert res.raw_jobs[0].external_job_id == "JR2"
    assert res.raw_jobs[0].original_title == "Software Engineer Intern"
    assert "Python and Go" in (res.raw_jobs[0].original_description or "")
    assert detail_calls == ["https://postman.wd108.myworkdayjobs.com/careers/job/Bangalore-India/SDE-Intern_JR2"]


@pytest.mark.anyio
async def test_workday_incremental_stops_when_page_all_known() -> None:
    target = CompanyBoardTarget(
        company_id=uuid4(),
        company_name="Postman",
        ats_provider="Workday",
        ats_identifier="postman",
        source_scope="workday:postman",
        enrichment_status="VERIFIED",
        board_host="postman.wd108.myworkdayjobs.com",
        board_site="careers",
        india_first=False,
    )
    offsets_requested: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        offsets_requested.append(body["offset"])
        return httpx.Response(
            200,
            json={
                "total": 100,
                "jobPostings": [
                    {
                        "title": "Software Engineer",
                        "externalPath": "/job/Bangalore-India/SE_JR10",
                        "locationsText": "Bangalore, India",
                    }
                ],
            },
        )

    async with AsyncHttpClient(settings=_fast_settings(), transport=httpx.MockTransport(handler)) as client:
        res = await WorkdayConnector(
            incremental=True,
            fetch_details=False,
            known_paths={"/job/Bangalore-India/SE_JR10"},
            page_size=20,
            max_pages=5,
        ).fetch_jobs(target, client)

    assert offsets_requested == [0]
    assert any("Incremental Workday sync stopped early" in w for w in res.warnings)
