"""Lever public Postings API connector."""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any

from intern_tracker.connectors.base import (
    JobBoardConnector,
    build_non_fetch_result,
    parse_json_api_response,
    utcnow,
)
from intern_tracker.connectors.schemas import (
    CompanyBoardTarget,
    ConnectorDiscoveryResult,
    DiscoveredRawJob,
    DiscoveryStatus,
    SourceCoverage,
)
from intern_tracker.http import AsyncHttpClient
from intern_tracker.logging_config import get_logger

logger = get_logger("connectors.lever")

DEFAULT_LEVER_API_BASE = "https://api.lever.co/v0"


def _combine_lever_description(item: dict[str, Any]) -> str | None:
    parts: list[str] = []
    desc = item.get("description")
    if isinstance(desc, str) and desc.strip():
        parts.append(desc.strip())

    lists = item.get("lists")
    if isinstance(lists, list):
        for section in lists:
            if not isinstance(section, dict):
                continue
            heading = str(section.get("text") or "").strip()
            content = str(section.get("content") or "").strip()
            if heading or content:
                parts.append(f"<h3>{heading}</h3>\n{content}".strip())

    additional = item.get("additional")
    if isinstance(additional, str) and additional.strip():
        parts.append(additional.strip())

    if parts:
        return "\n".join(parts)

    plain = item.get("descriptionPlain")
    if isinstance(plain, str) and plain.strip():
        return plain.strip()
    return None


def _parse_lever_created_at(raw_ts: Any) -> datetime | None:
    if isinstance(raw_ts, (int, float)) and raw_ts > 0:
        seconds = raw_ts / 1000.0 if raw_ts > 1e11 else float(raw_ts)
        return datetime.fromtimestamp(seconds, tz=timezone.utc)
    if isinstance(raw_ts, str) and raw_ts.strip():
        try:
            return datetime.fromisoformat(raw_ts.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    return None


def _map_lever_job(
    item: dict[str, Any],
    target: CompanyBoardTarget,
    source_endpoint: str,
) -> DiscoveredRawJob:
    raw_id = item.get("id")
    external_id = str(raw_id).strip() if raw_id is not None and str(raw_id).strip() else None

    cats = item.get("categories") if isinstance(item.get("categories"), dict) else {}
    raw_loc = cats.get("location")
    if isinstance(raw_loc, str) and raw_loc.strip():
        location = raw_loc.strip()
    elif isinstance(cats.get("allLocations"), list):
        locs = [str(x).strip() for x in cats["allLocations"] if isinstance(x, str) and x.strip()]
        location = ", ".join(locs) if locs else None
    else:
        location = None

    commitment = cats.get("commitment")
    employment_raw = (
        str(commitment).strip() if isinstance(commitment, str) and commitment.strip() else None
    )

    wp = item.get("workplaceType")
    workplace_raw = (
        str(wp).strip()
        if isinstance(wp, str) and wp.strip() and wp.strip().lower() != "unspecified"
        else None
    )

    hosted_url = item.get("hostedUrl")
    apply_url = item.get("applyUrl")
    job_url = str(hosted_url).strip() if isinstance(hosted_url, str) and hosted_url.strip() else None
    app_url = str(apply_url).strip() if isinstance(apply_url, str) and apply_url.strip() else job_url

    return DiscoveredRawJob(
        company_id=target.company_id,
        source_provider="Lever",
        connector_name="lever_api",
        source_board_identifier=target.ats_identifier,
        source_scope=target.source_scope,
        external_job_id=external_id,
        original_title=item.get("text") if isinstance(item.get("text"), str) else None,
        original_description=_combine_lever_description(item),
        original_location=location,
        department=(
            str(cats.get("department")).strip()
            if isinstance(cats.get("department"), str) and str(cats.get("department")).strip()
            else None
        ),
        team=(
            str(cats.get("team")).strip()
            if isinstance(cats.get("team"), str) and str(cats.get("team")).strip()
            else None
        ),
        category=(
            str(cats.get("department") or cats.get("team") or "").strip() or None
        ),
        employment_type_raw=employment_raw,
        workplace_raw=workplace_raw,
        published_at=_parse_lever_created_at(item.get("createdAt")),
        original_job_url=job_url,
        application_url=app_url,
        source_url=source_endpoint,
        raw_payload=dict(item),
        extraction_metadata={
            "lever_workplace_type": item.get("workplaceType"),
            "lever_country": item.get("country"),
            "categories": dict(cats),
        },
    )


class LeverConnector(JobBoardConnector):
    """Connector for Lever's public Postings API (/v0/postings/{company}?mode=json)."""

    provider_name = "Lever"
    connector_name = "lever_api"

    def __init__(
        self,
        *,
        base_url: str = DEFAULT_LEVER_API_BASE,
        page_size: int = 100,
        max_pages: int = 50,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.page_size = page_size
        self.max_pages = max_pages

    def _build_page_url(self, board_slug: str, skip: int) -> str:
        base = f"{self.base_url}/postings/{board_slug}?mode=json"
        if skip == 0 and self.page_size == 100:
            return base
        return f"{base}&skip={skip}&limit={self.page_size}"

    async def fetch_jobs(
        self,
        target: CompanyBoardTarget,
        client: AsyncHttpClient,
    ) -> ConnectorDiscoveryResult:
        board_slug = (target.ats_identifier or "").strip()
        if not board_slug:
            return build_non_fetch_result(
                target,
                connector_name=self.connector_name,
                status=DiscoveryStatus.FAILED,
                error_details=f"Missing verified Lever board slug for '{target.company_name}'",
            )

        started_at = utcnow()
        t0 = time.monotonic()
        primary_endpoint = self._build_page_url(board_slug, 0)
        accumulated: list[DiscoveredRawJob] = []
        warnings: list[str] = []
        pages_fetched = 0
        last_http_status: int | None = None
        prev_page_ids: set[str] | None = None

        skip = 0
        page_num = 1
        while page_num <= self.max_pages:
            page_url = self._build_page_url(board_slug, skip)
            res = await client.get(page_url, headers={"Accept": "application/json"})
            last_http_status = res.status_code

            parsed, err_status, err_msg = parse_json_api_response(res)
            if err_status is not None:
                if page_num == 1:
                    return ConnectorDiscoveryResult(
                        company_id=target.company_id,
                        company_name=target.company_name,
                        provider=self.provider_name,
                        connector_name=self.connector_name,
                        board_identifier=board_slug,
                        source_scope=target.source_scope,
                        source_endpoint=primary_endpoint,
                        discovery_status=err_status,
                        is_full_sync=False,
                        pagination_complete=False,
                        source_coverage=SourceCoverage.NONE,
                        raw_jobs=[],
                        fetched_count=0,
                        http_status=last_http_status,
                        error_details=err_msg,
                        duration_ms=int((time.monotonic() - t0) * 1000),
                        sync_started_at=started_at,
                        sync_completed_at=utcnow(),
                        pages_fetched=pages_fetched,
                    )
                return ConnectorDiscoveryResult(
                    company_id=target.company_id,
                    company_name=target.company_name,
                    provider=self.provider_name,
                    connector_name=self.connector_name,
                    board_identifier=board_slug,
                    source_scope=target.source_scope,
                    source_endpoint=primary_endpoint,
                    discovery_status=DiscoveryStatus.PARTIAL,
                    is_full_sync=False,
                    pagination_complete=False,
                    source_coverage=SourceCoverage.PARTIAL,
                    raw_jobs=accumulated,
                    fetched_count=len(accumulated),
                    http_status=last_http_status,
                    error_details=f"Pagination interrupted at offset {skip}: {err_msg}",
                    duration_ms=int((time.monotonic() - t0) * 1000),
                    sync_started_at=started_at,
                    sync_completed_at=utcnow(),
                    pages_fetched=pages_fetched,
                    warnings=warnings,
                )

            if not isinstance(parsed, list):
                api_err = parsed.get("error") if isinstance(parsed, dict) else None
                msg = (
                    f"Lever API error payload at offset {skip}: {api_err}"
                    if api_err
                    else f"Unexpected Lever JSON structure at offset {skip}: expected list of postings"
                )
                if page_num == 1:
                    return ConnectorDiscoveryResult(
                        company_id=target.company_id,
                        company_name=target.company_name,
                        provider=self.provider_name,
                        connector_name=self.connector_name,
                        board_identifier=board_slug,
                        source_scope=target.source_scope,
                        source_endpoint=primary_endpoint,
                        discovery_status=DiscoveryStatus.FAILED,
                        is_full_sync=False,
                        pagination_complete=False,
                        source_coverage=SourceCoverage.NONE,
                        raw_jobs=[],
                        fetched_count=0,
                        http_status=last_http_status,
                        error_details=msg,
                        duration_ms=int((time.monotonic() - t0) * 1000),
                        sync_started_at=started_at,
                        sync_completed_at=utcnow(),
                        pages_fetched=pages_fetched,
                    )
                return ConnectorDiscoveryResult(
                    company_id=target.company_id,
                    company_name=target.company_name,
                    provider=self.provider_name,
                    connector_name=self.connector_name,
                    board_identifier=board_slug,
                    source_scope=target.source_scope,
                    source_endpoint=primary_endpoint,
                    discovery_status=DiscoveryStatus.PARTIAL,
                    is_full_sync=False,
                    pagination_complete=False,
                    source_coverage=SourceCoverage.PARTIAL,
                    raw_jobs=accumulated,
                    fetched_count=len(accumulated),
                    http_status=last_http_status,
                    error_details=msg,
                    duration_ms=int((time.monotonic() - t0) * 1000),
                    sync_started_at=started_at,
                    sync_completed_at=utcnow(),
                    pages_fetched=pages_fetched,
                    warnings=warnings,
                )

            pages_fetched += 1
            current_ids: set[str] = set()
            for raw_item in parsed:
                if not isinstance(raw_item, dict):
                    warnings.append(f"Skipped non-object posting item at offset {skip}")
                    continue
                mapped = _map_lever_job(raw_item, target, page_url)
                accumulated.append(mapped)
                if mapped.external_job_id:
                    current_ids.add(mapped.external_job_id)

            if page_num > 1 and current_ids and prev_page_ids is not None and current_ids == prev_page_ids:
                warnings.append(f"Offset {skip} repeated previous page IDs; stopping pagination safely")
                return ConnectorDiscoveryResult(
                    company_id=target.company_id,
                    company_name=target.company_name,
                    provider=self.provider_name,
                    connector_name=self.connector_name,
                    board_identifier=board_slug,
                    source_scope=target.source_scope,
                    source_endpoint=primary_endpoint,
                    discovery_status=DiscoveryStatus.PARTIAL,
                    is_full_sync=False,
                    pagination_complete=False,
                    source_coverage=SourceCoverage.PARTIAL,
                    raw_jobs=accumulated,
                    fetched_count=len(accumulated),
                    http_status=last_http_status,
                    error_details=f"Pagination stalled at offset {skip} with duplicate page payload",
                    duration_ms=int((time.monotonic() - t0) * 1000),
                    sync_started_at=started_at,
                    sync_completed_at=utcnow(),
                    pages_fetched=pages_fetched,
                    warnings=warnings,
                )
            prev_page_ids = current_ids

            if len(parsed) < self.page_size:
                status = DiscoveryStatus.SUCCESS if accumulated else DiscoveryStatus.EMPTY_SUCCESS
                return ConnectorDiscoveryResult(
                    company_id=target.company_id,
                    company_name=target.company_name,
                    provider=self.provider_name,
                    connector_name=self.connector_name,
                    board_identifier=board_slug,
                    source_scope=target.source_scope,
                    source_endpoint=primary_endpoint,
                    discovery_status=status,
                    is_full_sync=True,
                    pagination_complete=True,
                    source_coverage=SourceCoverage.FULL,
                    raw_jobs=accumulated,
                    fetched_count=len(accumulated),
                    http_status=last_http_status,
                    error_details=None,
                    duration_ms=int((time.monotonic() - t0) * 1000),
                    sync_started_at=started_at,
                    sync_completed_at=utcnow(),
                    pages_fetched=pages_fetched,
                    warnings=warnings,
                )

            skip += len(parsed)
            page_num += 1

        return ConnectorDiscoveryResult(
            company_id=target.company_id,
            company_name=target.company_name,
            provider=self.provider_name,
            connector_name=self.connector_name,
            board_identifier=board_slug,
            source_scope=target.source_scope,
            source_endpoint=primary_endpoint,
            discovery_status=DiscoveryStatus.PARTIAL,
            is_full_sync=False,
            pagination_complete=False,
            source_coverage=SourceCoverage.PARTIAL,
            raw_jobs=accumulated,
            fetched_count=len(accumulated),
            http_status=last_http_status,
            error_details=f"Reached max_pages={self.max_pages} safety limit before pagination finished",
            duration_ms=int((time.monotonic() - t0) * 1000),
            sync_started_at=started_at,
            sync_completed_at=utcnow(),
            pages_fetched=pages_fetched,
            warnings=warnings,
        )
