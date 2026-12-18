"""Zoho Recruit public portal JSON API connector (/recruit/v2/public/Job_Openings)."""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote

from intern_tracker.connectors.base import (
    JobBoardConnector,
    build_discovery_result,
    build_non_fetch_result,
    is_india_or_remote_india,
    join_unique_locations,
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


def _parse_zoho_date(raw: Any) -> str | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    for fmt in ("%m/%d/%Y", "%Y-%m-%d", "%d/%m/%Y"):
        try:
            dt = datetime.strptime(text, fmt).replace(tzinfo=timezone.utc)
            return dt.isoformat()
        except ValueError:
            continue
    return text


def _extract_zoho_locations(item: dict[str, Any]) -> tuple[str | None, str | None, list[str]]:
    parts = [
        str(item.get(k)).strip()
        for k in ("City", "State", "Country")
        if isinstance(item.get(k), str) and str(item.get(k)).strip()
    ]
    country = str(item.get("Country")).strip() if isinstance(item.get("Country"), str) and item["Country"].strip() else None
    joined = join_unique_locations(", ".join(parts)) if parts else None
    return joined, country, ([joined] if joined else [])


def _map_zoho_job(
    item: dict[str, Any],
    *,
    host: str,
    pagename: str,
    target: CompanyBoardTarget,
    source_endpoint: str,
) -> DiscoveredRawJob:
    raw_id = item.get("id")
    external_id = str(raw_id).strip() if raw_id is not None and str(raw_id).strip() else None
    title = item.get("Posting_Title") or item.get("Job_Opening_Name")
    joined_loc, _, _ = _extract_zoho_locations(item)

    raw_url = item.get("$url") or item.get("url")
    if isinstance(raw_url, str) and raw_url.strip():
        job_url = raw_url.strip()
    elif external_id:
        job_url = f"https://{host}/jobs/{pagename}/{external_id}"
    else:
        job_url = f"https://{host}/jobs/{pagename}"

    dept = item.get("Department_Name") or item.get("Industry")
    if isinstance(dept, dict):
        dept = dept.get("name")

    remote_flag = item.get("Remote_Job")
    workplace_raw = "Remote" if remote_flag is True else None

    return DiscoveredRawJob(
        company_id=target.company_id,
        source_provider="Zoho Recruit",
        connector_name="zoho_recruit_api",
        source_board_identifier=target.ats_identifier or host,
        source_scope=target.source_scope,
        external_job_id=external_id,
        original_title=str(title).strip() if isinstance(title, str) and title.strip() else None,
        original_description=item.get("Job_Description") if isinstance(item.get("Job_Description"), str) else None,
        original_location=joined_loc,
        department=str(dept).strip() if isinstance(dept, str) and dept.strip() else None,
        category=str(dept).strip() if isinstance(dept, str) and dept.strip() else None,
        employment_type_raw=str(item.get("Job_Type")).strip() if isinstance(item.get("Job_Type"), str) else None,
        experience_raw=str(item.get("Work_Experience")).strip() if isinstance(item.get("Work_Experience"), str) else None,
        workplace_raw=workplace_raw,
        published_at=_parse_zoho_date(item.get("Date_Opened")),
        original_job_url=job_url,
        application_url=job_url,
        source_url=source_endpoint,
        raw_payload=dict(item),
        extraction_metadata={
            "zoho_host": host,
            "zoho_pagename": pagename,
            "zoho_country": item.get("Country"),
        },
    )


class ZohoRecruitConnector(JobBoardConnector):
    """Connector for Zoho Recruit public careers REST JSON endpoint."""

    provider_name = "Zoho Recruit"
    connector_name = "zoho_recruit_api"

    def __init__(self, *, max_jobs: int = 250) -> None:
        self.max_jobs = max_jobs

    async def fetch_jobs(
        self,
        target: CompanyBoardTarget,
        client: AsyncHttpClient,
    ) -> ConnectorDiscoveryResult:
        host = (target.board_host or "").strip()
        pagename = (target.board_site or "Careers").strip()
        if not host:
            return build_non_fetch_result(
                target,
                connector_name=self.connector_name,
                status=DiscoveryStatus.UNSUPPORTED,
                error_details=(
                    f"Missing verified Zoho Recruit portal host for '{target.company_name}' "
                    "(refusing to guess Zoho subdomain)"
                ),
            )

        started_at = utcnow()
        t0 = time.monotonic()
        endpoint = f"https://{host}/recruit/v2/public/Job_Openings?pagename={quote(pagename, safe='-_')}"

        res = await client.get(endpoint, headers={"Accept": "application/json"})
        duration_ms = int((time.monotonic() - t0) * 1000)
        parsed, err_status, err_msg = parse_json_api_response(res)
        if err_status is not None:
            return build_discovery_result(
                target,
                connector_name=self.connector_name,
                source_endpoint=endpoint,
                status=err_status,
                raw_jobs=[],
                started_at=started_at,
                duration_ms=duration_ms,
                pages_fetched=0,
                http_status=res.status_code,
                error_details=err_msg,
                source_coverage=SourceCoverage.NONE,
            )

        if not isinstance(parsed, dict):
            return build_discovery_result(
                target,
                connector_name=self.connector_name,
                source_endpoint=endpoint,
                status=DiscoveryStatus.FAILED,
                raw_jobs=[],
                started_at=started_at,
                duration_ms=duration_ms,
                pages_fetched=0,
                http_status=res.status_code,
                error_details="Unexpected Zoho Recruit JSON payload type",
                source_coverage=SourceCoverage.NONE,
            )

        if str(parsed.get("status", "")).lower() == "error":
            return build_discovery_result(
                target,
                connector_name=self.connector_name,
                source_endpoint=endpoint,
                status=DiscoveryStatus.FAILED,
                raw_jobs=[],
                started_at=started_at,
                duration_ms=duration_ms,
                pages_fetched=0,
                http_status=res.status_code,
                error_details=f"Zoho Recruit error: {parsed.get('code') or parsed.get('message')}",
                source_coverage=SourceCoverage.NONE,
            )

        items = parsed.get("data")
        if not isinstance(items, list):
            return build_discovery_result(
                target,
                connector_name=self.connector_name,
                source_endpoint=endpoint,
                status=DiscoveryStatus.EMPTY_SUCCESS if parsed.get("code") == "NO_DATA" else DiscoveryStatus.FAILED,
                raw_jobs=[],
                started_at=started_at,
                duration_ms=duration_ms,
                pages_fetched=1,
                http_status=res.status_code,
                error_details=None if parsed.get("code") == "NO_DATA" else "Missing 'data' list in Zoho Recruit response",
                is_full_sync=(parsed.get("code") == "NO_DATA" and not target.india_first),
                pagination_complete=(parsed.get("code") == "NO_DATA"),
                source_coverage=SourceCoverage.FULL if parsed.get("code") == "NO_DATA" else SourceCoverage.NONE,
            )

        raw_jobs: list[DiscoveredRawJob] = []
        warnings: list[str] = []
        capped = False

        for item in items:
            if not isinstance(item, dict):
                warnings.append("Skipped malformed non-object Zoho Recruit job item")
                continue
            if item.get("Publish") is False:
                continue
            if len(raw_jobs) >= self.max_jobs:
                capped = True
                warnings.append(f"Stopped at configured max_jobs={self.max_jobs} cap")
                break
            joined_loc, country, loc_list = _extract_zoho_locations(item)
            workplace_txt = "Remote" if item.get("Remote_Job") is True else joined_loc
            if target.india_first and (loc_list or country) and not is_india_or_remote_india(
                country_code=country,
                locations=loc_list,
                workplace_text=workplace_txt,
            ):
                continue
            raw_jobs.append(
                _map_zoho_job(
                    item,
                    host=host,
                    pagename=pagename,
                    target=target,
                    source_endpoint=endpoint,
                )
            )

        if capped:
            status = DiscoveryStatus.PARTIAL
            coverage = SourceCoverage.PARTIAL
            pagination_complete = False
        elif not raw_jobs:
            status = DiscoveryStatus.EMPTY_SUCCESS
            coverage = SourceCoverage.FULL
            pagination_complete = True
        else:
            status = DiscoveryStatus.SUCCESS
            coverage = SourceCoverage.FULL
            pagination_complete = True

        return build_discovery_result(
            target,
            connector_name=self.connector_name,
            source_endpoint=endpoint,
            status=status,
            raw_jobs=raw_jobs,
            started_at=started_at,
            duration_ms=duration_ms,
            pages_fetched=1,
            http_status=res.status_code,
            error_details=warnings[0] if capped else None,
            warnings=warnings,
            is_full_sync=(not capped and not target.india_first),
            pagination_complete=pagination_complete,
            source_coverage=coverage,
        )
