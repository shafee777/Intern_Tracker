"""MyNextHire public career portal JSON POST connector (/employer/careers/reqlist/get)."""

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


def _extract_mnh_locations(item: dict[str, Any]) -> tuple[str | None, str | None, list[str]]:
    locs: list[str] = []
    loc_list = item.get("locationList")
    if isinstance(loc_list, list):
        for loc in loc_list:
            if not isinstance(loc, dict):
                continue
            val = loc.get("office") or loc.get("address")
            if isinstance(val, str) and val.strip() and val.strip() not in locs:
                locs.append(val.strip())
    if not locs and isinstance(item.get("location"), str) and item["location"].strip():
        locs.append(item["location"].strip())

    groups = item.get("locationGroup")
    country_hint = str(item.get("countryCode") or "").strip() or None
    if country_hint is None and isinstance(groups, list):
        for grp in groups:
            if isinstance(grp, str) and grp.strip().lower() == "india":
                country_hint = "India"
                break

    if locs and country_hint and not any("india" in loc.lower() for loc in locs):
        locs = [f"{loc}, {country_hint}" for loc in locs]
    elif not locs and country_hint:
        locs = [country_hint]

    return join_unique_locations(*locs), country_hint, locs


def _format_mnh_exp(item: dict[str, Any]) -> str | None:
    if item.get("fresher") is True:
        return "Fresher"
    min_e = item.get("expMin")
    max_e = item.get("expMax")
    if isinstance(min_e, (int, float)) and isinstance(max_e, (int, float)):
        lo = int(min_e) if float(min_e).is_integer() else min_e
        hi = int(max_e) if float(max_e).is_integer() else max_e
        return f"{lo}-{hi} years"
    if isinstance(min_e, (int, float)):
        lo = int(min_e) if float(min_e).is_integer() else min_e
        return f"{lo}+ years"
    return None


def _map_mnh_job(
    item: dict[str, Any],
    *,
    host: str,
    target: CompanyBoardTarget,
    source_endpoint: str,
) -> DiscoveredRawJob:
    raw_id = item.get("reqId")
    external_id = str(raw_id).strip() if raw_id is not None and str(raw_id).strip() else None
    job_url = f"https://{host}/employer/jobs?reqId={external_id}" if external_id else f"https://{host}/employer/jobs"

    joined_loc, country_hint, loc_list = _extract_mnh_locations(item)
    dept = item.get("buName") or item.get("careerStream")
    if isinstance(dept, str) and dept.strip().upper() == "NA":
        dept = None

    return DiscoveredRawJob(
        company_id=target.company_id,
        source_provider="MyNextHire",
        connector_name="mynexthire_api",
        source_board_identifier=target.ats_identifier or host,
        source_scope=target.source_scope,
        external_job_id=external_id,
        original_title=item.get("reqTitle").strip() if isinstance(item.get("reqTitle"), str) else None,
        original_description=item.get("jdDisplay") if isinstance(item.get("jdDisplay"), str) else None,
        original_location=joined_loc,
        department=str(dept).strip() if isinstance(dept, str) and dept.strip() else None,
        category=str(item.get("skillFamily") or dept or "").strip() or None,
        employment_type_raw=str(item.get("employmentType")).strip() if isinstance(item.get("employmentType"), str) else None,
        experience_raw=_format_mnh_exp(item),
        published_at=item.get("approvedOn") if isinstance(item.get("approvedOn"), str) else None,
        original_job_url=job_url,
        application_url=job_url,
        source_url=source_endpoint,
        raw_payload=dict(item),
        extraction_metadata={
            "mynexthire_host": host,
            "mynexthire_country": country_hint,
            "mynexthire_locations": loc_list,
            "fresher_flag": item.get("fresher"),
        },
    )


class MyNextHireConnector(JobBoardConnector):
    """Connector for MyNextHire public career board reqlist/get JSON endpoint."""

    provider_name = "MyNextHire"
    connector_name = "mynexthire_api"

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
                error_details=f"Missing verified *.mynexthire.com host for '{target.company_name}'",
            )

        started_at = utcnow()
        t0 = time.monotonic()
        endpoint = f"https://{host}/employer/careers/reqlist/get"

        res = await client.post(
            endpoint,
            json={"source": "CAREERS"},
            headers={"Accept": "application/json", "Content-Type": "application/json"},
        )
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

        items = parsed.get("reqDetailsBOList") if isinstance(parsed, dict) else None
        if not isinstance(items, list):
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
                error_details="Unexpected MyNextHire JSON structure (missing reqDetailsBOList)",
                source_coverage=SourceCoverage.NONE,
            )

        raw_jobs: list[DiscoveredRawJob] = []
        warnings: list[str] = []
        capped = False

        for item in items:
            if not isinstance(item, dict):
                continue
            if len(raw_jobs) >= self.max_jobs:
                capped = True
                warnings.append(f"Stopped at configured max_jobs={self.max_jobs} cap")
                break
            joined_loc, country_hint, loc_list = _extract_mnh_locations(item)
            if target.india_first and (loc_list or country_hint) and not is_india_or_remote_india(
                country_code=country_hint,
                locations=loc_list,
                workplace_text=joined_loc,
            ):
                continue
            raw_jobs.append(_map_mnh_job(item, host=host, target=target, source_endpoint=endpoint))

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
