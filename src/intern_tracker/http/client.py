"""Async HTTP client with per-domain concurrency caps, rate limiting, retries, and block detection."""

from __future__ import annotations

import asyncio
import random
import re
import ssl
import time
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlparse

import httpx

from intern_tracker.config import Settings, get_settings
from intern_tracker.http.diagnostics import (
    record_http_trace_event,
    redact_sensitive_text,
    redact_sensitive_url,
)
from intern_tracker.http.host_guard import HostCircuitStore
from intern_tracker.logging_config import get_logger

logger = get_logger("http_client")

TRANSIENT_STATUS_CODES = {429, 500, 502, 503, 504}
CAPTCHA_MARKERS = (
    "cf-turnstile",
    "g-recaptcha",
    "hcaptcha",
    "verify you are human",
    "attention required! | cloudflare",
    "captcha-delivery",
    "are you a robot",
)


@dataclass
class FetchResult:
    """Normalized HTTP response wrapper."""

    url: str
    final_url: str
    status_code: int | None
    text: str = ""
    content_type: str = ""
    ok: bool = False
    blocked_reason: str | None = None
    error: str | None = None
    elapsed_ms: int = 0
    retry_count: int = 0
    rate_limited_count: int = 0


_WORKDAY_CLUSTER_RX = re.compile(r"(?:^|\.)((?:wd\d+|impl)\.myworkdayjobs\.com)$", re.IGNORECASE)


def extract_rate_limit_host(url: str) -> str:
    """Return the rate-limit grouping key for a URL, clustering Workday tenants by wdN host."""
    netloc = (urlparse(url).netloc or "unknown").lower()
    m = _WORKDAY_CLUSTER_RX.search(netloc)
    if m:
        return m.group(1).lower()
    return netloc


def _is_ssl_exception(exc: BaseException) -> bool:
    cur: BaseException | None = exc
    seen: set[int] = set()
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        if isinstance(cur, ssl.SSLError):
            return True
        msg = f"{type(cur).__name__}: {cur}".lower()
        if "ssl" in msg or "certificate" in msg or "tls" in msg:
            return True
        cur = cur.__cause__ or cur.__context__
    return False


def detect_access_block(
    status_code: int | None,
    body: str,
    *,
    headers: Any | None = None,
    final_url: str | None = None,
) -> str | None:
    """Detect CAPTCHA, anti-bot challenge, or auth gate without attempting any bypass."""
    if headers is not None and headers.get("cf-mitigated"):
        return f"Cloudflare challenge gate (HTTP {status_code})"
    if status_code == 202 and not (body or "").strip():
        return "Empty HTTP 202 bot challenge detected"
    lower = body[:25000].lower()
    for marker in CAPTCHA_MARKERS:
        if marker in lower:
            return f"Anti-bot/CAPTCHA gate detected ({marker})"
    if status_code in {401, 403}:
        return f"Access restricted (HTTP {status_code})"
    if final_url and re.search(r"(?:^|/)(?:login|signin|sso|auth)(?:[/?#]|$)", final_url, re.I):
        return f"Redirected to auth/login gate ({final_url})"
    return None


class AsyncHttpClient:
    """Resilient async HTTP client respecting per-domain limits and backoff."""

    def __init__(
        self,
        settings: Settings | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        *,
        domain_concurrency_override: int | None = None,
        domain_min_delay_override: float | None = None,
        max_retries_override: int | None = None,
        host_circuit_store: HostCircuitStore | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self._transport = transport
        self._client: httpx.AsyncClient | None = None
        self._host_circuit = host_circuit_store
        self._domain_concurrency = (
            domain_concurrency_override
            if domain_concurrency_override is not None
            else self.settings.per_domain_concurrency
        )
        self._domain_min_delay = (
            domain_min_delay_override
            if domain_min_delay_override is not None
            else self.settings.per_domain_min_delay_seconds
        )
        self._max_retries = (
            max_retries_override
            if max_retries_override is not None
            else self.settings.http_max_retries
        )
        self._global_sem = asyncio.Semaphore(self.settings.global_concurrency)
        self._domain_sems: dict[str, asyncio.Semaphore] = defaultdict(
            lambda: asyncio.Semaphore(self._domain_concurrency)
        )
        self._domain_locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._last_request_ts: dict[str, float] = {}
        self._metrics: dict[str, int] = {
            "requests": 0,
            "retries": 0,
            "http_429": 0,
            "http_403_captcha": 0,
        }

    def get_metrics(self) -> dict[str, int]:
        """Return cumulative HTTP telemetry counters for this client instance."""
        return dict(self._metrics)

    async def __aenter__(self) -> AsyncHttpClient:
        headers = {
            "User-Agent": self.settings.user_agent,
            "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
            "Accept-Encoding": "gzip, deflate",
        }
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(self.settings.http_timeout_seconds),
            follow_redirects=True,
            headers=headers,
            transport=self._transport,
        )
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def _throttle_domain(self, domain: str) -> None:
        min_delay = self._domain_min_delay
        if self._host_circuit is not None:
            wait_for = self._host_circuit.reserve_delay(
                domain, min_interval_override=min_delay if min_delay > 0 else None
            )
            if wait_for > 0:
                await asyncio.sleep(wait_for)
            return
        if min_delay <= 0:
            return
        async with self._domain_locks[domain]:
            now = time.monotonic()
            last = self._last_request_ts.get(domain)
            if last is not None:
                wait_for = min_delay - (now - last)
                if wait_for > 0:
                    await asyncio.sleep(wait_for)
            self._last_request_ts[domain] = time.monotonic()

    async def get(self, url: str, headers: dict[str, str] | None = None) -> FetchResult:
        """Fetch URL with per-domain concurrency cap, throttling, and exponential backoff."""
        return await self._request("GET", url, headers=headers)

    async def post(
        self,
        url: str,
        *,
        json: Any = None,
        headers: dict[str, str] | None = None,
    ) -> FetchResult:
        """Send HTTP POST request with per-domain concurrency cap, throttling, and backoff."""
        return await self._request("POST", url, json_body=json, headers=headers)

    async def _request(
        self,
        method: str,
        url: str,
        *,
        json_body: Any = None,
        headers: dict[str, str] | None = None,
    ) -> FetchResult:
        """Execute an HTTP GET or POST request with retries and block detection."""
        if self._client is None:
            raise RuntimeError("AsyncHttpClient must be used inside 'async with'.")

        domain = extract_rate_limit_host(url)
        start = time.monotonic()
        last_error: str | None = None
        last_status: int | None = None
        retry_count = 0
        rate_limited_count = 0

        if self._host_circuit is not None:
            open_until = self._host_circuit.check_cooldown(domain)
            if open_until is not None:
                when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(open_until))
                return FetchResult(
                    url=url,
                    final_url=url,
                    status_code=429,
                    ok=False,
                    blocked_reason=f"Host family '{domain}' cooling down until {when}",
                    error=f"Host family '{domain}' cooling down until {when}",
                    elapsed_ms=0,
                    retry_count=0,
                    rate_limited_count=0,
                )

        async with self._global_sem, self._domain_sems[domain]:
            saw_429 = False
            for attempt in range(self._max_retries + 1):
                await self._throttle_domain(domain)
                self._metrics["requests"] += 1
                try:
                    if method.upper() == "POST":
                        resp = await self._client.post(url, json=json_body, headers=headers)
                    else:
                        resp = await self._client.get(url, headers=headers)
                    last_status = resp.status_code
                    body = resp.text or ""
                    ctype = resp.headers.get("content-type", "")
                    final_url = str(resp.url)

                    if resp.history or final_url != url:
                        record_http_trace_event(
                            {
                                "type": "redirect",
                                "url": url,
                                "final_url": final_url,
                                "status_codes": [r.status_code for r in resp.history]
                                + [resp.status_code],
                            }
                        )

                    block = detect_access_block(
                        resp.status_code,
                        body,
                        headers=resp.headers,
                        final_url=final_url if resp.history else None,
                    )
                    if block is not None:
                        self._metrics["http_403_captcha"] += 1
                        record_http_trace_event(
                            {
                                "type": "captcha"
                                if ("CAPTCHA" in block or "Anti-bot" in block)
                                else "blocked",
                                "url": url,
                                "final_url": final_url,
                                "status_code": resp.status_code,
                                "reason": block,
                            }
                        )
                        logger.warning(
                            "Access blocked or gated; stopping without bypass",
                            extra={
                                "url": redact_sensitive_url(url),
                                "final_url": redact_sensitive_url(final_url),
                                "reason": redact_sensitive_text(block),
                            },
                        )
                        return FetchResult(
                            url=url,
                            final_url=final_url,
                            status_code=resp.status_code,
                            text=body,
                            content_type=ctype,
                            ok=False,
                            blocked_reason=block,
                            elapsed_ms=int((time.monotonic() - start) * 1000),
                            retry_count=retry_count,
                            rate_limited_count=rate_limited_count,
                        )

                    if resp.status_code in TRANSIENT_STATUS_CODES:
                        if resp.status_code == 429:
                            saw_429 = True
                            rate_limited_count += 1
                            self._metrics["http_429"] += 1
                            if self._host_circuit is not None:
                                self._host_circuit.record_rate_limit_step(
                                    domain,
                                    min_interval_override=self._domain_min_delay
                                    if self._domain_min_delay > 0
                                    else None,
                                )
                        last_error = f"Transient HTTP {resp.status_code}"
                        raw_ra = resp.headers.get("retry-after")
                        if (
                            self._host_circuit is not None
                            and resp.status_code in {429, 503}
                            and raw_ra
                        ):
                            long_ra = self._parse_retry_after_seconds(raw_ra)
                            if long_ra is not None and long_ra > self.settings.http_backoff_max_seconds:
                                until = self._host_circuit.open_circuit(domain, long_ra)
                                when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(until))
                                return FetchResult(
                                    url=url,
                                    final_url=final_url,
                                    status_code=resp.status_code,
                                    text=body,
                                    content_type=ctype,
                                    ok=False,
                                    blocked_reason=f"Host family '{domain}' parked per Retry-After until {when}",
                                    error=last_error,
                                    elapsed_ms=int((time.monotonic() - start) * 1000),
                                    retry_count=retry_count,
                                    rate_limited_count=rate_limited_count,
                                )
                        if attempt < self._max_retries:
                            retry_count += 1
                            self._metrics["retries"] += 1
                            delay = self._compute_delay(attempt, raw_ra)
                            await asyncio.sleep(delay)
                            continue
                        if saw_429 and self._host_circuit is not None:
                            self._host_circuit.record_exhausted_429(domain)
                        record_http_trace_event(
                            {
                                "type": "http_error",
                                "url": url,
                                "final_url": final_url,
                                "status_code": resp.status_code,
                                "error": last_error,
                            }
                        )
                        return FetchResult(
                            url=url,
                            final_url=final_url,
                            status_code=resp.status_code,
                            text=body,
                            content_type=ctype,
                            ok=False,
                            error=last_error,
                            elapsed_ms=int((time.monotonic() - start) * 1000),
                            retry_count=retry_count,
                            rate_limited_count=rate_limited_count,
                        )

                    if resp.status_code >= 400:
                        record_http_trace_event(
                            {
                                "type": "http_error",
                                "url": url,
                                "final_url": final_url,
                                "status_code": resp.status_code,
                                "error": f"HTTP {resp.status_code}",
                            }
                        )
                    elif self._host_circuit is not None:
                        self._host_circuit.record_success(
                            domain,
                            min_interval_override=self._domain_min_delay
                            if self._domain_min_delay > 0
                            else None,
                        )

                    return FetchResult(
                        url=url,
                        final_url=final_url,
                        status_code=resp.status_code,
                        text=body,
                        content_type=ctype,
                        ok=200 <= resp.status_code < 400,
                        error=None if resp.status_code < 400 else f"HTTP {resp.status_code}",
                        elapsed_ms=int((time.monotonic() - start) * 1000),
                        retry_count=retry_count,
                        rate_limited_count=rate_limited_count,
                    )
                except (httpx.TimeoutException, httpx.TransportError) as exc:
                    last_error = f"{type(exc).__name__}: {exc}"
                    logger.warning(
                        "HTTP request failed",
                        extra={
                            "url": redact_sensitive_url(url),
                            "attempt": attempt + 1,
                            "error": redact_sensitive_text(last_error),
                        },
                    )
                    if attempt < self._max_retries:
                        retry_count += 1
                        self._metrics["retries"] += 1
                        await asyncio.sleep(self._compute_delay(attempt, None))
                        continue
                    record_http_trace_event(
                        {
                            "type": "ssl_failure" if _is_ssl_exception(exc) else "http_error",
                            "url": url,
                            "final_url": url,
                            "status_code": last_status,
                            "error": last_error,
                        }
                    )

        return FetchResult(
            url=url,
            final_url=url,
            status_code=last_status,
            ok=False,
            error=last_error or "Unknown HTTP failure",
            elapsed_ms=int((time.monotonic() - start) * 1000),
            retry_count=retry_count,
            rate_limited_count=rate_limited_count,
        )

    def _parse_retry_after_seconds(self, retry_after: str | None) -> float | None:
        if not retry_after:
            return None
        raw = retry_after.strip()
        try:
            return max(0.0, float(raw))
        except ValueError:
            try:
                target_dt = parsedate_to_datetime(raw)
                if target_dt.tzinfo is None:
                    target_dt = target_dt.replace(tzinfo=timezone.utc)
                return max(0.0, (target_dt - datetime.now(timezone.utc)).total_seconds())
            except (TypeError, ValueError):
                return None

    def _compute_delay(self, attempt: int, retry_after: str | None) -> float:
        ra_sec = self._parse_retry_after_seconds(retry_after)
        if ra_sec is not None:
            return min(ra_sec, self.settings.http_backoff_max_seconds)
        base = self.settings.http_backoff_base_seconds * (2**attempt)
        jitter = random.uniform(0.0, 0.35 * base)
        return min(base + jitter, self.settings.http_backoff_max_seconds)
