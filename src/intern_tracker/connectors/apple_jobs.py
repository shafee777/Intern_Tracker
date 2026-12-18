"""Apple Jobs SSR hydration JSON connector (https://jobs.apple.com/en-in/search)."""

from __future__ import annotations

import json
import re
import time
from typing import Any

from intern_tracker.connectors.base import (
    JobBoardConnector,
    build_discovery_result,
    is_india_or_remote_india,
    join_unique_locations,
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
from intern_tracker.http.client import detect_access_block

DEFAULT_APPLE_SEARCH_URL = "https://jobs.apple.com/en-in/search"
_HYDRATION_RX = re.compile(
    r'window\.__staticRouterHydrationData\s*=\s*JSON\.parse\("((?:\\.|[^"\\])*)"\);',
    re.DOTALL,
)


def _extract_apple_search_state(html_text: str) -> tuple[list[dict[str, Any]] | None, int | None]:
    match = _HYDRATION_RX.search(html_text)
    if not match:
        return None, None
    try:
        decoded_str = json.loads(f'"{match.group(1)}"')
        hyd = json.loads(decoded_str)
    except Exception:
        return None, None
    loader = hyd.get("loaderData") if isinstance(hyd, dict) else None
    search = loader.get("search") if isinstance(loader, dict) else None
    if not isinstance(search, dict):
        return None, None
    results = search.get("searchResults")
    if not isinstance(results, list):
        return None, None
    total = search.get("totalRecords")
    return [r for r in results if isinstance(r, dict)], (total if isinstance(total, int) else None)


def _extract_apple_locations(item: dict[str, Any]) -> tuple[str | None, str | None, list[str]]:
    locs: list[str] = []
    country_code: str | None = None
    raw_locs = item.get("locations")
    if isinstance(raw_locs, list):
        for loc in raw_locs:
            if not isinstance(loc, dict):
                continue
            parts = [
                str(loc.get(k)).strip()
                for k in ("city", "stateProvince", "countryName")
                if isinstance(loc.get(k), str) and str(loc.get(k)).strip()
            ]
            label = ", ".join(parts) if parts else str(loc.get("name") or "").strip()
            if label and label not in locs:
                locs.append(label)
            if country_code is None:
                cid = str(loc.get("countryID") or "").strip()
                if cid == "iso-country-IND":
                    country_code = "IN"
                elif isinstance(loc.get("countryName"), str) and loc["countryName"].strip():
                    country_code = loc["countryName"].strip()
    return join_unique_locations(*locs), country_code, locs


def _map_apple_job(
    item: dict[str, Any],
    *,
    target: CompanyBoardTarget,
    source_endpoint: str,
) -> DiscoveredRawJob:
    raw_id = item.get("positionId") or item.get("reqId") or item.get("id")
    external_id = str(raw_id).strip() if raw_id is not None and str(raw_id).strip() else None
    title = item.get("postingTitle")
    slug = item.get("transformedPostingTitle")
    if external_id and isinstance(slug, str) and slug.strip():
        job_url = f"https://jobs.apple.com/en-in/details/{external_id}/{slug.strip()}"
    elif external_id:
        job_url = f"https://jobs.apple.com/en-in/details/{external_id}"
    else:
        job_url = source_endpoint

    joined_loc, country_code, loc_list = _extract_apple_locations(item)
    team_obj = item.get("team") if isinstance(item.get("team"), dict) else {}
    dept = team_obj.get("teamName")

    workplace_raw = "Remote" if item.get("homeOffice") is True else None
    hrs = item.get("standardWeeklyHours")
    emp_raw = f"{hrs} hours/week" if isinstance(hrs, (int, float)) and hrs > 0 else None

    return DiscoveredRawJob(
        company_id=target.company_id,
        source_provider="Apple",
        connector_name="apple_jobs_ssr",
        source_board_identifier=target.ats_identifier or "apple",
        source_scope=target.source_scope,
        external_job_id=external_id,
        original_title=str(title).strip() if isinstance(title, str) and title.strip() else None,
        original_description=item.get("jobSummary") if isinstance(item.get("jobSummary"), str) else None,
        original_location=joined_loc,
        department=str(dept).strip() if isinstance(dept, str) and dept.strip() else None,
        category=str(dept).strip() if isinstance(dept, str) and dept.strip() else None,
        employment_type_raw=emp_raw,
        workplace_raw=workplace_raw,
        published_at=item.get("postDateInGMT") if isinstance(item.get("postDateInGMT"), str) else None,
        original_job_url=job_url,
        application_url=job_url,
        source_url=source_endpoint,
        raw_payload=dict(item),
        extraction_metadata={
            "apple_req_id": item.get("reqId"),
            "apple_country_code": country_code,
            "apple_locations": loc_list,
            "is_multi_location": item.get("isMultiLocation"),
        },
    )


class AppleJobsConnector(JobBoardConnector):
    """Connector for Apple Jobs public SSR hydration search pages."""

    provider_name = "Apple"
    connector_name = "apple_jobs_ssr"

    def __init__(
        self,
        *,
        search_url: str = DEFAULT_APPLE_SEARCH_URL,
        max_pages: int = 20,
        max_jobs: int = 500,
    ) -> None:
        self.search_url = search_url
        self.max_pages = max_pages
        self.max_jobs = max_jobs

    async def fetch_jobs(
        self,
        target: CompanyBoardTarget,
        client: AsyncHttpClient,
    ) -> ConnectorDiscoveryResult:
        started_at = utcnow()
        t0 = time.monotonic()

        raw_jobs: list[DiscoveredRawJob] = []
        warnings: list[str] = []
        seen_ids: set[str] = set()
        pages_fetched = 0
        raw_seen = 0
        total_records: int | None = None
        last_status: int | None = None
        partial_reason: str | None = None

        loc_q = "location=india-INDC&" if target.india_first else ""
        first_endpoint = f"{self.search_url}?{loc_q}page=1"

        while pages_fetched < self.max_pages:
            page_num = pages_fetched + 1
            endpoint = f"{self.search_url}?{loc_q}page={page_num}"
            res = await client.get(endpoint, headers={"Accept": "text/html,application/xhtml+xml"})
            last_status = res.status_code

            if res.error:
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
                        error_details=res.error,
                        source_coverage=SourceCoverage.NONE,
                    )
                partial_reason = f"Apple Jobs pagination interrupted at page={page_num}: {res.error}"
                break

            block_reason = detect_access_block(res.status_code, res.text)
            if block_reason or res.status_code in {401, 403, 429}:
                err = block_reason or f"HTTP {res.status_code} blocked on Apple Jobs"
                if pages_fetched == 0:
                    return build_discovery_result(
                        target,
                        connector_name=self.connector_name,
                        source_endpoint=endpoint,
                        status=DiscoveryStatus.BLOCKED,
                        raw_jobs=[],
                        started_at=started_at,
                        duration_ms=int((time.monotonic() - t0) * 1000),
                        pages_fetched=0,
                        http_status=last_status,
                        error_details=err,
                        source_coverage=SourceCoverage.NONE,
                    )
                partial_reason = err
                break

            if res.status_code >= 400:
                msg = f"HTTP {res.status_code} from Apple Jobs"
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

            items, parsed_total = _extract_apple_search_state(res.text)
            if items is None:
                if pages_fetched > 0:
                    break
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
                    error_details="Apple Jobs hydration JSON not found in HTML response",
                    source_coverage=SourceCoverage.NONE,
                )

            pages_fetched += 1
            if parsed_total is not None:
                total_records = parsed_total
            if not items:
                break

            new_on_page = 0
            for item in items:
                raw_seen += 1
                ext_id = str(item.get("positionId") or item.get("reqId") or item.get("id") or "").strip()
                if ext_id and ext_id in seen_ids:
                    continue
                if ext_id:
                    seen_ids.add(ext_id)
                new_on_page += 1
                if len(raw_jobs) >= self.max_jobs:
                    partial_reason = f"Stopped at configured max_jobs={self.max_jobs} cap (total={total_records})"
                    break
                joined_loc, country_code, loc_list = _extract_apple_locations(item)
                if target.india_first and (loc_list or country_code) and not is_india_or_remote_india(
                    country_code=country_code,
                    locations=loc_list,
                    workplace_text=joined_loc,
                ):
                    continue
                raw_jobs.append(_map_apple_job(item, target=target, source_endpoint=endpoint))

            if partial_reason or new_on_page == 0:
                break
            if total_records is not None and raw_seen >= total_records:
                break

        if (
            partial_reason is None
            and pages_fetched >= self.max_pages
            and total_records is not None
            and raw_seen < total_records
        ):
            partial_reason = f"Reached configured max_pages={self.max_pages} cap (total={total_records})"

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
