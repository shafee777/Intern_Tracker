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
    DiscoveryStatus,
    SourceCoverage,
)
from intern_tracker.http import AsyncHttpClient, FetchResult

_HTML_SNIPPET_RX = re.compile(r"^\s*(?:<!doctype\s+html|<html\b|<head\b|<body\b)", re.I)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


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
        return (
            None,
            DiscoveryStatus.FAILED,
            f"Expected JSON API response from {fetch_result.final_url}, received HTML error/landing page",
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
