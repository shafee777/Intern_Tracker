"""Tests for strict research conservatism and non-fabricated contact discovery."""

from __future__ import annotations

import json

import httpx
import pytest

from intern_tracker.http import AsyncHttpClient
from intern_tracker.schemas.enrichment import ATSDetectionResult, CareersDiscoveryResult
from intern_tracker.services.company_research import CompanyResearchService
from intern_tracker.services.contact_discovery import ContactDiscoveryService


@pytest.mark.anyio
async def test_graduate_hiring_and_generic_remote_do_not_fabricate_eligibility(fast_settings) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == "https://gradco.com/about":
            return httpx.Response(
                200,
                text="<html><body>GradCo is a remote-first global company hiring New Grad engineers in Bengaluru.</body></html>",
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    careers = CareersDiscoveryResult(
        careers_url="https://gradco.com/careers",
        verified=True,
        belongs_to_company=True,
        html_content="<html><body>New Graduate Software Engineer Program - Remote</body></html>",
    )
    ats = ATSDetectionResult(
        ats_provider="Lever",
        ats_label="Lever",
        ats_identifier="gradco",
        job_source_type="API",
        job_source_label="Public API",
        endpoint_url="https://api.lever.co/v0/postings/gradco?mode=json",
        endpoint_verified=True,
        payload_sample=[
            {"text": "New Grad Software Engineer", "categories": {"location": "Bengaluru / Remote"}}
        ],
    )

    async with AsyncHttpClient(settings=fast_settings, transport=transport) as http:
        research = await CompanyResearchService(http).enrich("https://gradco.com", careers, ats)
        assert research.internship_eligible == "Unknown"
        assert "Bengaluru" in research.india_locations
        assert "Remote-India" not in research.india_locations
        assert research.funding_stage == "Unknown"
        assert research.employee_range == "Unknown"


@pytest.mark.anyio
async def test_explicit_internship_remote_india_and_public_contacts(fast_settings) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == "https://realco.in/about":
            return httpx.Response(
                200,
                text=(
                    "<html><body>"
                    "<p>Series A startup with 45 employees in Chennai.</p>"
                    "<div><h3>Priya Nair</h3><span>CTO</span></div>"
                    "<a href='mailto:careers@realco.in'>careers@realco.in</a>"
                    "</body></html>"
                ),
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    careers = CareersDiscoveryResult(
        careers_url="https://realco.in/careers",
        verified=True,
        belongs_to_company=True,
        html_content="<html><body>Software Engineering Intern - Remote (India)</body></html>",
    )
    ats = ATSDetectionResult(
        ats_provider="Ashby",
        ats_label="Ashby",
        ats_identifier="realco",
        job_source_type="API",
        job_source_label="Public API",
        endpoint_url="https://api.ashbyhq.com/posting-api/job-board/realco",
        endpoint_verified=True,
        payload_sample={"jobs": [{"title": "Backend Engineering Intern", "location": "Remote - India"}]},
    )

    async with AsyncHttpClient(settings=fast_settings, transport=transport) as http:
        research = await CompanyResearchService(http).enrich("https://realco.in", careers, ats)
        assert research.internship_eligible == "Yes"
        assert research.funding_stage == "Series A"
        assert research.employee_range == "11–50"
        assert "Remote-India" in research.india_locations

        contacts = await ContactDiscoveryService(http).discover(
            "https://realco.in", careers.careers_url, careers.html_content
        )
        assert len(contacts.contacts) == 2
        assert any(c.email == "careers@realco.in" and c.verified for c in contacts.contacts)
        assert any(c.name == "Priya Nair" and c.contact_type == "CTO" and c.verified for c in contacts.contacts)
