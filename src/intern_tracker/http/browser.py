"""Optional, lazily imported Playwright browser fallback adapter."""

from __future__ import annotations

import importlib
import importlib.util
from dataclasses import dataclass, field

from intern_tracker.http.client import detect_access_block
from intern_tracker.logging_config import get_logger

logger = get_logger("browser_adapter")

INSTALL_INSTRUCTIONS = (
    "Playwright is not installed. To enable optional browser fallback, run:\n"
    "  pip install playwright\n"
    "  playwright install chromium"
)


class PlaywrightUnavailableError(RuntimeError):
    """Raised when browser rendering is requested but Playwright is not installed."""


@dataclass
class BrowserRenderResult:
    """Rendered HTML and captured network/XHR URLs from Playwright."""

    final_url: str
    html: str
    xhr_urls: list[str] = field(default_factory=list)
    blocked_reason: str | None = None


class OptionalPlaywrightAdapter:
    """Lazily imports Playwright only when static HTTP discovery is insufficient."""

    def __init__(self, timeout_ms: int = 15000) -> None:
        self.timeout_ms = timeout_ms

    @staticmethod
    def is_available() -> bool:
        """Check whether playwright can be imported without launching any browser."""
        return importlib.util.find_spec("playwright") is not None

    async def render_page(self, url: str) -> BrowserRenderResult:
        """Render a JS-heavy page and collect XHR/Fetch URLs for ATS detection."""
        if not self.is_available():
            raise PlaywrightUnavailableError(INSTALL_INSTRUCTIONS)

        pw_module = importlib.import_module("playwright.async_api")
        async_playwright = getattr(pw_module, "async_playwright")
        xhr_urls: list[str] = []

        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True)
            context = await browser.new_context()
            page = await context.new_page()
            page.set_default_timeout(self.timeout_ms)

            def _on_request(req: object) -> None:
                rtype = getattr(req, "resource_type", "")
                rurl = getattr(req, "url", "")
                if rtype in {"xhr", "fetch"} and rurl:
                    xhr_urls.append(rurl)

            page.on("request", _on_request)
            try:
                response = await page.goto(url, wait_until="networkidle", timeout=self.timeout_ms)
                status = response.status if response else None
                html = await page.content()
                final_url = page.url
                block = detect_access_block(status, html)
                if block:
                    logger.warning(
                        "Playwright hit access gate; stopping without bypass",
                        extra={"url": url, "reason": block},
                    )
                return BrowserRenderResult(
                    final_url=final_url,
                    html=html,
                    xhr_urls=xhr_urls,
                    blocked_reason=block,
                )
            finally:
                await context.close()
                await browser.close()
