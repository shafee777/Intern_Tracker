"""Tests for graceful optional Playwright fallback when Playwright is unavailable."""

from __future__ import annotations

import httpx
import pytest

from intern_tracker.http import AsyncHttpClient, OptionalPlaywrightAdapter, PlaywrightUnavailableError
from intern_tracker.services.careers_discovery import CareersDiscoveryService


@pytest.mark.anyio
async def test_browser_fallback_fails_gracefully_when_playwright_missing(
    fast_settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(OptionalPlaywrightAdapter, "is_available", staticmethod(lambda: False))

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == "https://spa-startup.io":
            return httpx.Response(200, text='<html><body><div id="__next"></div></body></html>')
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    async with AsyncHttpClient(settings=fast_settings, transport=transport) as http:
        svc = CareersDiscoveryService(http, settings=fast_settings)
        res = await svc.discover("SPA Startup", "https://spa-startup.io")
        assert res.verified is False
        assert res.needs_manual_review is True
        assert res.browser_fallback_used is False
        assert res.blocked_reason is not None
        assert "pip install playwright" in res.blocked_reason


@pytest.mark.anyio
async def test_playwright_adapter_raises_clear_error_when_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(OptionalPlaywrightAdapter, "is_available", staticmethod(lambda: False))
    adapter = OptionalPlaywrightAdapter()
    with pytest.raises(PlaywrightUnavailableError, match="playwright install chromium"):
        await adapter.render_page("https://example.com")
