"""PyjamaHR public careers JSON API connector (https://api.pyjamahr.com/api/career/jobs/)."""

from __future__ import annotations

import time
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


def _format_pyjama_exp(item: dict[str, Any]) -> str | None:
    min_e = item.get("min_experience")
    max_e = item.get("max_experience")
    if isinstance(min_e, (int, float)) and isinstance(max_e, (int, float)):
        return f"{int(min_e) if float(min_e).is_integer() else min_e}-{int(max_e) if float(max_e).is_integer() else max_e} years"
    if isinstance(min_e, (int, float)):
        return f"{int(min_e) if float(min_e).is_integer() else min_e}+ years"
    return None


def _extract_pyjama_locations(item: dict[str, Any]) -> tuple[str | None, str | None, list[str]]:
    locs: list[str] = []
    if isinstance(item.get("location"), str) and item["location"].strip():
        locs.append(item["location"].strip())
    other = item.get("other_locations")
    if isinstance(other, list):
        for loc in other:
            if isinstance(loc, str) and loc.strip():
                locs.append(loc.strip())
    country = item.get("country").strip() if isinstance(item.get("country"), str) and item["country"].strip() else None
    if not locs and country:
        locs.append(country)
    return join_unique_locations(*locs), country, locs


def _map_pyjama_job(
    item: dict[str, Any],
    *,
    company_slug: str,
    target: CompanyBoardTarget,
    source_endpoint: str,
) -> DiscoveredRawJob:
    raw_id = item.get("id")
    external_id = str(raw_id).strip() if raw_id is not None and str(raw_id).strip() else None
    joined_loc, country, loc_list = _extract_pyjama_locations(item)
    dept = item.get("department_name")
    wp = item.get("workplace_type")
    job_slug = item.get("slug") if isinstance(item.get("slug"), str) and item["slug"].strip() else None
    job_url = (
        f"https://jobs.pyjamahr.com/{company_slug}/{job_slug}"
        if job_slug
        else f"https://jobs.pyjamahr.com/{company_slug}"
    )
    desc = item.get("description") or item.get("job_description")

    return DiscoveredRawJob(
        company_id=target.company_id,
        source_provider="PyjamaHR",
        connector_name="pyjamahr_api",
        source_board_identifier=target.ats_identifier or company_slug,
        source_scope=target.source_scope,
        external_job_id=external_id,
        original_title=item.get("title").strip() if isinstance(item.get("title"), str) else None,
        original_description=desc if isinstance(desc, str) else None,
        original_location=joined_loc,
        department=dept.strip() if isinstance(dept, str) and dept.strip() else None,
        category=dept.strip() if isinstance(dept, str) and dept.strip() else None,
        experience_raw=_format_pyjama_exp(item),
        workplace_raw=wp.strip() if isinstance(wp, str) and wp.strip() else None,
        original_job_url=job_url,
        application_url=job_url,
        source_url=source_endpoint,
        raw_payload=dict(item),
        extraction_metadata={
            "pyjamahr_company_slug": company_slug,
            "pyjamahr_country": country,
            "pyjamahr_locations": loc_list,
        },
    )


class PyjamaHRConnector(JobBoardConnector):
    """Connector for PyjamaHR public career jobs REST API."""

    provider_name = "PyjamaHR"
    connector_name = "pyjamahr_api"

    def __init__(self, *, max_pages: int = 10, max_jobs: int = 250) -> None:
        self.max_pages = max_pages
        self.max_jobs = max_jobs

    async def fetch_jobs(
        self,
        target: CompanyBoardTarget,
        client: AsyncHttpClient,
    ) -> ConnectorDiscoveryResult:
        company_slug = (target.board_site or "").strip()
        if not company_slug:
            return build_non_fetch_result(
                target,
                connector_name=self.connector_name,
                status=DiscoveryStatus.UNSUPPORTED,
                error_details=(
                    f"Missing verified jobs.pyjamahr.com slug for '{target.company_name}' "
                    "(refusing to guess PyjamaHR slug on custom domain)"
                ),
            )

        started_at = utcnow()
        t0 = time.monotonic()
        base = "https://api.pyjamahr.com/api/career/jobs/"
        first_endpoint = f"{base}?company_slug={quote(company_slug)}&page=1"

        raw_jobs: list[DiscoveredRawJob] = []
        warnings: list[str] = []
        pages_fetched = 0
        page = 1
        last_status: int | None = None
        partial_reason: str | None = None
        has_more = False

        while pages_fetched < self.max_pages:
            endpoint = f"{base}?company_slug={quote(company_slug)}&page={page}"
            res = await client.get(endpoint, headers={"Accept": "application/json"})
            last_status = res.status_code
            parsed, err_status, err_msg = parse_json_api_response(res)
            if err_status is not None:
                if pages_fetched == 0:
                    return build_discovery_result(
                        target,
                        connector_name=self.connector_name,
                        source_endpoint=endpoint,
                        status=err_status,
                        raw_jobs=[],
                        started_at=started_at,
                        duration_ms=int((time.monotonic() - t0) * 1000),
                        pages_fetched=0,
                        http_status=last_status,
                        error_details=err_msg,
                        source_coverage=SourceCoverage.NONE,
                    )
                partial_reason = f"PyjamaHR pagination interrupted at page={page}: {err_msg}"
                break

            if not isinstance(parsed, dict) or not isinstance(parsed.get("results"), list):
                msg = f"Unexpected PyjamaHR JSON structure on page={page}"
                if pages_fetched == 0:
                    return build_discovery_result(
                        target,
                        connector_name=self.connector_name,
                        source_endpoint=endpoint,
                        status=DiscoveryStatus.FAILED,
                        raw_jobs=[],
                        started_at=started_at,
                        duration_ms=int((time.monotonic() - t0) * 1000),
                        pages_fetched=0,
                        http_status=last_status,
                        error_details=msg,
                        source_coverage=SourceCoverage.NONE,
                    )
                partial_reason = msg
                break

            pages_fetched += 1
            for item in parsed["results"]:
                if not isinstance(item, dict):
                    warnings.append("Skipped malformed non-object PyjamaHR item")
                    continue
                if item.get("published_internally") is True:
                    continue
                if len(raw_jobs) >= self.max_jobs:
                    partial_reason = f"Stopped at configured max_jobs={self.max_jobs} cap"
                    break
                joined_loc, country, loc_list = _extract_pyjama_locations(item)
                if target.india_first and (loc_list or country) and not is_india_or_remote_india(
                    country_code=country,
                    locations=loc_list,
                    workplace_text=joined_loc,
                ):
                    continue
                raw_jobs.append(
                    _map_pyjama_job(
                        item,
                        company_slug=company_slug,
                        target=target,
                        source_endpoint=endpoint,
                    )
                )

            has_more = bool(parsed.get("next"))
            if partial_reason or not has_more:
                break
            page += 1

        if partial_reason is None and has_more and pages_fetched >= self.max_pages:
            partial_reason = f"Reached configured max_pages={self.max_pages} cap"

        if partial_reason:
            status = DiscoveryStatus.PARTIAL
            coverage = SourceCoverage.PARTIAL
            pagination_complete = False
            warnings.append(partial_reason)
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
            source_endpoint=first_endpoint,
            status=status,
            raw_jobs=raw_jobs,
            started_at=started_at,
            duration_ms=int((time.monotonic() - t0) * 1000),
            pages_fetched=pages_fetched,
            http_status=last_status,
            error_details=partial_reason,
            warnings=warnings,
            is_full_sync=(not partial_reason and not target.india_first),
            pagination_complete=pagination_complete,
            source_coverage=coverage,
        )
