"""HTTP and optional browser adapter exports."""

from intern_tracker.http.browser import (
    BrowserRenderResult,
    OptionalPlaywrightAdapter,
    PlaywrightUnavailableError,
)
from intern_tracker.http.client import AsyncHttpClient, FetchResult, extract_rate_limit_host

__all__ = [
    "AsyncHttpClient",
    "BrowserRenderResult",
    "FetchResult",
    "OptionalPlaywrightAdapter",
    "PlaywrightUnavailableError",
    "extract_rate_limit_host",
]
