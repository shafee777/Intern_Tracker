"""Base connector abstraction and shared HTTP/JSON validation helpers."""

from __future__ import annotations

import json
import re
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from typing import Any

from intern_tracker.connectors.schemas import (
    CompanyBoardTarget,
    ConnectorDiscoveryResult,
    DiscoveredRawJob,
    DiscoveryStatus,
    SourceCoverage,
)
from intern_tracker.http import AsyncHttpClient, FetchResult

_HTML_SNIPPET_RX = re.compile(r"^\s*(?:<!doctype\s+html|<html\b|<head\b|<body\b)", re.I)

_INDIA_TOKEN_RX = re.compile(
    r"\b(?:india|bengaluru|bangalore|hyderabad|pune|mumbai|chennai|gurugram|gurgaon|"
    r"noida|greater noida|new delhi|delhi|kolkata|ahmedabad|kochi|cochin|"
    r"thiruvananthapuram|trivandrum|jaipur|indore|chandigarh|coimbatore|nagpur|vadodara|surat|mohali|bhubaneswar)\b",
    re.IGNORECASE,
)
_NON_INDIA_INDIANA_RX = re.compile(r"\b(?:indiana|indianapolis)\b", re.IGNORECASE)
_EARLY_CAREER_DETAIL_RX = re.compile(
    r"\b(?:intern|internship|graduate|new\s+grad|trainee|apprentice|fresher|campus|university|entry[- ]level|junior|sde[- ]?1|sde[- ]?i|associate\s+(?:software|engineer|developer|analyst|consultant))\b",
    re.IGNORECASE,
)
_SENIOR_DETAIL_SKIP_RX = re.compile(
    r"(?<![a-z0-9])(?:director|vice\s+president|\bvp\b|\bsvp\b|\bevp\b|\bavp\b|chief\b|"
    r"principal\b|distinguished|fellow|sr\.?\s+manager|senior\s+manager|senior\s+director|"
    r"staff\s+(?:software|engineer|scientist|data|sre|security|product|quality)|"
    r"engineering\s+manager|product\s+manager|program\s+manager|project\s+manager)(?![a-z0-9])",
    re.IGNORECASE,
)


def should_fetch_detail_for_title(title: str | None, remaining_budget: int) -> bool:
    """Prioritize early-career detail fetches, skip senior-only titles, and enforce budget."""
    text = (title or "").strip()
    if text and _EARLY_CAREER_DETAIL_RX.search(text):
        return True
    if text and _SENIOR_DETAIL_SKIP_RX.search(text):
        return False
    return remaining_budget > 0


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def is_india_or_remote_india(
    *,
    country_code: str | None = None,
    locations: list[str] | None = None,
    workplace_text: str | None = None,
) -> bool:
    """Return True when primary/secondary locations or country indicate India / REMOTE_INDIA."""
    cc = (country_code or "").strip().lower()
    if cc in {"in", "ind", "india"}:
        return True
    combined = " ; ".join(x.strip() for x in (locations or []) if x and x.strip())
    if workplace_text:
        combined = f"{combined} ; {workplace_text}".strip(" ;")
    if not combined:
        return False
    cleaned = _NON_INDIA_INDIANA_RX.sub("", combined)
    return bool(_INDIA_TOKEN_RX.search(cleaned))


def join_unique_locations(*loc_parts: str | None) -> str | None:
    """Join distinct non-empty location strings while preserving multi-location order."""
    seen: set[str] = set()
    ordered: list[str] = []
    for part in loc_parts:
        if not part:
            continue
        cleaned = " ".join(str(part).split()).strip()
        if not cleaned:
            continue
        key = cleaned.lower()
        if key not in seen:
            seen.add(key)
            ordered.append(cleaned)
    return "; ".join(ordered) if ordered else None


def build_discovery_result(
    target: CompanyBoardTarget,
    *,
    connector_name: str,
    source_endpoint: str | None,
    status: DiscoveryStatus,
    raw_jobs: list[DiscoveredRawJob],
    started_at: datetime,
    duration_ms: int,
    pages_fetched: int,
    http_status: int | None = None,
    error_details: str | None = None,
    warnings: list[str] | None = None,
    is_full_sync: bool = False,
    pagination_complete: bool = False,
    source_coverage: SourceCoverage = SourceCoverage.UNKNOWN,
) -> ConnectorDiscoveryResult:
    """Construct a typed ConnectorDiscoveryResult consistently across connectors."""
    return ConnectorDiscoveryResult(
        company_id=target.company_id,
        company_name=target.company_name,
        provider=target.ats_provider or "Unknown",
        connector_name=connector_name,
        board_identifier=target.ats_identifier,
        source_scope=target.source_scope,
        source_endpoint=source_endpoint,
        discovery_status=status,
        is_full_sync=is_full_sync,
        pagination_complete=pagination_complete,
        source_coverage=source_coverage,
        raw_jobs=raw_jobs,
        fetched_count=len(raw_jobs),
        http_status=http_status,
        error_details=error_details,
        duration_ms=duration_ms,
        sync_started_at=started_at,
        sync_completed_at=utcnow(),
        pages_fetched=pages_fetched,
        warnings=list(warnings or []),
    )


def parse_json_api_response(
    fetch_result: FetchResult,
) -> tuple[Any | None, DiscoveryStatus | None, str | None]:
    """Validate an HTTP FetchResult from a JSON API endpoint.

    Distinguishes access blocks, HTTP failures, HTTP 200 HTML error pages, and malformed JSON.
    """
    if fetch_result.blocked_reason:
        return None, DiscoveryStatus.BLOCKED, fetch_result.blocked_reason

    if not fetch_result.ok:
        detail = fetch_result.error or f"HTTP {fetch_result.status_code}"
        return None, DiscoveryStatus.FAILED, detail

    body = fetch_result.text or ""
    ctype = (fetch_result.content_type or "").lower()
    if "text/html" in ctype or _HTML_SNIPPET_RX.search(body):
        title_match = re.search(r"<title[^>]*>\s*([^<]{1,80}?)\s*</title>", body[:4000], re.I)
        title_note = f" (HTML title: '{title_match.group(1).strip()}')" if title_match else ""
        return (
            None,
            DiscoveryStatus.FAILED,
            f"Expected JSON API response from {fetch_result.final_url}, received HTML error/landing page (HTTP {fetch_result.status_code}){title_note}",
        )

    if not body.strip():
        return (
            None,
            DiscoveryStatus.FAILED,
            f"Empty non-JSON body returned by {fetch_result.final_url}",
        )

    try:
        parsed = json.loads(body)
    except json.JSONDecodeError as exc:
        return (
            None,
            DiscoveryStatus.FAILED,
            f"Malformed JSON from {fetch_result.final_url}: {exc.msg} (pos {exc.pos})",
        )

    return parsed, None, None


def build_non_fetch_result(
    target: CompanyBoardTarget,
    *,
    connector_name: str,
    status: DiscoveryStatus,
    error_details: str,
) -> ConnectorDiscoveryResult:
    """Create a typed ConnectorDiscoveryResult when a company cannot be fetched (unsupported/missing ID)."""
    now = utcnow()
    return ConnectorDiscoveryResult(
        company_id=target.company_id,
        company_name=target.company_name,
        provider=target.ats_provider or "Unknown",
        connector_name=connector_name,
        board_identifier=target.ats_identifier,
        source_scope=target.source_scope,
        source_endpoint=None,
        discovery_status=status,
        is_full_sync=False,
        pagination_complete=False,
        source_coverage=SourceCoverage.NONE,
        raw_jobs=[],
        fetched_count=0,
        http_status=None,
        error_details=error_details,
        duration_ms=0,
        sync_started_at=now,
        sync_completed_at=now,
        pages_fetched=0,
    )


class JobBoardConnector(ABC):
    """Abstract base class for ATS job-board discovery connectors."""

    provider_name: str
    connector_name: str

    @abstractmethod
    async def fetch_jobs(
        self,
        target: CompanyBoardTarget,
        client: AsyncHttpClient,
    ) -> ConnectorDiscoveryResult:
        """Fetch published job postings for the verified target board."""
