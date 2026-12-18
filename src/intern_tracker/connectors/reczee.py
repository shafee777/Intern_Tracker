"""Reczee public TalentHub / open requisitions JSON connector."""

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


def _extract_reczee_locations(item: dict[str, Any]) -> tuple[str | None, str | None, list[str]]:
    locs: list[str] = []
    country: str | None = None
    raw_locs = item.get("locations")
    if isinstance(raw_locs, list):
        for loc in raw_locs:
            if not isinstance(loc, dict):
                continue
            city = str(loc.get("city") or "").strip()
            c_name = str(loc.get("country") or "").strip()
            c_code = str(loc.get("country_code") or "").strip()
            if country is None and (c_name or c_code):
                country = c_name or c_code
            label = ", ".join(p for p in (city, c_name) if p)
            if label and label not in locs:
                locs.append(label)
    return join_unique_locations(*locs), country, locs


def _format_reczee_exp(exp_range: Any) -> str | None:
    if isinstance(exp_range, list) and len(exp_range) >= 2:
        lo, hi = exp_range[0], exp_range[1]
        if isinstance(lo, (int, float)) and isinstance(hi, (int, float)):
            return f"{int(lo)}-{int(hi)} years"
    if isinstance(exp_range, list) and len(exp_range) == 1 and isinstance(exp_range[0], (int, float)):
        return f"{int(exp_range[0])}+ years"
    return None


def _map_reczee_job(
    item: dict[str, Any],
    *,
    company_slug: str,
    target: CompanyBoardTarget,
    source_endpoint: str,
) -> DiscoveredRawJob:
    raw_id = item.get("id")
    job_slug = str(item.get("slug") or "").strip() or None
    external_id = str(raw_id).strip() if raw_id is not None and str(raw_id).strip() else job_slug
    job_url = (
        f"https://jobs.reczee.com/{company_slug}/{job_slug}/apply"
        if job_slug
        else f"https://jobs.reczee.com/{company_slug}"
    )

    dept_obj = item.get("department")
    dept_name = str(dept_obj.get("title") or "").strip() or None if isinstance(dept_obj, dict) else None
    joined_loc, country, loc_list = _extract_reczee_locations(item)

    title = item.get("designation") or item.get("title")
    clean_title = title.strip() if isinstance(title, str) and title.strip() else None

    return DiscoveredRawJob(
        company_id=target.company_id,
        source_provider="Reczee",
        connector_name="reczee_api",
        source_board_identifier=company_slug,
        source_scope=target.source_scope,
        external_job_id=external_id,
        original_title=clean_title,
        original_description=item.get("job_description") if isinstance(item.get("job_description"), str) else None,
        original_location=joined_loc,
        department_raw=dept_name,
        employment_type_raw=item.get("job_type_display") or item.get("job_type"),
        experience_raw=_format_reczee_exp(item.get("experience_range")),
        published_at=item.get("posted_on") if isinstance(item.get("posted_on"), str) else None,
        original_job_url=job_url,
        application_url=job_url,
        source_url=source_endpoint,
        raw_payload=dict(item),
        extraction_metadata={
            "reczee_company_slug": company_slug,
            "reczee_job_slug": job_slug,
            "reczee_country": country,
            "reczee_locations": loc_list,
        },
    )


class ReczeeConnector(JobBoardConnector):
    """Connector for Reczee hosted career boards (app.reczee.com/api/v1)."""

    provider_name = "Reczee"
    connector_name = "reczee_api"

    def __init__(self, *, max_jobs: int = 250) -> None:
        self.max_jobs = max_jobs

    async def fetch_jobs(
        self,
        target: CompanyBoardTarget,
        client: AsyncHttpClient,
    ) -> ConnectorDiscoveryResult:
        company_slug = (target.board_site or target.ats_identifier or "").strip()
        if not company_slug:
            return build_non_fetch_result(
                target,
                connector_name=self.connector_name,
                status=DiscoveryStatus.UNSUPPORTED,
                error_details=f"Missing verified Reczee company_slug for '{target.company_name}'",
            )

        started_at = utcnow()
        t0 = time.monotonic()
        endpoint = f"https://app.reczee.com/api/v1/requisitions/get-open-requisitions?company_slug={company_slug}"

        res = await client.get(endpoint, headers={"Accept": "application/json"})
        data, err_status, err_msg = parse_json_api_response(res)
        if err_status is not None or not isinstance(data, dict):
            return build_discovery_result(
                target,
                connector_name=self.connector_name,
                source_endpoint=endpoint,
                status=err_status or DiscoveryStatus.FAILED,
                raw_jobs=[],
                started_at=started_at,
                duration_ms=int((time.monotonic() - t0) * 1000),
                pages_fetched=0,
                http_status=res.status_code,
                error_details=err_msg or f"Unexpected non-object JSON payload from Reczee {endpoint}",
                source_coverage=SourceCoverage.NONE,
            )

        inner = data.get("data") if isinstance(data, dict) and isinstance(data.get("data"), dict) else data
        reqs = inner.get("requisitions") if isinstance(inner, dict) else None
        if not isinstance(reqs, list) or not reqs:
            return build_discovery_result(
                target,
                connector_name=self.connector_name,
                source_endpoint=endpoint,
                status=DiscoveryStatus.EMPTY_SUCCESS,
                raw_jobs=[],
                started_at=started_at,
                duration_ms=int((time.monotonic() - t0) * 1000),
                pages_fetched=1,
                http_status=res.status_code,
                is_full_sync=not target.india_first,
                pagination_complete=True,
                source_coverage=SourceCoverage.FULL,
            )

        raw_jobs: list[DiscoveredRawJob] = []
        warnings: list[str] = []
        capped = False

        for item in reqs:
            if not isinstance(item, dict):
                continue
            if item.get("open_for_careers_page") is False:
                continue
            joined_loc, country, loc_list = _extract_reczee_locations(item)
            if target.india_first and (loc_list or country) and not is_india_or_remote_india(
                country_code=country,
                locations=loc_list,
                workplace_text=joined_loc,
            ):
                continue
            raw_jobs.append(
                _map_reczee_job(
                    item,
                    company_slug=company_slug,
                    target=target,
                    source_endpoint=endpoint,
                )
            )
            if len(raw_jobs) >= self.max_jobs:
                capped = True
                warnings.append(f"Stopped at configured max_jobs={self.max_jobs} cap")
                break

        status = (
            DiscoveryStatus.PARTIAL
            if capped
            else (DiscoveryStatus.EMPTY_SUCCESS if not raw_jobs else DiscoveryStatus.SUCCESS)
        )
        return build_discovery_result(
            target,
            connector_name=self.connector_name,
            source_endpoint=endpoint,
            status=status,
            raw_jobs=raw_jobs,
            started_at=started_at,
            duration_ms=int((time.monotonic() - t0) * 1000),
            pages_fetched=1,
            http_status=res.status_code,
            error_details=warnings[0] if capped else None,
            warnings=warnings,
            is_full_sync=(not capped and not target.india_first),
            pagination_complete=not capped,
            source_coverage=SourceCoverage.PARTIAL if capped else SourceCoverage.FULL,
        )
