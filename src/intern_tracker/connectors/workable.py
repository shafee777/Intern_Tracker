"""Workable public V3/V2 job-board API connector (/api/v3/accounts/{slug}/jobs)."""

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

DEFAULT_WORKABLE_API_BASE = "https://apply.workable.com/api"


def _extract_workable_locations(item: dict[str, Any]) -> tuple[str | None, str | None, list[str]]:
    locs: list[str] = []
    country_code: str | None = None

    def _fmt(loc_obj: Any) -> str | None:
        if not isinstance(loc_obj, dict):
            return None
        nonlocal country_code
        cc = loc_obj.get("countryCode") or loc_obj.get("country")
        if not country_code and isinstance(cc, str) and cc.strip():
            country_code = cc.strip()
        return join_unique_locations(
            loc_obj.get("city"),
            loc_obj.get("region"),
            loc_obj.get("country"),
        )

    if primary := _fmt(item.get("location")):
        locs.append(primary)
    if isinstance(item.get("locations"), list):
        for entry in item["locations"]:
            if formatted := _fmt(entry):
                locs.append(formatted)

    return join_unique_locations(*locs), country_code, locs


def _combine_workable_description(detail: dict[str, Any] | None) -> str | None:
    if not isinstance(detail, dict):
        return None
    chunks: list[str] = []
    for key in ("description", "requirements", "benefits"):
        val = detail.get(key)
        if isinstance(val, str) and val.strip():
            chunks.append(val.strip())
    return "\n\n".join(chunks) if chunks else None


def _map_workable_job(
    item: dict[str, Any],
    detail: dict[str, Any] | None,
    *,
    slug: str,
    target: CompanyBoardTarget,
    source_endpoint: str,
) -> DiscoveredRawJob:
    shortcode = str(item.get("shortcode") or "").strip()
    raw_id = item.get("id") or shortcode
    external_id = str(raw_id).strip() if raw_id else None

    joined_loc, country_code, loc_list = _extract_workable_locations(item)
    dept_raw = item.get("department")
    dept = ", ".join(str(x).strip() for x in dept_raw if x) if isinstance(dept_raw, list) else (
        str(dept_raw).strip() if isinstance(dept_raw, str) and dept_raw.strip() else None
    )
    wp_raw = item.get("workplace") or ("Remote" if item.get("remote") is True else None)
    emp_raw = (detail.get("type") if isinstance(detail, dict) else None) or item.get("type")
    job_url = f"https://apply.workable.com/{slug}/j/{shortcode}/" if shortcode else target.careers_url

    merged = dict(item)
    if isinstance(detail, dict):
        merged["detail"] = detail

    return DiscoveredRawJob(
        company_id=target.company_id,
        source_provider="Workable",
        connector_name="workable_api",
        source_board_identifier=slug,
        source_scope=target.source_scope,
        external_job_id=external_id,
        original_title=item.get("title") if isinstance(item.get("title"), str) else None,
        original_description=_combine_workable_description(detail),
        original_location=joined_loc,
        department=dept,
        category=dept,
        employment_type_raw=str(emp_raw).strip() if emp_raw else None,
        workplace_raw=str(wp_raw).strip() if wp_raw else None,
        published_at=item.get("published"),
        original_job_url=job_url,
        application_url=job_url,
        source_url=source_endpoint,
        raw_payload=merged,
        extraction_metadata={
            "workable_slug": slug,
            "workable_shortcode": shortcode,
            "workable_country": country_code,
            "workable_locations": loc_list,
            "detail_fetched": detail is not None,
        },
    )


class WorkableConnector(JobBoardConnector):
    """Connector for Workable public V3 board API + V2 job detail API."""

    provider_name = "Workable"
    connector_name = "workable_api"

    def __init__(
        self,
        *,
        base_url: str = DEFAULT_WORKABLE_API_BASE,
        max_pages: int = 10,
        max_jobs: int = 250,
        fetch_details: bool = True,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.max_pages = max_pages
        self.max_jobs = max_jobs
        self.fetch_details = fetch_details

    async def fetch_jobs(
        self,
        target: CompanyBoardTarget,
        client: AsyncHttpClient,
    ) -> ConnectorDiscoveryResult:
        slug = (target.ats_identifier or "").strip()
        if not slug:
            return build_non_fetch_result(
                target,
                connector_name=self.connector_name,
                status=DiscoveryStatus.FAILED,
                error_details=f"Missing verified Workable board slug for '{target.company_name}'",
            )

        started_at = utcnow()
        t0 = time.monotonic()
        endpoint = f"{self.base_url}/v3/accounts/{slug}/jobs"
        accumulated: list[DiscoveredRawJob] = []
        warnings: list[str] = []
        pages_fetched = 0
        last_http_status: int | None = None
        seen_ids: set[str] = set()
        partial_reason: str | None = None

        token: str | None = None
        while pages_fetched < self.max_pages:
            payload: dict[str, Any] = {
                "query": "",
                "location": [],
                "department": [],
                "worktype": [],
                "remote": [],
            }
            if token:
                payload["token"] = token

            res = await client.post(
                endpoint,
                json=payload,
                headers={"Accept": "application/json", "Content-Type": "application/json"},
            )
            last_http_status = res.status_code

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
                        http_status=last_http_status,
                        error_details=err_msg,
                        source_coverage=SourceCoverage.NONE,
                    )
                partial_reason = f"Workable pagination interrupted on page {pages_fetched + 1}: {err_msg}"
                break

            if not isinstance(parsed, dict) or not isinstance(parsed.get("results"), list):
                msg = f"Unexpected Workable JSON structure on page {pages_fetched + 1}: expected 'results' list"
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
            items = parsed["results"]
            if not items:
                break

            for item in items:
                if not isinstance(item, dict):
                    warnings.append("Skipped malformed non-object Workable item")
                    continue

                ext_id = str(item.get("id") or item.get("shortcode") or "").strip()
                if ext_id and ext_id in seen_ids:
                    continue
                if ext_id:
                    seen_ids.add(ext_id)

                joined_loc, cc, loc_list = _extract_workable_locations(item)
                if target.india_first and not is_india_or_remote_india(
                    country_code=cc,
                    locations=loc_list,
                    workplace_text=str(item.get("workplace") or ""),
                ):
                    continue

                if len(accumulated) >= self.max_jobs:
                    partial_reason = f"Stopped at configured max_jobs={self.max_jobs} cap"
                    break

                detail_payload: dict[str, Any] | None = None
                shortcode = str(item.get("shortcode") or "").strip()
                if self.fetch_details and shortcode:
                    detail_url = f"{self.base_url}/v2/accounts/{slug}/jobs/{shortcode}"
                    dres = await client.get(detail_url, headers={"Accept": "application/json"})
                    dparsed, derr_status, derr_msg = parse_json_api_response(dres)
                    if derr_status is None and isinstance(dparsed, dict):
                        detail_payload = dparsed
                    else:
                        warnings.append(f"Workable detail failed for {shortcode}: {derr_msg}")
                        if derr_status == DiscoveryStatus.BLOCKED:
                            partial_reason = f"Workable detail blocked on {shortcode}: {derr_msg}"
                            break

                accumulated.append(
                    _map_workable_job(
                        item,
                        detail_payload,
                        slug=slug,
                        target=target,
                        source_endpoint=endpoint,
                    )
                )

            if partial_reason:
                break

            next_page = parsed.get("nextPage")
            if not isinstance(next_page, str) or not next_page.strip() or next_page == token:
                break
            token = next_page.strip()
        else:
            if token:
                partial_reason = f"Reached configured max_pages={self.max_pages} cap"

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
