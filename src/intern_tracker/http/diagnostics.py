"""URL/text secret redaction and passive task-local HTTP trace helpers."""

from __future__ import annotations

import contextvars
import re
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

_SENSITIVE_QUERY_KEYS = {
    "access_token",
    "api_key",
    "apikey",
    "auth",
    "auth_token",
    "bearer",
    "client_secret",
    "cookie",
    "credential",
    "credentials",
    "jwt",
    "key",
    "passwd",
    "password",
    "secret",
    "session",
    "session_id",
    "sid",
    "sig",
    "signature",
    "token",
}

_HEADER_SECRET_RX = re.compile(
    r"(?i)\b(authorization|cookie|set-cookie|x-api-key|proxy-authorization)\s*[:=]\s*([^\r\n;]+)"
)
_BEARER_RX = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9\-._~+/]+=*")
_URL_USERINFO_RX = re.compile(r"(https?://)([^/\s@:]+:[^/\s@]+@)")

_http_trace_var: contextvars.ContextVar[list[dict[str, Any]] | None] = contextvars.ContextVar(
    "intern_tracker_http_trace",
    default=None,
)


def redact_sensitive_url(url: str | None) -> str | None:
    """Strip userinfo credentials and sensitive query parameters from URLs."""
    if url is None:
        return None
    raw = str(url).strip()
    if not raw:
        return raw
    try:
        parsed = urlparse(raw)
        netloc = parsed.netloc
        if "@" in netloc:
            netloc = netloc.split("@", 1)[1]
        query = parsed.query
        if query:
            pairs = parse_qsl(query, keep_blank_values=True)
            sanitized_pairs = [
                (k, "[REDACTED]" if k.lower() in _SENSITIVE_QUERY_KEYS else v)
                for k, v in pairs
            ]
            query = urlencode(sanitized_pairs)
        return urlunparse((parsed.scheme, netloc, parsed.path, parsed.params, query, parsed.fragment))
    except ValueError:
        return _URL_USERINFO_RX.sub(r"\1[REDACTED]@", raw)


def redact_sensitive_text(text: str | None) -> str | None:
    """Redact credentials, cookies, tokens, and auth headers from free-form text."""
    if text is None:
        return None
    cleaned = _URL_USERINFO_RX.sub(r"\1[REDACTED]@", str(text))
    cleaned = _HEADER_SECRET_RX.sub(r"\1: [REDACTED]", cleaned)
    cleaned = _BEARER_RX.sub("Bearer [REDACTED]", cleaned)
    return cleaned


def start_http_trace() -> contextvars.Token[list[dict[str, Any]] | None]:
    """Enable passive HTTP event capture for the current asyncio task."""
    return _http_trace_var.set([])


def get_http_trace() -> list[dict[str, Any]]:
    """Return captured HTTP diagnostic events for the current asyncio task."""
    events = _http_trace_var.get()
    return list(events) if events else []


def stop_http_trace(token: contextvars.Token[list[dict[str, Any]] | None]) -> list[dict[str, Any]]:
    """Capture accumulated HTTP diagnostic events and reset the task context variable."""
    events = get_http_trace()
    _http_trace_var.reset(token)
    return events


def record_http_trace_event(event: dict[str, Any]) -> None:
    """Append a diagnostic event if tracing is active in the current asyncio task."""
    trace = _http_trace_var.get()
    if trace is not None:
        trace.append(event)
