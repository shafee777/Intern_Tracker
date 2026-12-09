"""Regression tests for Phase 2.1 enrichment quality audit fixes."""

from __future__ import annotations

import uuid

import httpx
import pytest
from sqlalchemy import func, select

from intern_tracker.db import (
    Company,
    CompanyEnrichment,
    EnrichmentAuditLog,
    EnrichmentFieldEvidence,
)
from intern_tracker.http import AsyncHttpClient
from intern_tracker.services import CompanyEnrichmentService
from intern_tracker.services.ats_detection import ATSDetectionService
from intern_tracker.services.careers_discovery import CareersDiscoveryService
from intern_tracker.services.company_research import CompanyResearchService
from intern_tracker.services.contact_discovery import ContactDiscoveryService
from intern_tracker.services.seed_loader import load_companies_from_json


@pytest.mark.anyio
async def test_case_study_page_rejected_in_favor_of_real_careers_page(fast_settings) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == "https://www.appsmith.com":
            return httpx.Response(
                200,
                text=(
                    '<html><body>'
                    '<a href="/case-studies/heyjobs">HeyJobs builds recruiting app with 400 employees</a>'
                    '<a href="/careers">Careers</a>'
                    '</body></html>'
                ),
            )
        if url == "https://www.appsmith.com/case-studies/heyjobs":
            return httpx.Response(
                200,
                text="<html><title>HeyJobs Case Study</title><body>400 employees at HeyJobs</body></html>",
            )
        if url == "https://www.appsmith.com/careers":
            return httpx.Response(
                200,
                text=(
                    "<html><title>Appsmith Careers</title>"
                    "<body><h1>Careers at Appsmith</h1><div id='open-roles'>No open roles currently.</div></body></html>"
                ),
            )
        return httpx.Response(404)

    async with AsyncHttpClient(settings=fast_settings, transport=httpx.MockTransport(handler)) as http:
        res = await CareersDiscoveryService(http, settings=fast_settings).discover(
            "Appsmith", "https://www.appsmith.com"
        )
        assert res.verified is True
        assert res.careers_url == "https://www.appsmith.com/careers"

        ats = await ATSDetectionService(http).detect(res.careers_url, res.html_content)
        assert ats.ats_provider == "Unknown"
        assert ats.ats_identifier is None
        assert ats.job_source_type == "Unknown"


@pytest.mark.anyio
async def test_generic_company_page_without_recruitment_evidence_rejected(fast_settings) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == "https://generic.io":
            return httpx.Response(200, text='<html><a href="/careers">Careers</a></html>')
        if url == "https://generic.io/careers":
            # HTTP 200 on own domain, but generic marketing copy with no job/recruitment evidence
            return httpx.Response(
                200,
                text="<html><title>About GenericCo</title><body>We build enterprise widgets for everyone.</body></html>",
            )
        return httpx.Response(404)

    async with AsyncHttpClient(settings=fast_settings, transport=httpx.MockTransport(handler)) as http:
        res = await CareersDiscoveryService(http, settings=fast_settings).discover(
            "GenericCo", "https://generic.io"
        )
        assert res.verified is False
        assert res.careers_url is None
        assert res.needs_manual_review is True


@pytest.mark.anyio
async def test_official_external_ats_links_polymer_icims_and_oracle(fast_settings) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == "https://atomicwork.com/company/careers":
            return httpx.Response(
                200,
                text=(
                    '<html><title>Atomicwork Careers</title><body>'
                    '<a href="https://atomicwork.com/careers/krikcyeifwby">Apply Now</a>'
                    '</body></html>'
                ),
            )
        if url == "https://atomicwork.com/careers/krikcyeifwby":
            return httpx.Response(
                200,
                text='<html><body><a href="https://jobs.polymer.co/atomicwork/41821">Apply now</a></body></html>',
            )
        if url == "https://atlassian.com/company/careers":
            return httpx.Response(
                200,
                text='<html><a href="https://atlassian.com/company/careers/all-jobs">Browse Jobs</a></html>',
            )
        if url == "https://atlassian.com/company/careers/all-jobs":
            return httpx.Response(
                200,
                text=(
                    '<html><script>{"url":"https://careers-americas.icims.com/jobs/1"},'
                    '{"url":"https://careers-apac-atlassian.icims.com/jobs/2"}</script></html>'
                ),
            )
        if url == "https://amex.com/en-us/careers/":
            return httpx.Response(
                200,
                text='<html><a href="https://careers.amex.com/en/sites/CX_1/jobs">Jobs</a></html>',
            )
        if url == "https://careers.amex.com/en/sites/CX_1/jobs":
            return httpx.Response(
                200,
                text='<html><script src="https://egug.fa.us2.oraclecloud.com/hcmUI/CandidateExperience"></script></html>',
            )
        return httpx.Response(404)

    async with AsyncHttpClient(settings=fast_settings, transport=httpx.MockTransport(handler)) as http:
        ats_svc = ATSDetectionService(http)

        poly = await ats_svc.detect(
            "https://atomicwork.com/company/careers",
            handler(httpx.Request("GET", "https://atomicwork.com/company/careers")).text,
        )
        assert poly.ats_provider == "Other"
        assert poly.ats_label == "Polymer"
        assert poly.ats_identifier == "atomicwork"

        icims = await ats_svc.detect(
            "https://atlassian.com/company/careers",
            handler(httpx.Request("GET", "https://atlassian.com/company/careers")).text,
        )
        assert icims.ats_provider == "iCIMS"
        assert icims.ats_identifier == "careers-apac-atlassian"

        oracle = await ats_svc.detect(
            "https://amex.com/en-us/careers/",
            handler(httpx.Request("GET", "https://amex.com/en-us/careers/")).text,
        )
        assert oracle.ats_provider == "Oracle"
        assert oracle.ats_label == "Oracle Recruiting"
        assert oracle.ats_identifier == "CX_1"


@pytest.mark.anyio
async def test_india_vs_global_careers_internship_verification(fast_settings) -> None:
    def handler_us_only(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404)

    us_careers_html = (
        "<html><body><h1>US Careers</h1>"
        "<p>Our US Summer Internship Program hires in New York and Phoenix. "
        "We also have offices in Bengaluru for senior engineers.</p></body></html>"
    )
    from intern_tracker.schemas.enrichment import ATSDetectionResult, CareersDiscoveryResult

    async with AsyncHttpClient(settings=fast_settings, transport=httpx.MockTransport(handler_us_only)) as http:
        res_us = await CompanyResearchService(http).enrich(
            "https://globalco.com",
            CareersDiscoveryResult(
                careers_url="https://globalco.com/en-us/careers/",
                verified=True,
                belongs_to_company=True,
                html_content=us_careers_html,
            ),
            ATSDetectionResult(),
        )
        assert res_us.internship_eligible == "Unknown"

    def handler_india_student(request: httpx.Request) -> httpx.Response:
        if str(request.url) == "https://globalco.com/en-us/careers/student-programs.html":
            return httpx.Response(
                200,
                text=(
                    "<html><body><h2>India</h2>"
                    "<p>Undergraduate Internship Program: 3-month internship in Gurgaon, Bangalore, Chennai.</p>"
                    "</body></html>"
                ),
            )
        return httpx.Response(404)

    careers_with_student_link = (
        '<html><body><a href="/en-us/careers/student-programs.html">Students</a></body></html>'
    )
    async with AsyncHttpClient(
        settings=fast_settings, transport=httpx.MockTransport(handler_india_student)
    ) as http:
        res_india = await CompanyResearchService(http).enrich(
            "https://globalco.com",
            CareersDiscoveryResult(
                careers_url="https://globalco.com/en-us/careers/",
                verified=True,
                belongs_to_company=True,
                html_content=careers_with_student_link,
            ),
            ATSDetectionResult(),
        )
        assert res_india.internship_eligible == "Yes"
        assert any(
            ev.field_name == "internship_eligible" and "2027 graduation year not stated" in (ev.notes or "")
            for ev in res_india.evidence
        )


@pytest.mark.anyio
async def test_custom_careers_platform_never_fabricates_identifier_and_graphql_not_false_positive(
    fast_settings,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404)

    # Page mentions /graphql in an unrelated footer script, and has custom HTML job cards
    html = (
        '<html><script>const analytics="/graphql";</script><body>'
        '<a href="/careers/backend-eng-01">Backend Engineer</a><a href="/careers/backend-eng-01">Apply now</a>'
        '<a href="/careers/ml-eng-02">ML Engineer</a><a href="/careers/ml-eng-02">Apply now</a>'
        "</body></html>"
    )
    async with AsyncHttpClient(settings=fast_settings, transport=httpx.MockTransport(handler)) as http:
        ats = await ATSDetectionService(http).detect("https://custom.dev/careers", html)
        assert ats.ats_provider == "Other"
        assert ats.ats_label == "Custom careers platform"
        assert ats.ats_identifier is None
        assert ats.job_source_type == "HTML"


@pytest.mark.anyio
async def test_contact_discovery_isolates_team_cards_and_strips_encoded_mailto(fast_settings) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == "https://sample.io/team":
            return httpx.Response(
                200,
                text=(
                    "<html><body><div class='team-grid'>"
                    "<div><h3>Alice</h3><p>Co-founder & CEO</p></div>"
                    "<div><h3>Bob</h3><p>Co-founder & CTO</p></div>"
                    "</div></body></html>"
                ),
            )
        if url == "https://sample.io/careers":
            return httpx.Response(
                200, text='<html><a href="mailto:%20humancapital@sample.io">Email</a></html>'
            )
        return httpx.Response(404)

    async with AsyncHttpClient(settings=fast_settings, transport=httpx.MockTransport(handler)) as http:
        res = await ContactDiscoveryService(http).discover(
            "https://sample.io",
            "https://sample.io/careers",
            handler(httpx.Request("GET", "https://sample.io/careers")).text,
        )
        alice_roles = [c.contact_type for c in res.contacts if c.name == "Alice"]
        bob_roles = [c.contact_type for c in res.contacts if c.name == "Bob"]
        assert alice_roles == ["Technical Founder"]
        assert bob_roles == ["CTO"]
        assert any(c.email == "humancapital@sample.io" for c in res.contacts)


@pytest.mark.anyio
async def test_dry_run_leaves_all_tables_immutable(session_factory, fast_settings) -> None:
    with session_factory() as session:
        load_companies_from_json(session, mode="insert-only")
        appsmith = session.scalar(select(Company).where(Company.company_name == "Appsmith"))
        assert appsmith is not None
        aid = appsmith.company_id

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == "https://appsmith.com":
            return httpx.Response(200, text='<html><a href="/careers">Careers</a></html>')
        if url == "https://appsmith.com/careers":
            return httpx.Response(
                200, text="<html><title>Appsmith Careers</title><body>No open roles</body></html>"
            )
        return httpx.Response(404)

    svc = CompanyEnrichmentService(
        session_factory, settings=fast_settings, transport=httpx.MockTransport(handler)
    )
    res = await svc.enrich_company_record(aid, dry_run=True)
    assert res["dry_run"] is True

    with session_factory() as session:
        row = session.get(Company, aid)
        enr = session.scalar(select(CompanyEnrichment).where(CompanyEnrichment.company_id == aid))
        assert row is not None and enr is not None
        assert row.careers_url is None
        assert enr.enrichment_status == "PENDING"
        assert session.scalar(select(func.count()).select_from(EnrichmentFieldEvidence)) == 0
        assert session.scalar(select(func.count()).select_from(EnrichmentAuditLog)) == 0


@pytest.mark.anyio
async def test_informational_careers_nav_and_linkedin_redirects_not_custom_ats(
    fast_settings,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == "https://saasbilling.example/company/careers/join-us/":
            return httpx.Response(
                200,
                text=(
                    "<html><body>"
                    '<a href="#explore-apply">Explore + Apply</a>'
                    '<a href="https://www.linkedin.com/company/saasbilling/jobs/">Apply</a>'
                    "</body></html>"
                ),
            )
        return httpx.Response(404)

    careers_html = (
        "<html><head><title>Careers</title></head><body>"
        "<nav>"
        '<a href="/company/careers/how-we-work/">How we work</a>'
        '<a href="/company/careers/life-at-saasbilling/">Life at SaaSBilling</a>'
        '<a href="/company/careers/grow-with-saasbilling/">Grow with SaaSBilling</a>'
        '<a href="/company/careers/join-us/">Join us. Do good work.</a>'
        "</nav>"
        "<main>"
        '<a href="/company/careers/how-we-work/">How we work</a>'
        '<a href="/company/careers/life-at-saasbilling/">Life at SaaSBilling</a>'
        '<a href="/company/careers/grow-with-saasbilling/">Grow with SaaSBilling</a>'
        '<a href="/company/careers/join-us/">Join us. Do good work.</a>'
        '<a href="https://www.linkedin.com/newsletters/saasbilling-updates-1/">Newsletter</a>'
        '<a href="https://www.linkedin.com/company/saasbilling/jobs/?ref=site">Explore Opportunities</a>'
        '<a href="https://in.linkedin.com/company/saasbilling/jobs/">Apply now</a>'
        "</main>"
        "</body></html>"
    )
    async with AsyncHttpClient(settings=fast_settings, transport=httpx.MockTransport(handler)) as http:
        ats = await ATSDetectionService(http).detect(
            "https://saasbilling.example/company/careers/",
            careers_html,
        )
        assert ats.ats_provider == "Unknown"
        assert ats.ats_label == "Unknown"
        assert ats.ats_identifier is None
        assert ats.job_source_type == "Unknown"
        assert ats.needs_manual_review is True
        assert "linkedin.com/company/saasbilling/jobs" in ats.notes


@pytest.mark.anyio
async def test_legitimate_custom_job_board_without_third_party_ats_still_detected(
    fast_settings,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404)

    html_board = (
        "<html><body><main>"
        '<div class="job-card">'
        '<a href="/jobs/req-402-sde-intern">Software Engineering Intern</a>'
        '<a href="/jobs/req-402-sde-intern/apply">Apply now</a>'
        "</div>"
        '<div class="job-card">'
        '<a href="/jobs/req-405-ml-engineer">Graduate ML Engineer</a>'
        '<a href="/jobs/req-405-ml-engineer/apply">Apply now</a>'
        "</div>"
        "</main></body></html>"
    )
    jsonld_board = (
        '<html><script type="application/ld+json">'
        '{"@context":"https://schema.org","@type":"JobPosting","title":"Backend Engineer Intern"}'
        "</script><body><p>Open roles</p></body></html>"
    )

    async with AsyncHttpClient(settings=fast_settings, transport=httpx.MockTransport(handler)) as http:
        ats_html = await ATSDetectionService(http).detect(
            "https://productco.example/careers", html_board
        )
        assert ats_html.ats_provider == "Other"
        assert ats_html.ats_label == "Custom careers platform"
        assert ats_html.ats_identifier is None
        assert ats_html.job_source_type == "HTML"

        ats_jsonld = await ATSDetectionService(http).detect(
            "https://productco.example/careers", jsonld_board
        )
        assert ats_jsonld.ats_provider == "Other"
        assert ats_jsonld.ats_label == "Custom careers platform"
        assert ats_jsonld.ats_identifier is None
        assert ats_jsonld.job_source_type == "JSON"
