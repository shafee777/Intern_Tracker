"""Ashby public Job Board API connector (/posting-api/job-board/{slug})."""

from __future__ import annotations

import time
from typing import Any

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

DEFAULT_ASHBY_API_BASE = "https://api.ashbyhq.com/posting-api/job-board"


def _extract_ashby_country(item: dict[str, Any]) -> str | None:
    addr = item.get("address")
    if isinstance(addr, dict):
        postal = addr.get("postalAddress")
        if isinstance(postal, dict):
            cc = postal.get("addressCountry")
            if isinstance(cc, str) and cc.strip():
                return cc.strip()
    return None


def _extract_ashby_locations(item: dict[str, Any]) -> tuple[str | None, list[str]]:
    locs: list[str] = []
    primary = item.get("location")
    if isinstance(primary, str) and primary.strip():
        locs.append(primary.strip())
    secondary = item.get("secondaryLocations")
    if isinstance(secondary, list):
        for entry in secondary:
            if isinstance(entry, dict):
                loc_str = entry.get("location")
                if isinstance(loc_str, str) and loc_str.strip():
                    locs.append(loc_str.strip())
            elif isinstance(entry, str) and entry.strip():
                locs.append(entry.strip())
    joined = join_unique_locations(*locs)
    return joined, locs


def _map_ashby_job(
    item: dict[str, Any],
    target: CompanyBoardTarget,
    source_endpoint: str,
) -> DiscoveredRawJob:
    raw_id = item.get("id")
    external_id = str(raw_id).strip() if raw_id is not None and str(raw_id).strip() else None

    joined_loc, all_locs = _extract_ashby_locations(item)
    wp_raw = item.get("workplaceType")
    if not wp_raw and item.get("isRemote") is True:
        wp_raw = "Remote"

    desc = item.get("descriptionHtml") or item.get("descriptionPlain")
    emp_raw = item.get("employmentType")

    return DiscoveredRawJob(
        company_id=target.company_id,
        source_provider="Ashby",
        connector_name="ashby_api",
        source_board_identifier=target.ats_identifier,
        source_scope=target.source_scope,
        external_job_id=external_id,
        original_title=item.get("title") if isinstance(item.get("title"), str) else None,
        original_description=desc if isinstance(desc, str) else None,
        original_location=joined_loc,
        department=item.get("department") if isinstance(item.get("department"), str) else None,
        team=item.get("team") if isinstance(item.get("team"), str) else None,
        category=item.get("department") if isinstance(item.get("department"), str) else None,
        employment_type_raw=str(emp_raw).strip() if emp_raw else None,
        workplace_raw=str(wp_raw).strip() if wp_raw else None,
        published_at=item.get("publishedAt"),
        original_job_url=item.get("jobUrl") if isinstance(item.get("jobUrl"), str) else None,
        application_url=(
            item.get("applyUrl")
            if isinstance(item.get("applyUrl"), str)
            else (item.get("jobUrl") if isinstance(item.get("jobUrl"), str) else None)
        ),
        source_url=source_endpoint,
        raw_payload=dict(item),
        extraction_metadata={
            "ashby_is_remote": item.get("isRemote"),
            "ashby_country": _extract_ashby_country(item),
            "ashby_locations": all_locs,
        },
    )


class AshbyConnector(JobBoardConnector):
    """Connector for Ashby's public Job Board Posting API."""

    provider_name = "Ashby"
    connector_name = "ashby_api"

    def __init__(
        self,
        *,
        base_url: str = DEFAULT_ASHBY_API_BASE,
        max_jobs: int = 250,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.max_jobs = max_jobs

    async def fetch_jobs(
        self,
        target: CompanyBoardTarget,
        client: AsyncHttpClient,
    ) -> ConnectorDiscoveryResult:
        slug = (target.ats_identifier or "").strip()
        if not slug:
            return build_non_fetch_result(
                target,
                connector_name=self.connector_name,
                status=DiscoveryStatus.FAILED,
                error_details=f"Missing verified Ashby board slug for '{target.company_name}'",
            )

        started_at = utcnow()
        t0 = time.monotonic()
        endpoint = f"{self.base_url}/{slug}?includeCompensation=true"

        res = await client.get(endpoint, headers={"Accept": "application/json"})
        parsed, err_status, err_msg = parse_json_api_response(res)
        if err_status is not None:
            return build_discovery_result(
                target,
                connector_name=self.connector_name,
                source_endpoint=endpoint,
                status=err_status,
                raw_jobs=[],
                started_at=started_at,
                duration_ms=int((time.monotonic() - t0) * 1000),
                pages_fetched=0,
                http_status=res.status_code,
                error_details=err_msg,
                source_coverage=SourceCoverage.NONE,
            )

        if not isinstance(parsed, dict) or not isinstance(parsed.get("jobs"), list):
            return build_discovery_result(
                target,
                connector_name=self.connector_name,
                source_endpoint=endpoint,
                status=DiscoveryStatus.FAILED,
                raw_jobs=[],
                started_at=started_at,
                duration_ms=int((time.monotonic() - t0) * 1000),
                pages_fetched=1,
                http_status=res.status_code,
                error_details="Unexpected Ashby JSON structure: expected object with 'jobs' list",
                source_coverage=SourceCoverage.NONE,
            )

        raw_list = parsed["jobs"]
        accumulated: list[DiscoveredRawJob] = []
        warnings: list[str] = []
        truncated = False

        for item in raw_list:
            if not isinstance(item, dict):
                warnings.append("Skipped malformed non-object Ashby job record")
                continue
            if item.get("isListed") is False:
                continue

            _, loc_list = _extract_ashby_locations(item)
            country_code = _extract_ashby_country(item)
            if target.india_first and not is_india_or_remote_india(
                country_code=country_code,
                locations=loc_list,
                workplace_text=str(item.get("workplaceType") or ""),
            ):
                continue

            if len(accumulated) >= self.max_jobs:
                truncated = True
                warnings.append(f"Stopped at configured max_jobs={self.max_jobs} cap")
                break

            accumulated.append(_map_ashby_job(item, target, endpoint))

        if truncated:
            return build_discovery_result(
                target,
                connector_name=self.connector_name,
                source_endpoint=endpoint,
                status=DiscoveryStatus.PARTIAL,
                raw_jobs=accumulated,
                started_at=started_at,
                duration_ms=int((time.monotonic() - t0) * 1000),
                pages_fetched=1,
                http_status=res.status_code,
                error_details=f"Truncated Ashby results at max_jobs={self.max_jobs}",
                warnings=warnings,
                is_full_sync=False,
                pagination_complete=False,
                source_coverage=SourceCoverage.PARTIAL,
            )

        return build_discovery_result(
            target,
            connector_name=self.connector_name,
            source_endpoint=endpoint,
            status=DiscoveryStatus.SUCCESS if accumulated else DiscoveryStatus.EMPTY_SUCCESS,
            raw_jobs=accumulated,
            started_at=started_at,
            duration_ms=int((time.monotonic() - t0) * 1000),
            pages_fetched=1,
            http_status=res.status_code,
            warnings=warnings,
            is_full_sync=True,
            pagination_complete=True,
            source_coverage=SourceCoverage.FULL,
        )
