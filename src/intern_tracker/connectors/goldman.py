"""Goldman Sachs Higher Careers GraphQL connector (api-higher.gs.com/gateway/api/v1/graphql)."""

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

DEFAULT_GOLDMAN_GRAPHQL_URL = "https://api-higher.gs.com/gateway/api/v1/graphql"
DEFAULT_EXPERIENCES = ["PROFESSIONAL", "EARLY_CAREER", "CAMPUS"]

_GET_ROLES_QUERY = """
query GetRoles($searchQueryInput: RoleSearchQueryInput!) {
  roleSearch(searchQueryInput: $searchQueryInput) {
    totalCount
    items {
      roleId
      corporateTitle
      jobTitle
      jobFunction
      division
      status
      jobType {
        code
        description
      }
      locations {
        primary
        country
        state
        city
      }
      externalSource {
        sourceId
      }
    }
  }
}
"""

_GET_ROLE_DETAIL_QUERY = """
query GetRoleById($externalSourceId: String!, $externalSourceFetch: Boolean) {
  role(externalSourceId: $externalSourceId, externalSourceFetch: $externalSourceFetch) {
    roleId
    descriptionHtml
    skillset
    externalSource {
      externalApplicationUrl
      sourceId
    }
  }
}
"""

_SENIOR_TITLE_SKIP_RX = re.compile(
    r"(?<![a-z0-9])(?:managing\s+director|vice\s+president|\bvp\b|\bsvp\b|\bed\b|executive\s+director)(?![a-z0-9])",
    re.IGNORECASE,
)


def _format_gs_locations(raw_locs: Any) -> tuple[str | None, list[str]]:
    locs: list[str] = []
    if not isinstance(raw_locs, list):
        return None, locs
    for entry in raw_locs:
        if not isinstance(entry, dict):
            continue
        parts = [
            str(entry.get(k)).strip()
            for k in ("city", "state", "country")
            if isinstance(entry.get(k), str) and str(entry.get(k)).strip()
        ]
        if parts:
            formatted = ", ".join(parts)
            if formatted not in locs:
                locs.append(formatted)
    return join_unique_locations(*locs), locs


class GoldmanSachsConnector(JobBoardConnector):
    """Connector for Goldman Sachs public Higher GraphQL API."""

    provider_name = "Goldman Sachs"
    connector_name = "goldman_higher_graphql"

    def __init__(
        self,
        *,
        endpoint: str = DEFAULT_GOLDMAN_GRAPHQL_URL,
        page_size: int = 50,
        max_pages: int = 20,
        max_jobs: int = 500,
        fetch_details: bool = True,
        detail_budget: int = 60,
    ) -> None:
        self.endpoint = endpoint
        self.page_size = page_size
        self.max_pages = max_pages
        self.max_jobs = max_jobs
        self.fetch_details = fetch_details
        self.detail_budget = detail_budget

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
        page_num = 0
        total_count: int | None = None
        last_status: int | None = None
        partial_reason: str | None = None
        details_fetched = 0

        filters: list[dict[str, Any]] = []
        if target.india_first:
            filters.append({"filterCategoryType": "LOCATION", "filters": [{"filter": "India"}]})

        while pages_fetched < self.max_pages:
            payload = {
                "operationName": "GetRoles",
                "variables": {
                    "searchQueryInput": {
                        "page": {"pageSize": self.page_size, "pageNumber": page_num},
                        "sort": {"sortStrategy": "RELEVANCE", "sortOrder": "DESC"},
                        "filters": filters,
                        "experiences": DEFAULT_EXPERIENCES,
                        "searchTerm": "",
                    }
                },
                "query": _GET_ROLES_QUERY,
            }
            res = await client.post(self.endpoint, json=payload, headers={"Accept": "application/json"})
            last_status = res.status_code
            parsed, err_status, err_msg = parse_json_api_response(res)
            if err_status is not None:
                if pages_fetched == 0:
                    return build_discovery_result(
                        target,
                        connector_name=self.connector_name,
                        source_endpoint=self.endpoint,
                        status=err_status,
                        raw_jobs=[],
                        started_at=started_at,
                        duration_ms=int((time.monotonic() - t0) * 1000),
                        pages_fetched=0,
                        http_status=last_status,
                        error_details=err_msg,
                        source_coverage=SourceCoverage.NONE,
                    )
                partial_reason = f"Goldman GraphQL interrupted on page={page_num}: {err_msg}"
                break

            rs = (parsed.get("data") or {}).get("roleSearch") if isinstance(parsed, dict) else None
            items = rs.get("items") if isinstance(rs, dict) else None
            if not isinstance(items, list):
                msg = f"Unexpected Goldman GraphQL structure on page={page_num}"
                if pages_fetched == 0:
                    return build_discovery_result(
                        target,
                        connector_name=self.connector_name,
                        source_endpoint=self.endpoint,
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
            if isinstance(rs.get("totalCount"), int):
                total_count = rs["totalCount"]
            if not items:
                break

            for item in items:
                if not isinstance(item, dict):
                    continue
                ext_src = item.get("externalSource") if isinstance(item.get("externalSource"), dict) else {}
                source_id = str(ext_src.get("sourceId") or "").strip()
                role_id = str(item.get("roleId") or "").strip()
                ext_id = source_id or role_id
                if ext_id and ext_id in seen_ids:
                    continue
                if ext_id:
                    seen_ids.add(ext_id)
                if len(raw_jobs) >= self.max_jobs:
                    partial_reason = f"Stopped at configured max_jobs={self.max_jobs} cap (total={total_count})"
                    break

                joined_loc, loc_list = _format_gs_locations(item.get("locations"))
                if target.india_first and loc_list and not is_india_or_remote_india(
                    locations=loc_list,
                    workplace_text=joined_loc,
                ):
                    continue

                title = str(item.get("jobTitle") or "").strip() or None
                corp_title = str(item.get("corporateTitle") or "").strip()
                desc_html: str | None = None
                app_url: str | None = None

                is_senior_only = bool(
                    (title and _SENIOR_TITLE_SKIP_RX.search(title))
                    or (corp_title and _SENIOR_TITLE_SKIP_RX.search(corp_title))
                )
                if self.fetch_details and source_id and not is_senior_only and details_fetched < self.detail_budget:
                    details_fetched += 1
                    dres = await client.post(
                        self.endpoint,
                        json={
                            "operationName": "GetRoleById",
                            "variables": {"externalSourceId": source_id, "externalSourceFetch": True},
                            "query": _GET_ROLE_DETAIL_QUERY,
                        },
                        headers={"Accept": "application/json"},
                    )
                    dparsed, d_err, _ = parse_json_api_response(dres)
                    if d_err is None and isinstance(dparsed, dict):
                        role_det = (dparsed.get("data") or {}).get("role")
                        if isinstance(role_det, dict):
                            if isinstance(role_det.get("descriptionHtml"), str):
                                desc_html = role_det["descriptionHtml"]
                            dsrc = role_det.get("externalSource")
                            if isinstance(dsrc, dict) and isinstance(dsrc.get("externalApplicationUrl"), str):
                                app_url = dsrc["externalApplicationUrl"].strip() or None

                job_url = f"https://higher.gs.com/roles/{source_id or role_id}"
                jtype = item.get("jobType") if isinstance(item.get("jobType"), dict) else {}
                raw_jobs.append(
                    DiscoveredRawJob(
                        company_id=target.company_id,
                        source_provider="Goldman Sachs",
                        connector_name=self.connector_name,
                        source_board_identifier="higher.gs.com",
                        source_scope=target.source_scope,
                        external_job_id=ext_id or None,
                        original_title=title,
                        original_description=desc_html,
                        original_location=joined_loc,
                        department=str(item.get("division")).strip() if item.get("division") else None,
                        category=str(item.get("jobFunction")).strip() if item.get("jobFunction") else None,
                        employment_type_raw=(
                            str(jtype.get("description") or jtype.get("code") or "").strip() or None
                        ),
                        published_at=None,
                        original_job_url=job_url,
                        application_url=app_url or job_url,
                        source_url=self.endpoint,
                        raw_payload=dict(item),
                        extraction_metadata={
                            "corporate_title": corp_title or None,
                            "detail_fetched": desc_html is not None,
                        },
                    )
                )

            if partial_reason:
                break
            fetched_total = (page_num + 1) * self.page_size
            if total_count is not None and fetched_total >= total_count:
                break
            page_num += 1

        if (
            partial_reason is None
            and pages_fetched >= self.max_pages
            and total_count is not None
            and (page_num + 1) * self.page_size < total_count
        ):
            partial_reason = f"Reached configured max_pages={self.max_pages} cap (total={total_count})"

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
            source_endpoint=self.endpoint,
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
