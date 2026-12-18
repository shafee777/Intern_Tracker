"""HTTP and optional browser adapter exports."""

from intern_tracker.http.browser import (
    BrowserRenderResult,
    OptionalPlaywrightAdapter,
    PlaywrightUnavailableError,
)
from intern_tracker.http.client import AsyncHttpClient, FetchResult, extract_rate_limit_host
from intern_tracker.http.host_guard import (
    DEFAULT_HOST_POLICY,
    WORKDAY_HOST_POLICY,
    HostCircuitStore,
    HostRatePolicy,
    policy_for_host_family,
)

__all__ = [
    "AsyncHttpClient",
    "BrowserRenderResult",
    "DEFAULT_HOST_POLICY",
    "FetchResult",
    "HostCircuitStore",
    "HostRatePolicy",
    "OptionalPlaywrightAdapter",
    "PlaywrightUnavailableError",
    "WORKDAY_HOST_POLICY",
    "extract_rate_limit_host",
    "policy_for_host_family",
]
