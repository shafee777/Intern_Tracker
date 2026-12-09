"""Greenhouse public Job Board API connector."""

from __future__ import annotations

import html
import time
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

logger = get_logger("connectors.greenhouse")

DEFAULT_GREENHOUSE_API_BASE = "https://boards-api.greenhouse.io/v1"


def _extract_greenhouse_metadata_value(
    metadata_list: Any,
    target_names: set[str],
) -> str | None:
    if not isinstance(metadata_list, list):
        return None
    for entry in metadata_list:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("name") or "").strip().lower()
        val = entry.get("value")
        if name in target_names and isinstance(val, str) and val.strip():
            return val.strip()
    return None


def _map_greenhouse_job(
    item: dict[str, Any],
    target: CompanyBoardTarget,
    source_endpoint: str,
) -> DiscoveredRawJob:
    raw_id = item.get("id")
    external_id = str(raw_id).strip() if raw_id is not None and str(raw_id).strip() else None

    loc_obj = item.get("location")
    location_name = (
        str(loc_obj.get("name")).strip()
        if isinstance(loc_obj, dict) and loc_obj.get("name")
        else None
    )

    depts = [
        str(d.get("name")).strip()
        for d in (item.get("departments") or [])
        if isinstance(d, dict) and d.get("name")
    ]
    offices = [
        str(o.get("name")).strip()
        for o in (item.get("offices") or [])
        if isinstance(o, dict) and o.get("name")
    ]

    raw_content = item.get("content")
    description = html.unescape(raw_content) if isinstance(raw_content, str) else None

    meta_list = item.get("metadata")
    employment_raw = _extract_greenhouse_metadata_value(
        meta_list, {"employment type", "job type", "commitment"}
    )
    workplace_raw = _extract_greenhouse_metadata_value(
        meta_list, {"workplace type", "workplace", "work location type", "remote type"}
    )

    abs_url = item.get("absolute_url")
    job_url = str(abs_url).strip() if isinstance(abs_url, str) and abs_url.strip() else None

    return DiscoveredRawJob(
        company_id=target.company_id,
        source_provider="Greenhouse",
        connector_name="greenhouse_api",
        source_board_identifier=target.ats_identifier,
        source_scope=target.source_scope,
        external_job_id=external_id,
        original_title=item.get("title") if isinstance(item.get("title"), str) else None,
        original_description=description,
        original_location=location_name,
        department=", ".join(depts) if depts else None,
        team=offices[0] if len(offices) == 1 else (", ".join(offices) if offices else None),
        category=depts[0] if depts else None,
        employment_type_raw=employment_raw,
        workplace_raw=workplace_raw,
        published_at=item.get("updated_at") or item.get("first_published"),
        original_job_url=job_url,
        application_url=job_url,
        source_url=source_endpoint,
        raw_payload=dict(item),
        extraction_metadata={
            "internal_job_id": item.get("internal_job_id"),
            "requisition_id": item.get("requisition_id"),
            "departments": depts,
            "offices": offices,
            "greenhouse_metadata": meta_list if isinstance(meta_list, list) else [],
        },
    )


class GreenhouseConnector(JobBoardConnector):
    """Connector for Greenhouse's public Job Board API (/v1/boards/{board}/jobs)."""

    provider_name = "Greenhouse"
    connector_name = "greenhouse_api"

    def __init__(
        self,
        *,
        base_url: str = DEFAULT_GREENHOUSE_API_BASE,
        per_page: int | None = None,
        max_pages: int = 50,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.per_page = per_page
        self.max_pages = max_pages

    def _build_page_url(self, board_token: str, page: int) -> str:
        base = f"{self.base_url}/boards/{board_token}/jobs?content=true"
        if self.per_page is not None:
            return f"{base}&per_page={self.per_page}&page={page}"
        if page > 1:
            return f"{base}&page={page}"
        return base

    async def fetch_jobs(
        self,
        target: CompanyBoardTarget,
        client: AsyncHttpClient,
    ) -> ConnectorDiscoveryResult:
        board_token = (target.ats_identifier or "").strip()
        if not board_token:
            return build_non_fetch_result(
                target,
                connector_name=self.connector_name,
                status=DiscoveryStatus.FAILED,
                error_details=f"Missing verified Greenhouse board identifier for '{target.company_name}'",
            )

        started_at = utcnow()
        t0 = time.monotonic()
        primary_endpoint = self._build_page_url(board_token, 1)
        accumulated: list[DiscoveredRawJob] = []
        warnings: list[str] = []
        pages_fetched = 0
        last_http_status: int | None = None
        prev_page_ids: set[str] | None = None

        page = 1
        while page <= self.max_pages:
            page_url = self._build_page_url(board_token, page)
            res = await client.get(page_url, headers={"Accept": "application/json"})
            last_http_status = res.status_code

            parsed, err_status, err_msg = parse_json_api_response(res)
            if err_status is not None:
                if page == 1:
                    return ConnectorDiscoveryResult(
                        company_id=target.company_id,
                        company_name=target.company_name,
                        provider=self.provider_name,
                        connector_name=self.connector_name,
                        board_identifier=board_token,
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
                    board_identifier=board_token,
                    source_scope=target.source_scope,
                    source_endpoint=primary_endpoint,
                    discovery_status=DiscoveryStatus.PARTIAL,
                    is_full_sync=False,
                    pagination_complete=False,
                    source_coverage=SourceCoverage.PARTIAL,
                    raw_jobs=accumulated,
                    fetched_count=len(accumulated),
                    http_status=last_http_status,
                    error_details=f"Pagination interrupted on page {page}: {err_msg}",
                    duration_ms=int((time.monotonic() - t0) * 1000),
                    sync_started_at=started_at,
                    sync_completed_at=utcnow(),
                    pages_fetched=pages_fetched,
                    warnings=warnings,
                )

            if not isinstance(parsed, dict) or not isinstance(parsed.get("jobs"), list):
                msg = f"Unexpected Greenhouse JSON structure on page {page}: expected object with 'jobs' list"
                if page == 1:
                    return ConnectorDiscoveryResult(
                        company_id=target.company_id,
                        company_name=target.company_name,
                        provider=self.provider_name,
                        connector_name=self.connector_name,
                        board_identifier=board_token,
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
                    board_identifier=board_token,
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
            page_items = parsed["jobs"]
            current_ids: set[str] = set()
            for raw_item in page_items:
                if not isinstance(raw_item, dict):
                    warnings.append(f"Skipped non-object job item on page {page}")
                    continue
                mapped = _map_greenhouse_job(raw_item, target, page_url)
                accumulated.append(mapped)
                if mapped.external_job_id:
                    current_ids.add(mapped.external_job_id)

            if page > 1 and current_ids and prev_page_ids is not None and current_ids == prev_page_ids:
                warnings.append(f"Page {page} repeated previous page job IDs; stopping pagination safely")
                return ConnectorDiscoveryResult(
                    company_id=target.company_id,
                    company_name=target.company_name,
                    provider=self.provider_name,
                    connector_name=self.connector_name,
                    board_identifier=board_token,
                    source_scope=target.source_scope,
                    source_endpoint=primary_endpoint,
                    discovery_status=DiscoveryStatus.PARTIAL,
                    is_full_sync=False,
                    pagination_complete=False,
                    source_coverage=SourceCoverage.PARTIAL,
                    raw_jobs=accumulated,
                    fetched_count=len(accumulated),
                    http_status=last_http_status,
                    error_details=f"Pagination stalled on page {page} with duplicate page payload",
                    duration_ms=int((time.monotonic() - t0) * 1000),
                    sync_started_at=started_at,
                    sync_completed_at=utcnow(),
                    pages_fetched=pages_fetched,
                    warnings=warnings,
                )
            prev_page_ids = current_ids

            meta = parsed.get("meta") if isinstance(parsed.get("meta"), dict) else {}
            total = meta.get("total") if isinstance(meta.get("total"), int) else None
            next_page_meta = meta.get("next_page") if isinstance(meta.get("next_page"), int) else None

            should_continue = False
            next_page = page + 1
            if next_page_meta is not None and next_page_meta > page:
                next_page = next_page_meta
                should_continue = True
            elif total is not None and len(accumulated) < total and len(page_items) > 0:
                should_continue = True
            elif (
                self.per_page is not None
                and len(page_items) >= self.per_page
                and (total is None or len(accumulated) < total)
            ):
                should_continue = True

            if not should_continue:
                status = DiscoveryStatus.SUCCESS if accumulated else DiscoveryStatus.EMPTY_SUCCESS
                return ConnectorDiscoveryResult(
                    company_id=target.company_id,
                    company_name=target.company_name,
                    provider=self.provider_name,
                    connector_name=self.connector_name,
                    board_identifier=board_token,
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

            page = next_page

        return ConnectorDiscoveryResult(
            company_id=target.company_id,
            company_name=target.company_name,
            provider=self.provider_name,
            connector_name=self.connector_name,
            board_identifier=board_token,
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
