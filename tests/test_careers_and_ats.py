"""Tests for static HTTP careers discovery, ATS detection, and block handling."""

from __future__ import annotations

import json

import httpx
import pytest

from intern_tracker.http import AsyncHttpClient
from intern_tracker.services.ats_detection import ATSDetectionService
from intern_tracker.services.careers_discovery import CareersDiscoveryService


@pytest.mark.anyio
async def test_static_careers_and_greenhouse_api_detection(fast_settings) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == "https://example.ai":
            return httpx.Response(
                200,
                text='<html><body><nav><a href="/careers">Careers</a></nav></body></html>',
                headers={"content-type": "text/html"},
            )
        if url == "https://example.ai/careers":
            return httpx.Response(
                200,
                text=(
                    '<html><head><title>Example AI Careers</title></head>'
                    '<body><iframe src="https://boards.greenhouse.io/embed/job_board?for=exampleai"></iframe></body></html>'
                ),
                headers={"content-type": "text/html"},
            )
        if url == "https://boards-api.greenhouse.io/v1/boards/exampleai/jobs?content=true":
            return httpx.Response(
                200,
                text=json.dumps(
                    {
                        "jobs": [
                            {
                                "id": 101,
                                "title": "Software Engineer Intern",
                                "location": {"name": "Bengaluru, India"},
                            }
                        ]
                    }
                ),
                headers={"content-type": "application/json"},
            )
        return httpx.Response(404, text="Not Found")

    transport = httpx.MockTransport(handler)
    async with AsyncHttpClient(settings=fast_settings, transport=transport) as http:
        careers = await CareersDiscoveryService(http, settings=fast_settings).discover(
            "Example AI", "https://example.ai"
        )
        assert careers.verified is True
        assert careers.belongs_to_company is True
        assert careers.careers_url == "https://example.ai/careers"
        assert careers.browser_fallback_used is False

        ats = await ATSDetectionService(http).detect(careers.careers_url, careers.html_content)
        assert ats.ats_provider == "Greenhouse"
        assert ats.ats_identifier == "exampleai"
        assert ats.job_source_type == "API"
        assert ats.endpoint_verified is True


@pytest.mark.anyio
async def test_custom_ats_maps_to_other_and_preserves_custom_label(fast_settings) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == "https://customco.in":
            return httpx.Response(200, text='<html><a href="/jobs">Join Us</a></html>')
        if url == "https://customco.in/jobs":
            return httpx.Response(
                200,
                text=(
                    '<html><script type="application/ld+json">'
                    '{"@type":"JobPosting","title":"Backend Engineer"}'
                    "</script><body>CustomCo Jobs</body></html>"
                ),
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    async with AsyncHttpClient(settings=fast_settings, transport=transport) as http:
        careers = await CareersDiscoveryService(http, settings=fast_settings).discover(
            "CustomCo", "https://customco.in"
        )
        ats = await ATSDetectionService(http).detect(careers.careers_url, careers.html_content)
        assert ats.ats_provider == "Other"
        assert ats.ats_label == "Custom careers platform"
        assert ats.job_source_type == "JSON"


@pytest.mark.anyio
async def test_captcha_stops_without_bypass(fast_settings) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            403,
            text="<html><title>Attention Required! | Cloudflare</title><div class='cf-turnstile'></div></html>",
        )

    transport = httpx.MockTransport(handler)
    async with AsyncHttpClient(settings=fast_settings, transport=transport) as http:
        careers = await CareersDiscoveryService(http, settings=fast_settings).discover(
            "BlockedCo", "https://blockedco.com"
        )
        assert careers.verified is False
        assert careers.needs_manual_review is True
        assert careers.blocked_reason is not None
        assert "Anti-bot/CAPTCHA" in careers.blocked_reason
