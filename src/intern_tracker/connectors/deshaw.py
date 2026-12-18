"""D. E. Shaw India Next.js __NEXT_DATA__ careers connector (deshawindia.com)."""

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

DEFAULT_DESHAW_URL = "https://www.deshawindia.com/careers/career-development"
_NEXT_DATA_RX = re.compile(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.DOTALL)


def _extract_deshaw_locations(item: dict[str, Any]) -> tuple[str | None, list[str]]:
    data = item.get("data") if isinstance(item.get("data"), dict) else {}
    meta = data.get("jobMetadata") if isinstance(data.get("jobMetadata"), dict) else {}
    locs: list[str] = []
    for raw_list in (meta.get("jobLocations"), item.get("office")):
        if isinstance(raw_list, list):
            for loc in raw_list:
                if isinstance(loc, dict) and isinstance(loc.get("name"), str) and loc["name"].strip():
                    name = loc["name"].strip()
                    formatted = f"{name}, India" if "india" not in name.lower() else name
                    if formatted not in locs:
                        locs.append(formatted)
            if locs:
                break
    return join_unique_locations(*locs), locs


def _build_deshaw_description(item: dict[str, Any]) -> str | None:
    data = item.get("data") if isinstance(item.get("data"), dict) else {}
    jd = data.get("jobDescription") if isinstance(data.get("jobDescription"), dict) else {}
    parts: list[str] = []
    for key in (
        "websiteDescription",
        "hhDescription",
        "responsibilitiesHtml",
        "responsibilities",
        "peopleWeAreLookingForHtml",
        "peopleWeAreLookingForStr",
        "peopleWeAreLookingFor",
    ):
        val = jd.get(key)
        if isinstance(val, str) and val.strip() and val.strip() not in parts:
            parts.append(val.strip())
    return "\n\n".join(parts) if parts else None


def _map_deshaw_job(
    item: dict[str, Any],
    *,
    target: CompanyBoardTarget,
    source_endpoint: str,
) -> DiscoveredRawJob:
    data = item.get("data") if isinstance(item.get("data"), dict) else {}
    meta = data.get("jobMetadata") if isinstance(data.get("jobMetadata"), dict) else {}
    raw_id = item.get("id") or data.get("id")
    external_id = str(raw_id).strip() if raw_id is not None and str(raw_id).strip() else None

    title = item.get("displayName") or data.get("displayName")
    slug_path = data.get("jobUrl")
    job_url = (
        f"https://www.deshawindia.com/careers/{slug_path.strip().lstrip('/')}"
        if isinstance(slug_path, str) and slug_path.strip()
        else source_endpoint
    )
    joined_loc, loc_list = _extract_deshaw_locations(item)

    dept_list = item.get("category") or item.get("header")
    dept: str | None = None
    if isinstance(dept_list, list) and dept_list:
        dept = ", ".join(str(x).strip() for x in dept_list if str(x).strip())

    emp_raw = meta.get("workStatus") or item.get("status")
    exp_raw = "New Graduate / Recent Graduate" if meta.get("forRecentGraduates") is True else None

    return DiscoveredRawJob(
        company_id=target.company_id,
        source_provider="D. E. Shaw",
        connector_name="deshaw_next_data",
        source_board_identifier=target.ats_identifier or "deshawindia",
        source_scope=target.source_scope,
        external_job_id=external_id,
        original_title=str(title).strip() if isinstance(title, str) and title.strip() else None,
        original_description=_build_deshaw_description(item),
        original_location=joined_loc,
        department=dept,
        category=dept,
        employment_type_raw=str(emp_raw).strip() if isinstance(emp_raw, str) and emp_raw.strip() else None,
        experience_raw=exp_raw,
        original_job_url=job_url,
        application_url=job_url,
        source_url=source_endpoint,
        raw_payload=dict(item),
        extraction_metadata={
            "deshaw_locations": loc_list,
            "for_recent_graduates": meta.get("forRecentGraduates"),
            "is_exploratory": meta.get("isExploratory"),
        },
    )


class DEShawConnector(JobBoardConnector):
    """Connector for D. E. Shaw India Next.js __NEXT_DATA__ careers feed."""

    provider_name = "D. E. Shaw"
    connector_name = "deshaw_next_data"

    def __init__(self, *, url: str = DEFAULT_DESHAW_URL, max_jobs: int = 250) -> None:
        self.url = url
        self.max_jobs = max_jobs

    async def fetch_jobs(
        self,
        target: CompanyBoardTarget,
        client: AsyncHttpClient,
    ) -> ConnectorDiscoveryResult:
        started_at = utcnow()
        t0 = time.monotonic()
        endpoint = self.url

        res = await client.get(endpoint, headers={"Accept": "text/html,application/xhtml+xml"})
        duration_ms = int((time.monotonic() - t0) * 1000)

        if res.error:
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
                error_details=res.error,
                source_coverage=SourceCoverage.NONE,
            )

        block_reason = detect_access_block(res.status_code, res.text)
        if block_reason or res.status_code in {401, 403, 429}:
            return build_discovery_result(
                target,
                connector_name=self.connector_name,
                source_endpoint=endpoint,
                status=DiscoveryStatus.BLOCKED,
                raw_jobs=[],
                started_at=started_at,
                duration_ms=duration_ms,
                pages_fetched=0,
                http_status=res.status_code,
                error_details=block_reason or f"HTTP {res.status_code} blocked on D. E. Shaw",
                source_coverage=SourceCoverage.NONE,
            )

        if res.status_code >= 400:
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
                error_details=f"HTTP {res.status_code} from {endpoint}",
                source_coverage=SourceCoverage.NONE,
            )

        nd_match = _NEXT_DATA_RX.search(res.text)
        if not nd_match:
            return build_discovery_result(
                target,
                connector_name=self.connector_name,
                source_endpoint=endpoint,
                status=DiscoveryStatus.FAILED,
                raw_jobs=[],
                started_at=started_at,
                duration_ms=duration_ms,
                pages_fetched=1,
                http_status=res.status_code,
                error_details="D. E. Shaw __NEXT_DATA__ script not found",
                source_coverage=SourceCoverage.NONE,
            )

        try:
            payload = json.loads(nd_match.group(1))
        except Exception as exc:
            return build_discovery_result(
                target,
                connector_name=self.connector_name,
                source_endpoint=endpoint,
                status=DiscoveryStatus.FAILED,
                raw_jobs=[],
                started_at=started_at,
                duration_ms=duration_ms,
                pages_fetched=1,
                http_status=res.status_code,
                error_details=f"Invalid JSON in D. E. Shaw __NEXT_DATA__: {exc}",
                source_coverage=SourceCoverage.NONE,
            )

        page_props = payload.get("props", {}).get("pageProps", {}) if isinstance(payload, dict) else {}
        jobs_list = page_props.get("regularJobs") if isinstance(page_props, dict) else None
        if not isinstance(jobs_list, list):
            return build_discovery_result(
                target,
                connector_name=self.connector_name,
                source_endpoint=endpoint,
                status=DiscoveryStatus.FAILED,
                raw_jobs=[],
                started_at=started_at,
                duration_ms=duration_ms,
                pages_fetched=1,
                http_status=res.status_code,
                error_details="Missing regularJobs list in D. E. Shaw __NEXT_DATA__",
                source_coverage=SourceCoverage.NONE,
            )

        raw_jobs: list[DiscoveredRawJob] = []
        warnings: list[str] = []
        capped = False

        for item in jobs_list:
            if not isinstance(item, dict):
                continue
            data = item.get("data") if isinstance(item.get("data"), dict) else {}
            if data.get("activeOnJobsListing") is False:
                continue
            if len(raw_jobs) >= self.max_jobs:
                capped = True
                warnings.append(f"Stopped at configured max_jobs={self.max_jobs} cap")
                break
            joined_loc, loc_list = _extract_deshaw_locations(item)
            if target.india_first and loc_list and not is_india_or_remote_india(
                locations=loc_list,
                workplace_text=joined_loc,
            ):
                continue
            raw_jobs.append(_map_deshaw_job(item, target=target, source_endpoint=endpoint))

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
