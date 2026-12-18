"""Workday CXS public job-board connector (/wday/cxs/{tenant}/{site}/jobs)."""

from __future__ import annotations

import re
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

_MULTI_OR_GENERIC_LOC_RX = re.compile(r"\b(?:\d+\s+locations?|multiple|remote|global|hybrid)\b", re.I)
_OBVIOUS_US_CA_POSTAL_OR_NON_INDIA_RX = re.compile(
    r"(?:,\s*[A-Z]{2}\b|\b(?:united states|usa|spain|germany|france|united kingdom|uk|canada|mexico|japan|singapore|australia|brazil|netherlands|ireland|poland)\b|/Indianapolis-IN/)",
    re.I,
)
_WORKDAY_SKIP_DETAIL_TITLE_RX = re.compile(
    r"(?<![a-z0-9])(?:"
    r"director|vice\s+president|\bvp\b|\bsvp\b|\bevp\b|\bavp\b|chief\b|"
    r"principal\b|distinguished|fellow|senior\s+manager|sr\.?\s+manager|"
    r"staff\s+(?:software|engineer|scientist|data|sre|security|product)|"
    r"account\s+executive|sales\s+executive|recruiter|payroll|"
    r"medical\s+(?:intern|reviewer)|compliance\s+(?:officer|manager|director)"
    r")(?![a-z0-9])",
    re.I,
)


def _extract_workday_locations(
    list_item: dict[str, Any],
    detail_info: dict[str, Any] | None,
) -> tuple[str | None, str | None, list[str]]:
    locs: list[str] = []
    country_code: str | None = None

    if isinstance(detail_info, dict):
        primary = detail_info.get("location")
        if isinstance(primary, str) and primary.strip():
            locs.append(primary.strip())
        add_locs = detail_info.get("additionalLocations")
        if isinstance(add_locs, list):
            for loc in add_locs:
                if isinstance(loc, str) and loc.strip():
                    locs.append(loc.strip())
        country_obj = detail_info.get("country")
        if isinstance(country_obj, dict):
            cc = country_obj.get("alpha2Code") or country_obj.get("descriptor")
            if isinstance(cc, str) and cc.strip():
                country_code = cc.strip()

    list_loc = list_item.get("locationsText")
    if not locs and isinstance(list_loc, str) and list_loc.strip():
        locs.append(list_loc.strip())

    return join_unique_locations(*locs), country_code, locs


def _map_workday_job(
    list_item: dict[str, Any],
    detail_info: dict[str, Any] | None,
    *,
    host: str,
    tenant: str,
    site: str,
    target: CompanyBoardTarget,
    source_endpoint: str,
) -> DiscoveredRawJob:
    ext_path = str(list_item.get("externalPath") or "").strip()
    bullet_fields = list_item.get("bulletFields") if isinstance(list_item.get("bulletFields"), list) else []

    req_id = None
    if isinstance(detail_info, dict):
        req_id = detail_info.get("jobReqId") or detail_info.get("jobPostingId") or detail_info.get("id")
    if not req_id and bullet_fields:
        req_id = str(bullet_fields[0]).strip()
    external_id = str(req_id).strip() if req_id else (ext_path or None)

    joined_loc, country_code, loc_list = _extract_workday_locations(list_item, detail_info)
    title = (
        detail_info.get("title")
        if isinstance(detail_info, dict) and isinstance(detail_info.get("title"), str)
        else list_item.get("title")
    )
    desc = detail_info.get("jobDescription") if isinstance(detail_info, dict) else None
    time_type = detail_info.get("timeType") if isinstance(detail_info, dict) else None
    posted_on = (
        detail_info.get("startDate") or detail_info.get("postedOn")
        if isinstance(detail_info, dict)
        else None
    )
    deadline = detail_info.get("endDate") if isinstance(detail_info, dict) else None
    external_url = detail_info.get("externalUrl") if isinstance(detail_info, dict) else None
    board_job_url = f"https://{host}/en-US/{site}{ext_path}" if ext_path else target.careers_url
    job_url = external_url if isinstance(external_url, str) and external_url.strip() else board_job_url

    wp_raw = list_item.get("remoteType") if isinstance(list_item.get("remoteType"), str) else None

    merged_payload = dict(list_item)
    if isinstance(detail_info, dict):
        merged_payload["jobPostingInfo"] = detail_info

    return DiscoveredRawJob(
        company_id=target.company_id,
        source_provider="Workday",
        connector_name="workday_cxs_api",
        source_board_identifier=target.ats_identifier or tenant,
        source_scope=target.source_scope,
        external_job_id=external_id,
        original_title=title if isinstance(title, str) else None,
        original_description=desc if isinstance(desc, str) else None,
        original_location=joined_loc,
        employment_type_raw=str(time_type).strip() if time_type else None,
        workplace_raw=wp_raw,
        published_at=posted_on,
        application_deadline=deadline,
        original_job_url=board_job_url,
        application_url=job_url,
        source_url=source_endpoint,
        raw_payload=merged_payload,
        extraction_metadata={
            "workday_host": host,
            "workday_tenant": tenant,
            "workday_site": site,
            "workday_external_path": ext_path,
            "workday_country": country_code,
            "workday_locations": loc_list,
            "detail_fetched": detail_info is not None,
        },
    )


class WorkdayConnector(JobBoardConnector):
    """Connector for Workday CXS JSON endpoints with conservative rate-limit handling."""

    provider_name = "Workday"
    connector_name = "workday_cxs_api"

    def __init__(
        self,
        *,
        page_size: int = 20,
        max_pages: int = 10,
        max_jobs: int = 200,
        fetch_details: bool = True,
        search_texts: tuple[str, ...] | None = None,
        detail_budget: int = 40,
        known_paths: set[str] | frozenset[str] | None = None,
    ) -> None:
        self.page_size = min(page_size, 20)
        self.max_pages = max_pages
        self.max_jobs = max_jobs
        self.fetch_details = fetch_details
        self.search_texts = search_texts
        self.detail_budget = max(0, detail_budget)
        self.known_paths: frozenset[str] = frozenset(known_paths or ())

    async def fetch_jobs(
        self,
        target: CompanyBoardTarget,
        client: AsyncHttpClient,
    ) -> ConnectorDiscoveryResult:
        host = (target.board_host or "").strip()
        tenant = (target.ats_identifier or "").strip()
        site = (target.board_site or "").strip()

        if not host or not tenant or not site:
            return build_non_fetch_result(
                target,
                connector_name=self.connector_name,
                status=DiscoveryStatus.UNSUPPORTED if target.careers_url else DiscoveryStatus.FAILED,
                error_details=(
                    f"Missing verified Workday CXS (host/tenant/site) for '{target.company_name}' "
                    "(refusing to guess site ID)"
                ),
            )

        if target.india_first and site.lower() == "lateral-us":
            return build_non_fetch_result(
                target,
                connector_name=self.connector_name,
                status=DiscoveryStatus.UNSUPPORTED,
                error_details=(
                    f"Workday site '{site}' for '{target.company_name}' is US-only "
                    "(excluded when india_first=True to preserve Workday cluster rate-limit budget)"
                ),
            )

        started_at = utcnow()
        t0 = time.monotonic()
        endpoint = f"https://{host}/wday/cxs/{tenant}/{site}/jobs"
        post_headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Origin": f"https://{host}",
            "Referer": f"https://{host}/en-US/{site}",
        }

        accumulated: list[DiscoveredRawJob] = []
        warnings: list[str] = []
        pages_fetched = 0
        last_http_status: int | None = None
        seen_paths: set[str] = set()
        partial_reason: str | None = None
        details_ok = True
        detail_budget_left = self.detail_budget
        details_deferred = 0
        detail_rate_limit_note: str | None = None

        offset = 0
        total: int | None = None
        search_queries = (
            list(self.search_texts)
            if self.search_texts
            else (["India"] if target.india_first else [""])
        )
        first_search_text = search_queries[0]

        for search_text in search_queries:
            offset = 0
            total = None
            while pages_fetched < self.max_pages:
                res = await client.post(
                    endpoint,
                    json={
                        "appliedFacets": {},
                        "limit": self.page_size,
                        "offset": offset,
                        "searchText": search_text,
                    },
                    headers=post_headers,
                )
                last_http_status = res.status_code

                parsed, err_status, err_msg = parse_json_api_response(res)
                if res.status_code == 429 and err_status is not None:
                    err_status = DiscoveryStatus.BLOCKED
                    err_msg = f"Workday rate-limited (HTTP 429) on {endpoint}"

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
                            http_status=last_http_status,
                            error_details=err_msg,
                            source_coverage=SourceCoverage.NONE,
                        )
                    partial_reason = f"Workday pagination interrupted at offset {offset}: {err_msg}"
                    break

                if not isinstance(parsed, dict) or not isinstance(parsed.get("jobPostings"), list):
                    msg = f"Unexpected Workday JSON structure at offset {offset}: expected 'jobPostings' list"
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
                            http_status=last_http_status,
                            error_details=msg,
                            source_coverage=SourceCoverage.NONE,
                        )
                    partial_reason = msg
                    break

                pages_fetched += 1
                postings = parsed["jobPostings"]
                if isinstance(parsed.get("total"), int):
                    total = parsed["total"]

                if not postings:
                    break

                for item in postings:
                    if not isinstance(item, dict):
                        warnings.append("Skipped malformed non-object Workday posting")
                        continue

                    ext_path = str(item.get("externalPath") or "").strip()
                    if ext_path and ext_path in seen_paths:
                        continue
                    if ext_path:
                        seen_paths.add(ext_path)

                    if len(accumulated) >= self.max_jobs:
                        partial_reason = f"Stopped at configured max_jobs={self.max_jobs} cap (total={total})"
                        break

                    list_loc_text = str(item.get("locationsText") or "").strip()
                    if (
                        target.india_first
                        and list_loc_text
                        and not _MULTI_OR_GENERIC_LOC_RX.search(list_loc_text)
                        and not is_india_or_remote_india(locations=[list_loc_text])
                    ):
                        continue

                    list_title = str(item.get("title") or "").strip()
                    skip_detail = bool(list_title and _WORKDAY_SKIP_DETAIL_TITLE_RX.search(list_title))
                    already_known = bool(ext_path and ext_path in self.known_paths)
                    detail_info: dict[str, Any] | None = None
                    if self.fetch_details and ext_path and not skip_detail and not already_known:
                        if details_ok and detail_budget_left > 0:
                            detail_url = f"https://{host}/wday/cxs/{tenant}/{site}{ext_path}"
                            dres = await client.get(detail_url, headers={"Accept": "application/json"})
                            dparsed, derr_status, derr_msg = parse_json_api_response(dres)
                            if dres.status_code == 429 or derr_status == DiscoveryStatus.BLOCKED:
                                details_ok = False
                                details_deferred += 1
                                detail_rate_limit_note = (
                                    f"Workday detail rate-limited (HTTP {dres.status_code}); "
                                    "kept listing-only rows"
                                )
                                warnings.append(detail_rate_limit_note)
                            elif derr_status is None and isinstance(dparsed, dict):
                                detail_budget_left -= 1
                                maybe_info = dparsed.get("jobPostingInfo")
                                if isinstance(maybe_info, dict):
                                    detail_info = maybe_info
                            else:
                                warnings.append(f"Workday detail failed for {ext_path}: {derr_msg}")
                        else:
                            details_deferred += 1

                    joined_loc, country_code, loc_list = _extract_workday_locations(item, detail_info)
                    if target.india_first and not is_india_or_remote_india(
                        country_code=country_code,
                        locations=loc_list,
                        workplace_text=joined_loc,
                    ):
                        continue

                    accumulated.append(
                        _map_workday_job(
                            item,
                            detail_info,
                            host=host,
                            tenant=tenant,
                            site=site,
                            target=target,
                            source_endpoint=endpoint,
                        )
                    )

                if partial_reason:
                    break

                offset += len(postings)
                if total is not None and offset >= total:
                    break
                if len(postings) < self.page_size:
                    break
            else:
                if total is None or offset < total:
                    partial_reason = (
                        f"Reached configured max_pages={self.max_pages} cap "
                        f"(fetched offset={offset}, total={total})"
                    )
            if partial_reason or len(accumulated) >= self.max_jobs:
                break

        if details_deferred > 0:
            warnings.append(
                f"Deferred detail fetches for {details_deferred} listing(s) to respect Workday budget/rate limits"
            )

        if not partial_reason and detail_rate_limit_note:
            partial_reason = detail_rate_limit_note

        _ = first_search_text

        if partial_reason:
            warnings.append(partial_reason)
            return build_discovery_result(
                target,
                connector_name=self.connector_name,
                source_endpoint=endpoint,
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
            source_endpoint=endpoint,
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
