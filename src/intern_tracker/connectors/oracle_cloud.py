"""Oracle Recruiting Cloud public CandidateExperience REST connector."""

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


def _extract_oracle_locations(item: dict[str, Any]) -> tuple[str | None, list[str]]:
    locs: list[str] = []
    primary = item.get("PrimaryLocation")
    if isinstance(primary, str) and primary.strip():
        locs.append(primary.strip())
    sec = item.get("secondaryLocations")
    if isinstance(sec, list):
        for entry in sec:
            if isinstance(entry, dict):
                name = entry.get("Name") or entry.get("LocationName")
                if isinstance(name, str) and name.strip():
                    locs.append(name.strip())
    return join_unique_locations(*locs), locs


def _combine_oracle_description(item: dict[str, Any]) -> str | None:
    parts: list[str] = []
    for key in ("ShortDescriptionStr", "ExternalResponsibilitiesStr", "ExternalQualificationsStr"):
        val = item.get(key)
        if isinstance(val, str) and val.strip():
            parts.append(val.strip())
    return "\n\n".join(parts) if parts else None


def _map_oracle_job(
    item: dict[str, Any],
    *,
    host: str,
    site: str,
    target: CompanyBoardTarget,
    source_endpoint: str,
) -> DiscoveredRawJob:
    raw_id = item.get("Id")
    external_id = str(raw_id).strip() if raw_id is not None and str(raw_id).strip() else None
    joined_loc, loc_list = _extract_oracle_locations(item)

    job_url = (
        f"https://{host}/hcmUI/CandidateExperience/en/sites/{site}/job/{external_id}"
        if external_id
        else target.careers_url
    )

    emp_pieces = [
        str(item.get(k)).strip()
        for k in ("WorkerType", "ContractType", "JobSchedule")
        if isinstance(item.get(k), str) and str(item.get(k)).strip()
    ]
    wp = item.get("WorkplaceType") or item.get("WorkplaceTypeCode")

    return DiscoveredRawJob(
        company_id=target.company_id,
        source_provider="Oracle",
        connector_name="oracle_cloud_api",
        source_board_identifier=target.ats_identifier or site,
        source_scope=target.source_scope,
        external_job_id=external_id,
        original_title=item.get("Title") if isinstance(item.get("Title"), str) else None,
        original_description=_combine_oracle_description(item),
        original_location=joined_loc,
        department=item.get("Department") if isinstance(item.get("Department"), str) else None,
        team=item.get("Organization") if isinstance(item.get("Organization"), str) else None,
        category=item.get("JobFamily") if isinstance(item.get("JobFamily"), str) else None,
        employment_type_raw=" ".join(emp_pieces) if emp_pieces else None,
        experience_raw=item.get("ManagerLevel") if isinstance(item.get("ManagerLevel"), str) else None,
        workplace_raw=str(wp).strip() if wp else None,
        published_at=item.get("PostedDate"),
        application_deadline=item.get("PostingEndDate"),
        original_job_url=job_url,
        application_url=job_url,
        source_url=source_endpoint,
        raw_payload=dict(item),
        extraction_metadata={
            "oracle_host": host,
            "oracle_site": site,
            "oracle_primary_country": item.get("PrimaryLocationCountry"),
            "oracle_locations": loc_list,
        },
    )


class OracleCloudConnector(JobBoardConnector):
    """Connector for Oracle Recruiting Cloud CandidateExperience REST API."""

    provider_name = "Oracle"
    connector_name = "oracle_cloud_api"

    def __init__(
        self,
        *,
        page_size: int = 100,
        max_pages: int = 10,
        max_jobs: int = 250,
    ) -> None:
        self.page_size = min(page_size, 100)
        self.max_pages = max_pages
        self.max_jobs = max_jobs

    def _build_url(
        self,
        host: str,
        site: str,
        offset: int,
        *,
        india_first: bool,
        filter_mode: str = "keyword",
    ) -> str:
        if india_first:
            filt = ",location=India" if filter_mode == "location" else ",keyword=India"
        else:
            filt = ""
        return (
            f"https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitions"
            f"?onlyData=true&expand=requisitionList.secondaryLocations"
            f"&finder=findReqs;siteNumber={site}{filt},limit={self.page_size},offset={offset}"
        )

    async def fetch_jobs(
        self,
        target: CompanyBoardTarget,
        client: AsyncHttpClient,
    ) -> ConnectorDiscoveryResult:
        host = (target.board_host or "").strip()
        site = (target.board_site or "").strip()
        if not host or not site:
            return build_non_fetch_result(
                target,
                connector_name=self.connector_name,
                status=DiscoveryStatus.UNSUPPORTED if target.careers_url else DiscoveryStatus.FAILED,
                error_details=(
                    f"Missing verified Oracle Cloud host/site for '{target.company_name}' "
                    "(vanity careers domain without captured *.oraclecloud.com CandidateExperience site)"
                ),
            )

        started_at = utcnow()
        t0 = time.monotonic()
        primary_endpoint = self._build_url(host, site, 0, india_first=target.india_first)
        accumulated: list[DiscoveredRawJob] = []
        warnings: list[str] = []
        pages_fetched = 0
        last_http_status: int | None = None
        seen_ids: set[str] = set()
        partial_reason: str | None = None

        filter_modes = ("keyword", "location") if target.india_first else ("keyword",)
        for mode_idx, filter_mode in enumerate(filter_modes):
            offset = 0
            total_jobs: int | None = None
            mode_pages = 0

            while pages_fetched < self.max_pages:
                page_url = self._build_url(
                    host,
                    site,
                    offset,
                    india_first=target.india_first,
                    filter_mode=filter_mode,
                )
                res = await client.get(page_url, headers={"Accept": "application/json"})
                last_http_status = res.status_code

                parsed, err_status, err_msg = parse_json_api_response(res)
                if err_status is not None:
                    if pages_fetched == 0:
                        return build_discovery_result(
                            target,
                            connector_name=self.connector_name,
                            source_endpoint=primary_endpoint,
                            status=err_status,
                            raw_jobs=[],
                            started_at=started_at,
                            duration_ms=int((time.monotonic() - t0) * 1000),
                            pages_fetched=0,
                            http_status=last_http_status,
                            error_details=err_msg,
                            source_coverage=SourceCoverage.NONE,
                        )
                    if mode_idx > 0 and mode_pages == 0:
                        warnings.append(f"Oracle location=India pass skipped: {err_msg}")
                        break
                    partial_reason = f"Oracle pagination interrupted at offset {offset} ({filter_mode}): {err_msg}"
                    break

                items_wrapper = parsed.get("items") if isinstance(parsed, dict) else None
                if not isinstance(items_wrapper, list) or not items_wrapper or not isinstance(items_wrapper[0], dict):
                    msg = f"Unexpected Oracle JSON structure at offset {offset}: expected non-empty 'items[0]'"
                    if pages_fetched == 0:
                        return build_discovery_result(
                            target,
                            connector_name=self.connector_name,
                            source_endpoint=primary_endpoint,
                            status=DiscoveryStatus.FAILED,
                            raw_jobs=[],
                            started_at=started_at,
                            duration_ms=int((time.monotonic() - t0) * 1000),
                            pages_fetched=0,
                            http_status=last_http_status,
                            error_details=msg,
                            source_coverage=SourceCoverage.NONE,
                        )
                    if mode_idx > 0 and mode_pages == 0:
                        warnings.append(f"Oracle location=India pass skipped: {msg}")
                        break
                    partial_reason = msg
                    break

                container = items_wrapper[0]
                reqs = container.get("requisitionList")
                if not isinstance(reqs, list):
                    reqs = []

                pages_fetched += 1
                mode_pages += 1
                if isinstance(container.get("TotalJobsCount"), int):
                    total_jobs = container["TotalJobsCount"]

                if not reqs:
                    break

                for item in reqs:
                    if not isinstance(item, dict):
                        warnings.append("Skipped malformed non-object Oracle requisition")
                        continue

                    rid = str(item.get("Id") or "").strip()
                    if rid and rid in seen_ids:
                        continue
                    if rid:
                        seen_ids.add(rid)

                    _, loc_list = _extract_oracle_locations(item)
                    country_code = (
                        str(item.get("PrimaryLocationCountry") or "").strip() or None
                    )
                    if target.india_first and not is_india_or_remote_india(
                        country_code=country_code,
                        locations=loc_list,
                        workplace_text=str(item.get("WorkplaceType") or ""),
                    ):
                        continue

                    if len(accumulated) >= self.max_jobs:
                        partial_reason = f"Stopped at configured max_jobs={self.max_jobs} cap (TotalJobsCount={total_jobs})"
                        break

                    accumulated.append(
                        _map_oracle_job(
                            item,
                            host=host,
                            site=site,
                            target=target,
                            source_endpoint=page_url,
                        )
                    )

                if partial_reason:
                    break

                offset += len(reqs)
                if total_jobs is not None and offset >= total_jobs:
                    break
                if len(reqs) < self.page_size:
                    break
            else:
                if total_jobs is None or offset < total_jobs:
                    partial_reason = (
                        f"Reached configured max_pages={self.max_pages} cap "
                        f"(fetched offset={offset}, TotalJobsCount={total_jobs})"
                    )
            if partial_reason:
                break

        if partial_reason:
            warnings.append(partial_reason)
            return build_discovery_result(
                target,
                connector_name=self.connector_name,
                source_endpoint=primary_endpoint,
                status=DiscoveryStatus.PARTIAL,
                raw_jobs=accumulated,
                started_at=started_at,
                duration_ms=int((time.monotonic() - t0) * 1000),
                pages_fetched=pages_fetched,
                http_status=last_http_status,
                error_details=partial_reason,
                warnings=warnings,
                is_full_sync=False,
                pagination_complete=False,
                source_coverage=SourceCoverage.PARTIAL,
            )

        return build_discovery_result(
            target,
            connector_name=self.connector_name,
            source_endpoint=primary_endpoint,
            status=DiscoveryStatus.SUCCESS if accumulated else DiscoveryStatus.EMPTY_SUCCESS,
            raw_jobs=accumulated,
            started_at=started_at,
            duration_ms=int((time.monotonic() - t0) * 1000),
            pages_fetched=pages_fetched,
            http_status=last_http_status,
            warnings=warnings,
            is_full_sync=True,
            pagination_complete=True,
            source_coverage=SourceCoverage.FULL,
        )
