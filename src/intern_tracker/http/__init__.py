"""HTTP and optional browser adapter exports."""

from intern_tracker.http.browser import (
    BrowserRenderResult,
    OptionalPlaywrightAdapter,
    PlaywrightUnavailableError,
)
from intern_tracker.http.client import AsyncHttpClient, FetchResult

__all__ = [
    "AsyncHttpClient",
    "BrowserRenderResult",
    "FetchResult",
    "OptionalPlaywrightAdapter",
    "PlaywrightUnavailableError",
]
