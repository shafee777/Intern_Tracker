"""Offline unit & integration tests for Wave 1 connector expansions and upgrades."""

from __future__ import annotations

import json
import uuid

import httpx
import pytest
from sqlalchemy import select

from intern_tracker.connectors.base import should_fetch_detail_for_title
from intern_tracker.connectors.schemas import DiscoveryStatus
from intern_tracker.db.models import Company, CompanyEnrichment, EnrichmentFieldEvidence
from intern_tracker.services import JobDiscoveryService


def _seed_company(
    session_factory,
    *,
    name: str,
    provider: str,
    identifier: str,
    careers_url: str,
    detected_label: str | None = None,
) -> None:
    cid = uuid.uuid4()
    with session_factory() as session:
        comp = Company(
            company_id=cid,
            company_name=name,
            ats_provider=provider,
            ats_identifier=identifier,
            careers_url=careers_url,
            priority="P1",
            data_source="test",
        )
        session.add(comp)
        session.add(
            CompanyEnrichment(
                company_id=cid,
                enrichment_status="VERIFIED",
                discovered_careers_url=careers_url,
                detected_ats_label=detected_label,
            )
        )
        session.add(
            EnrichmentFieldEvidence(
                company_id=cid,
                field_name="careers_url",
                observed_value=careers_url,
                source_url=careers_url,
                extraction_method="test",
                confidence_level="High",
                verification_status="VERIFIED",
            )
        )
        session.commit()


def test_should_fetch_detail_for_title_priority_and_budget() -> None:
    assert should_fetch_detail_for_title("Software Engineer Intern", 0) is True
    assert should_fetch_detail_for_title("2027 University Graduate - SDE", 0) is True
    assert should_fetch_detail_for_title("Principal Software Engineer", 50) is False
    assert should_fetch_detail_for_title("Vice President Engineering", 50) is False
    assert should_fetch_detail_for_title("Software Engineer", 5) is True
    assert should_fetch_detail_for_title("Software Engineer", 0) is False


@pytest.mark.anyio
async def test_goldman_atlassian_jsonld_phenom_widgets_and_radancy_st5(
    session_factory, fast_settings
) -> None:
    _seed_company(
        session_factory,
        name="Goldman Sachs",
        provider="Other",
        identifier="goldman-sachs",
        careers_url="https://higher.gs.com/results",
        detected_label="Goldman Sachs GraphQL",
    )
    _seed_company(
        session_factory,
        name="Atlassian",
        provider="Other",
        identifier="atlassian",
        careers_url="https://www.atlassian.com/company/careers/all-jobs",
        detected_label="Atlassian SSR",
    )
    _seed_company(
        session_factory,
        name="5C Network",
        provider="Other",
        identifier="5cnetwork",
        careers_url="https://www.5cnetwork.com/careers",
        detected_label="JSON-LD JobPosting",
    )
    _seed_company(
        session_factory,
        name="UPS",
        provider="Other",
        identifier="ups",
        careers_url="https://www.jobs-ups.com/global/en",
        detected_label="Phenom People",
    )
    _seed_company(
        session_factory,
        name="Palo Alto Networks",
        provider="Other",
        identifier="paloaltonetworks",
        careers_url="https://jobs.paloaltonetworks.com/en/search-jobs",
        detected_label="Radancy / TalentBrew",
    )

    detail_calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "api-higher.gs.com/gateway/api/v1/graphql" in url:
            body = json.loads(request.content.decode("utf-8"))
            op = body.get("operationName")
            if op == "GetRoles":
                return httpx.Response(
                    200,
                    json={
                        "data": {
                            "roleSearch": {
                                "totalCount": 2,
                                "items": [
                                    {
                                        "roleId": "gs-1",
                                        "corporateTitle": "Analyst",
                                        "jobTitle": "Software Engineering Analyst",
                                        "jobFunction": "Engineering",
                                        "division": "Engineering",
                                        "status": "POSTED",
                                        "jobType": {"code": "FT", "description": "Full Time"},
                                        "locations": [{"primary": True, "country": "India", "state": "Karnataka", "city": "Bengaluru"}],
                                        "externalSource": {"sourceId": "190001"},
                                    },
                                    {
                                        "roleId": "gs-2",
                                        "corporateTitle": "Vice President",
                                        "jobTitle": "VP Platform Engineering",
                                        "jobFunction": "Engineering",
                                        "division": "Engineering",
                                        "status": "POSTED",
                                        "jobType": {"code": "FT", "description": "Full Time"},
                                        "locations": [{"primary": True, "country": "India", "state": "Telangana", "city": "Hyderabad"}],
                                        "externalSource": {"sourceId": "190002"},
                                    },
                                ],
                            }
                        }
                    },
                )
            if op == "GetRoleById":
                sid = body["variables"]["externalSourceId"]
                detail_calls.append(f"gs:{sid}")
                return httpx.Response(
                    200,
                    json={
                        "data": {
                            "role": {
                                "roleId": "gs-1",
                                "descriptionHtml": "<p>Early career Java and Python engineering analyst (0-2 years).</p>",
                                "skillset": "Python, Java",
                                "externalSource": {"sourceId": sid, "externalApplicationUrl": f"https://higher.gs.com/apply/{sid}"},
                            }
                        }
                    },
                )
        if url == "https://www.atlassian.com/company/careers/all-jobs":
            return httpx.Response(
                200,
                text=(
                    "<table>"
                    '<tr><td><a href="/company/careers/details/26530">Graduate Software Engineer</a></td><td>Bengaluru or Remote</td></tr>'
                    '<tr><td><a href="/company/careers/details/26531">Senior Product Manager</a></td><td>San Francisco, United States</td></tr>'
                    "</table>"
                ),
                headers={"content-type": "text/html"},
            )
        if url == "https://www.atlassian.com/company/careers/details/26530":
            return httpx.Response(
                200,
                text='<main><p>2027 graduate software engineering role in Kotlin and Python.</p>' + ("x" * 100) + "</main>",
                headers={"content-type": "text/html"},
            )
        if url == "https://www.5cnetwork.com/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n", headers={"content-type": "text/plain"})
        if url == "https://www.5cnetwork.com/careers":
            return httpx.Response(
                200,
                text='<a href="/jobs/ai-engineer">AI Engineer</a>',
                headers={"content-type": "text/html"},
            )
        if url == "https://www.5cnetwork.com/jobs/ai-engineer":
            ld = json.dumps(
                {
                    "@type": "JobPosting",
                    "title": "Forward Deployed Engineer AI",
                    "datePosted": "2026-12-16",
                    "employmentType": "FULL_TIME",
                    "description": "<p>Python and ML systems in Bengaluru.</p>",
                    "jobLocation": {
                        "address": {
                            "addressLocality": "Bengaluru",
                            "addressRegion": "Karnataka",
                            "addressCountry": "India",
                        }
                    },
                    "url": "https://www.5cnetwork.com/jobs/ai-engineer",
                }
            )
            return httpx.Response(
                200,
                text=f'<script type="application/ld+json">{ld}</script>',
                headers={"content-type": "text/html"},
            )
        if "www.jobs-ups.com/global/en/search-results" in url:
            ddo = json.dumps({"eagerLoadRefineSearch": {"status": 200, "totalHits": 0, "data": {"jobs": []}}})
            return httpx.Response(200, text=f"<script>phApp.ddo = {ddo};</script>", headers={"content-type": "text/html"})
        if url == "https://www.jobs-ups.com/widgets":
            return httpx.Response(
                200,
                json={
                    "refineSearch": {
                        "status": 200,
                        "totalHits": 1,
                        "data": {
                            "jobs": [
                                {
                                    "reqId": "R-UPS-1",
                                    "jobSeqNo": "UPS1",
                                    "title": "Software Developer Trainee",
                                    "country": "India",
                                    "cityStateCountry": "Chennai, Tamil Nadu, India",
                                    "ml_skills": ["Python", "SQL"],
                                }
                            ]
                        },
                    }
                },
            )
        if "jobs.paloaltonetworks.com/en/search-jobs/results" in url:
            assert "SearchType=5" in url
            assert "OrganizationIds=" not in url
            frag = (
                '<ul>'
                '<li><a href="/en/job/bengaluru/software-engineer/47263/1001" data-job-id="1001"><h2>Software Engineer</h2></a></li>'
                '<li><a href="/en/job/amsterdam/account-manager/47263/1002" data-job-id="1002"><h2>Account Manager</h2></a></li>'
                "</ul>"
            )
            return httpx.Response(200, json={"results": frag, "hasJobs": True, "hasContent": True})
        if "jobs.paloaltonetworks.com/en/job/bengaluru/software-engineer/47263/1001" in url:
            ld = json.dumps(
                {
                    "@type": "JobPosting",
                    "datePosted": "2026-12-17",
                    "employmentType": "FULL_TIME",
                    "description": "<p>Build cloud security Go and Python services.</p>",
                }
            )
            return httpx.Response(200, text=f'<script type="application/ld+json">{ld}</script>', headers={"content-type": "text/html"})
        return httpx.Response(404)

    svc = JobDiscoveryService(
        session_factory,
        settings=fast_settings,
        transport=httpx.MockTransport(handler),
    )

    gs = await svc.discover_company("Goldman Sachs", dry_run=False, persist=True)
    assert gs.discovery_status == DiscoveryStatus.SUCCESS
    assert gs.raw_count == 2
    assert gs.new_count == 2
    # Vice President detail call should have been skipped while Analyst was fetched
    assert detail_calls == ["gs:190001"]

    atl = await svc.discover_company("Atlassian", dry_run=False, persist=True)
    assert atl.discovery_status == DiscoveryStatus.SUCCESS
    assert atl.raw_count == 1
    assert atl.new_count == 1

    c5 = await svc.discover_company("5C Network", dry_run=False, persist=True)
    assert c5.discovery_status == DiscoveryStatus.SUCCESS
    assert c5.raw_count == 1
    assert c5.new_count == 1

    ups = await svc.discover_company("UPS", dry_run=False, persist=True)
    assert ups.discovery_status == DiscoveryStatus.SUCCESS
    assert ups.raw_count == 1
    assert ups.new_count == 1

    panw = await svc.discover_company("Palo Alto Networks", dry_run=False, persist=True)
    assert panw.discovery_status == DiscoveryStatus.SUCCESS
    assert panw.raw_count == 1
    assert panw.new_count == 1
