"""UKG Pro / UltiPro Recruiting public job board connector."""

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


def _extract_ukg_locations(item: dict[str, Any]) -> tuple[str | None, str | None, list[str]]:
    locs: list[str] = []
    country: str | None = None
    raw_locs = item.get("Locations")
    if isinstance(raw_locs, list):
        for loc in raw_locs:
            if not isinstance(loc, dict):
                continue
            addr = loc.get("Address") if isinstance(loc.get("Address"), dict) else {}
            country_obj = addr.get("Country") if isinstance(addr.get("Country"), dict) else {}
            c_name = str(country_obj.get("Name") or "").strip() or None
            c_code = str(country_obj.get("Code") or "").strip() or None
            if country is None:
                country = "India" if (c_code == "IND" or (c_name or "").lower() == "india") else (c_name or c_code)

            label = str(loc.get("LocalizedDescription") or loc.get("LocalizedName") or "").strip()
            if not label:
                parts = [
                    str(addr.get("City") or "").strip(),
                    str((addr.get("State") or {}).get("Name") if isinstance(addr.get("State"), dict) else "").strip(),
                    c_name or "",
                ]
                label = ", ".join(p for p in parts if p)
            if label and label not in locs:
                locs.append(label)

    if not locs and isinstance(item.get("MatchedLocations"), list):
        for ml in item["MatchedLocations"]:
            if isinstance(ml, str) and ml.strip() and ml.strip() not in locs:
                locs.append(ml.strip())

    return join_unique_locations(*locs), country, locs


def _map_ukg_job(
    item: dict[str, Any],
    *,
    host: str,
    tenant: str,
    board_guid: str,
    target: CompanyBoardTarget,
    source_endpoint: str,
) -> DiscoveredRawJob:
    raw_id = item.get("Id") or item.get("RequisitionNumber")
    external_id = str(raw_id).strip() if raw_id is not None and str(raw_id).strip() else None
    job_url = f"https://{host}/{tenant}/JobBoard/{board_guid}/OpportunityDetail?opportunityId={external_id}" if external_id else None

    joined_loc, country, loc_list = _extract_ukg_locations(item)
    emp_type = "Full-time" if item.get("FullTime") is True else ("Part-time" if item.get("FullTime") is False else None)

    return DiscoveredRawJob(
        company_id=target.company_id,
        source_provider="UKG Pro",
        connector_name="ukg_pro_api",
        source_board_identifier=tenant,
        source_scope=target.source_scope,
        external_job_id=external_id,
        original_title=item.get("Title").strip() if isinstance(item.get("Title"), str) else None,
        original_description=item.get("BriefDescription") if isinstance(item.get("BriefDescription"), str) else None,
        original_location=joined_loc,
        department_raw=item.get("JobCategoryName").strip() if isinstance(item.get("JobCategoryName"), str) else None,
        employment_type_raw=emp_type,
        workplace_raw=str(item.get("JobLocationType") or "").strip() or None,
        published_at=item.get("PostedDate") if isinstance(item.get("PostedDate"), str) else None,
        original_job_url=job_url,
        application_url=job_url,
        source_url=source_endpoint,
        raw_payload=dict(item),
        extraction_metadata={
            "ukg_host": host,
            "ukg_tenant": tenant,
            "ukg_board_guid": board_guid,
            "ukg_country": country,
            "ukg_locations": loc_list,
            "requisition_number": item.get("RequisitionNumber"),
        },
    )


class UKGProConnector(JobBoardConnector):
    """Connector for UKG Pro / UltiPro Recruiting LoadSearchResults JSON endpoint."""

    provider_name = "UKG Pro"
    connector_name = "ukg_pro_api"

    def __init__(self, *, page_size: int = 50, max_pages: int = 10, max_jobs: int = 250) -> None:
        self.page_size = page_size
        self.max_pages = max_pages
        self.max_jobs = max_jobs

    async def fetch_jobs(
        self,
        target: CompanyBoardTarget,
        client: AsyncHttpClient,
    ) -> ConnectorDiscoveryResult:
        host = (target.board_host or "").strip()
        tenant = (target.ats_identifier or "").strip()
        board_guid = (target.board_site or "").strip()
        if not host or not tenant or not board_guid:
            return build_non_fetch_result(
                target,
                connector_name=self.connector_name,
                status=DiscoveryStatus.UNSUPPORTED,
                error_details=f"Missing verified UKG Pro UltiPro coordinates for '{target.company_name}'",
            )

        started_at = utcnow()
        t0 = time.monotonic()
        endpoint = f"https://{host}/{tenant}/JobBoard/{board_guid}/JobBoardView/LoadSearchResults"
        headers = {
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "Content-Type": "application/json; charset=UTF-8",
            "X-Requested-With": "XMLHttpRequest",
            "Origin": f"https://{host}",
            "Referer": f"https://{host}/{tenant}/JobBoard/{board_guid}/",
        }

        raw_jobs: list[DiscoveredRawJob] = []
        seen_ids: set[str] = set()
        pages_fetched = 0
        last_http_status: int | None = None
        capped = False
        pagination_complete = False
        warnings: list[str] = []

        for page_idx in range(self.max_pages):
            skip = page_idx * self.page_size
            payload = {
                "opportunitySearch": {
                    "Top": self.page_size,
                    "Skip": skip,
                    "QueryString": "",
                    "OrderBy": [
                        {
                            "Value": "postedDateDesc",
                            "PropertyName": "PostedDate",
                            "Ascending": False,
                            "IsSelected": True,
                        }
                    ],
                    "Filters": [],
                },
                "matchCriteria": {
                    "PreferredJobs": [],
                    "Educations": [],
                    "LicenseAndCertifications": [],
                    "Skills": [],
                    "hasNoLicenses": False,
                    "Skipped": [],
                },
            }

            res = await client.post(endpoint, json=payload, headers=headers)
            data, err_status, err_msg = parse_json_api_response(res)
            if err_status is not None or not isinstance(data, dict):
                return build_discovery_result(
                    target,
                    connector_name=self.connector_name,
                    source_endpoint=endpoint,
                    status=err_status or DiscoveryStatus.FAILED,
                    raw_jobs=raw_jobs,
                    started_at=started_at,
                    duration_ms=int((time.monotonic() - t0) * 1000),
                    pages_fetched=pages_fetched,
                    http_status=res.status_code,
                    error_details=err_msg or f"Unexpected non-object JSON payload from UKG Pro {endpoint}",
                    source_coverage=SourceCoverage.PARTIAL if raw_jobs else SourceCoverage.NONE,
                )

            pages_fetched += 1
            last_http_status = res.status_code
            opps = data.get("opportunities") if isinstance(data, dict) else None
            total_count = data.get("totalCount") if isinstance(data, dict) else None
            if not isinstance(opps, list) or not opps:
                pagination_complete = True
                break

            for item in opps:
                if not isinstance(item, dict):
                    continue
                job_id = str(item.get("Id") or "").strip()
                if job_id and job_id in seen_ids:
                    continue
                if job_id:
                    seen_ids.add(job_id)

                joined_loc, country, loc_list = _extract_ukg_locations(item)
                if target.india_first and (loc_list or country) and not is_india_or_remote_india(
                    country_code=country,
                    locations=loc_list,
                    workplace_text=joined_loc,
                ):
                    continue

                raw_jobs.append(
                    _map_ukg_job(
                        item,
                        host=host,
                        tenant=tenant,
                        board_guid=board_guid,
                        target=target,
                        source_endpoint=endpoint,
                    )
                )
                if len(raw_jobs) >= self.max_jobs:
                    capped = True
                    warnings.append(f"Stopped at configured max_jobs={self.max_jobs} cap")
                    break

            if capped:
                break
            next_skip = skip + len(opps)
            if isinstance(total_count, int) and next_skip >= total_count:
                pagination_complete = True
                break
            if len(opps) < self.page_size:
                pagination_complete = True
                break
        else:
            warnings.append(f"Stopped at configured max_pages={self.max_pages} cap")

        if capped or not pagination_complete:
            status = DiscoveryStatus.PARTIAL
            coverage = SourceCoverage.PARTIAL
        elif not raw_jobs:
            status = DiscoveryStatus.EMPTY_SUCCESS
            coverage = SourceCoverage.FULL
        else:
            status = DiscoveryStatus.SUCCESS
            coverage = SourceCoverage.FULL

        return build_discovery_result(
            target,
            connector_name=self.connector_name,
            source_endpoint=endpoint,
            status=status,
            raw_jobs=raw_jobs,
            started_at=started_at,
            duration_ms=int((time.monotonic() - t0) * 1000),
            pages_fetched=pages_fetched,
            http_status=last_http_status,
            error_details=warnings[0] if (capped or not pagination_complete) and warnings else None,
            warnings=warnings,
            is_full_sync=(pagination_complete and not capped and not target.india_first),
            pagination_complete=(pagination_complete and not capped),
            source_coverage=coverage,
        )
