"""Keka Careers public JSON API connector (/careers/api/jobs/default/active)."""

from __future__ import annotations

import html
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


def _extract_keka_locations(item: dict[str, Any]) -> tuple[str | None, str | None, list[str]]:
    locs: list[str] = []
    country_code: str | None = None
    raw_locs = item.get("jobLocations")
    if isinstance(raw_locs, list):
        for loc in raw_locs:
            if not isinstance(loc, dict):
                continue
            parts = []
            for k in ("city", "name", "state", "countryName"):
                val = loc.get(k)
                if isinstance(val, str) and val.strip() and val.strip() not in parts:
                    parts.append(val.strip())
            if parts:
                locs.append(", ".join(parts))
            cc = loc.get("countryCode")
            if country_code is None and isinstance(cc, str) and cc.strip():
                country_code = cc.strip()
    return join_unique_locations(*locs), country_code, locs


def _map_keka_job(
    item: dict[str, Any],
    *,
    host: str,
    target: CompanyBoardTarget,
    source_endpoint: str,
) -> DiscoveredRawJob:
    raw_id = item.get("id")
    external_id = str(raw_id).strip() if raw_id is not None and str(raw_id).strip() else None

    raw_title = item.get("title")
    clean_title = html.unescape(raw_title).strip() if isinstance(raw_title, str) and raw_title.strip() else None

    desc = item.get("description") or item.get("excerpt")
    joined_loc, country_code, loc_list = _extract_keka_locations(item)

    job_url = f"https://{host}/careers/jobdetails/{external_id}" if external_id else target.careers_url
    exp_raw = item.get("experience")
    dept = item.get("departmentName")

    return DiscoveredRawJob(
        company_id=target.company_id,
        source_provider="Keka",
        connector_name="keka_careers_api",
        source_board_identifier=target.ats_identifier or host,
        source_scope=target.source_scope,
        external_job_id=external_id,
        original_title=clean_title,
        original_description=desc if isinstance(desc, str) else None,
        original_location=joined_loc,
        department=dept.strip() if isinstance(dept, str) and dept.strip() else None,
        category=dept.strip() if isinstance(dept, str) and dept.strip() else None,
        experience_raw=str(exp_raw).strip() if isinstance(exp_raw, str) and exp_raw.strip() else None,
        published_at=item.get("publishedOn"),
        original_job_url=job_url,
        application_url=job_url,
        source_url=source_endpoint,
        raw_payload=dict(item),
        extraction_metadata={
            "keka_host": host,
            "keka_job_number": item.get("jobNumber"),
            "keka_country_code": country_code,
            "keka_locations": loc_list,
            "keka_skills": item.get("skillNames"),
        },
    )


class KekaConnector(JobBoardConnector):
    """Connector for Keka public careers active-jobs JSON API."""

    provider_name = "Keka"
    connector_name = "keka_careers_api"

    def __init__(self, *, max_jobs: int = 250) -> None:
        self.max_jobs = max_jobs

    async def fetch_jobs(
        self,
        target: CompanyBoardTarget,
        client: AsyncHttpClient,
    ) -> ConnectorDiscoveryResult:
        host = (target.board_host or "").strip()
        if not host:
            return build_non_fetch_result(
                target,
                connector_name=self.connector_name,
                status=DiscoveryStatus.UNSUPPORTED,
                error_details=(
                    f"Missing verified *.keka.com host for '{target.company_name}' "
                    "(refusing to guess Keka subdomain)"
                ),
            )

        started_at = utcnow()
        t0 = time.monotonic()
        endpoint = f"https://{host}/careers/api/jobs/default/active"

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

        if not isinstance(parsed, list):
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
                error_details=f"Unexpected Keka JSON structure from {endpoint}: expected list",
                source_coverage=SourceCoverage.NONE,
            )

        accumulated: list[DiscoveredRawJob] = []
        warnings: list[str] = []
        capped = False

        for item in parsed:
            if not isinstance(item, dict):
                warnings.append("Skipped malformed non-object Keka job entry")
                continue
            if len(accumulated) >= self.max_jobs:
                capped = True
                warnings.append(f"Stopped at configured max_jobs={self.max_jobs} cap (total={len(parsed)})")
                break

            joined_loc, country_code, loc_list = _extract_keka_locations(item)
            if target.india_first and loc_list and not is_india_or_remote_india(
                country_code=country_code,
                locations=loc_list,
                workplace_text=joined_loc,
            ):
                continue

            accumulated.append(
                _map_keka_job(
                    item,
                    host=host,
                    target=target,
                    source_endpoint=endpoint,
                )
            )

        if capped:
            status = DiscoveryStatus.PARTIAL
            coverage = SourceCoverage.PARTIAL
            pagination_complete = False
        elif not accumulated:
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
            raw_jobs=accumulated,
            started_at=started_at,
            duration_ms=int((time.monotonic() - t0) * 1000),
            pages_fetched=1,
            http_status=res.status_code,
            error_details=warnings[-1] if capped else None,
            warnings=warnings,
            is_full_sync=(not capped and not target.india_first),
            pagination_complete=pagination_complete,
            source_coverage=coverage,
        )
