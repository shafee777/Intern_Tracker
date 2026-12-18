"""SmartRecruiters public Postings API connector (/v1/companies/{id}/postings)."""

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
    should_fetch_detail_for_title,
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

DEFAULT_SMARTRECRUITERS_API_BASE = "https://api.smartrecruiters.com/v1/companies"


def _combine_sr_sections(detail_payload: dict[str, Any] | None) -> str | None:
    if not isinstance(detail_payload, dict):
        return None
    job_ad = detail_payload.get("jobAd")
    if not isinstance(job_ad, dict):
        return None
    sections = job_ad.get("sections")
    if not isinstance(sections, dict):
        return None
    chunks: list[str] = []
    for key in ("companyDescription", "jobDescription", "qualifications", "additionalInformation"):
        sec = sections.get(key)
        if isinstance(sec, dict):
            title = str(sec.get("title") or "").strip()
            text = str(sec.get("text") or "").strip()
            if text:
                chunks.append(f"<h3>{title}</h3>{text}" if title else text)
    return "\n".join(chunks) if chunks else None


def _extract_sr_location(loc: Any) -> tuple[str | None, str | None, str | None]:
    if not isinstance(loc, dict):
        return None, None, None
    full_loc = loc.get("fullLocation")
    city = loc.get("city")
    region = loc.get("region")
    country = loc.get("country")
    display = (
        str(full_loc).strip()
        if isinstance(full_loc, str) and full_loc.strip()
        else join_unique_locations(city, region, country)
    )
    wp_raw: str | None = None
    if loc.get("remote") is True:
        wp_raw = "Remote"
    elif loc.get("hybrid") is True:
        wp_raw = "Hybrid"
    cc = str(country).strip() if isinstance(country, str) and country.strip() else None
    return display, cc, wp_raw


def _map_sr_job(
    item: dict[str, Any],
    detail: dict[str, Any] | None,
    target: CompanyBoardTarget,
    source_endpoint: str,
) -> DiscoveredRawJob:
    raw_id = item.get("id")
    external_id = str(raw_id).strip() if raw_id is not None and str(raw_id).strip() else None

    display_loc, country_code, wp_raw = _extract_sr_location(item.get("location"))
    dept_obj = item.get("department")
    dept = str(dept_obj.get("label")).strip() if isinstance(dept_obj, dict) and dept_obj.get("label") else None
    func_obj = item.get("function")
    func_label = (
        str(func_obj.get("label")).strip() if isinstance(func_obj, dict) and func_obj.get("label") else None
    )
    emp_obj = item.get("typeOfEmployment")
    emp_raw = str(emp_obj.get("label")).strip() if isinstance(emp_obj, dict) and emp_obj.get("label") else None
    exp_obj = item.get("experienceLevel")
    exp_raw = str(exp_obj.get("label")).strip() if isinstance(exp_obj, dict) and exp_obj.get("label") else None

    apply_url = detail.get("applyUrl") if isinstance(detail, dict) else None
    posting_url = detail.get("postingUrl") if isinstance(detail, dict) else None
    fallback_url = f"https://jobs.smartrecruiters.com/{target.ats_identifier}/{external_id}" if external_id else None
    job_url = posting_url or apply_url or fallback_url

    merged_payload = dict(item)
    if isinstance(detail, dict):
        merged_payload["detail"] = detail

    return DiscoveredRawJob(
        company_id=target.company_id,
        source_provider="SmartRecruiters",
        connector_name="smartrecruiters_api",
        source_board_identifier=target.ats_identifier,
        source_scope=target.source_scope,
        external_job_id=external_id,
        original_title=item.get("name") if isinstance(item.get("name"), str) else None,
        original_description=_combine_sr_sections(detail),
        original_location=display_loc,
        department=dept,
        team=func_label,
        category=func_label or dept,
        employment_type_raw=emp_raw,
        experience_raw=exp_raw,
        workplace_raw=wp_raw,
        published_at=item.get("releasedDate"),
        original_job_url=job_url if isinstance(job_url, str) else None,
        application_url=apply_url if isinstance(apply_url, str) else (job_url if isinstance(job_url, str) else None),
        source_url=source_endpoint,
        raw_payload=merged_payload,
        extraction_metadata={
            "smartrecruiters_country": country_code,
            "smartrecruiters_uuid": item.get("uuid"),
            "detail_fetched": detail is not None,
        },
    )


class SmartRecruitersConnector(JobBoardConnector):
    """Connector for SmartRecruiters public Postings API."""

    provider_name = "SmartRecruiters"
    connector_name = "smartrecruiters_api"

    def __init__(
        self,
        *,
        base_url: str = DEFAULT_SMARTRECRUITERS_API_BASE,
        page_size: int = 100,
        max_pages: int = 10,
        max_jobs: int = 250,
        fetch_details: bool = True,
        detail_budget: int = 80,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.page_size = min(page_size, 100)
        self.max_pages = max_pages
        self.max_jobs = max_jobs
        self.fetch_details = fetch_details
        self.detail_budget = detail_budget

    def _build_list_url(self, company_id: str, offset: int, *, india_first: bool) -> str:
        url = f"{self.base_url}/{company_id}/postings?limit={self.page_size}&offset={offset}"
        if india_first:
            url += "&country=in"
        return url

    async def fetch_jobs(
        self,
        target: CompanyBoardTarget,
        client: AsyncHttpClient,
    ) -> ConnectorDiscoveryResult:
        company_slug = (target.ats_identifier or "").strip()
        if not company_slug:
            return build_non_fetch_result(
                target,
                connector_name=self.connector_name,
                status=DiscoveryStatus.FAILED,
                error_details=f"Missing verified SmartRecruiters identifier for '{target.company_name}'",
            )

        started_at = utcnow()
        t0 = time.monotonic()
        primary_endpoint = self._build_list_url(company_slug, 0, india_first=target.india_first)
        accumulated: list[DiscoveredRawJob] = []
        warnings: list[str] = []
        pages_fetched = 0
        last_http_status: int | None = None
        seen_ids: set[str] = set()
        partial_reason: str | None = None

        offset = 0
        total_found: int | None = None
        detail_budget_left = self.detail_budget

        while pages_fetched < self.max_pages:
            list_url = self._build_list_url(company_slug, offset, india_first=target.india_first)
            res = await client.get(list_url, headers={"Accept": "application/json"})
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
                partial_reason = f"Pagination interrupted at offset {offset}: {err_msg}"
                break

            if not isinstance(parsed, dict) or not isinstance(parsed.get("content"), list):
                msg = f"Unexpected SmartRecruiters JSON structure at offset {offset}: expected 'content' list"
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
                partial_reason = msg
                break

            pages_fetched += 1
            items = parsed["content"]
            if isinstance(parsed.get("totalFound"), int):
                total_found = parsed["totalFound"]

            if not items:
                break

            for item in items:
                if not isinstance(item, dict):
                    warnings.append("Skipped malformed SmartRecruiters entry")
                    continue

                pid = str(item.get("id") or "").strip()
                if pid and pid in seen_ids:
                    continue
                if pid:
                    seen_ids.add(pid)

                display_loc, cc, wp_raw = _extract_sr_location(item.get("location"))
                if target.india_first and not is_india_or_remote_india(
                    country_code=cc,
                    locations=[display_loc] if display_loc else [],
                    workplace_text=wp_raw,
                ):
                    continue

                if len(accumulated) >= self.max_jobs:
                    partial_reason = f"Stopped at configured max_jobs={self.max_jobs} cap (totalFound={total_found})"
                    break

                detail_payload: dict[str, Any] | None = None
                title_str = str(item.get("name") or "")
                if self.fetch_details and pid and should_fetch_detail_for_title(title_str, detail_budget_left):
                    detail_budget_left = max(0, detail_budget_left - 1)
                    detail_url = f"{self.base_url}/{company_slug}/postings/{pid}"
                    dres = await client.get(detail_url, headers={"Accept": "application/json"})
                    dparsed, derr_status, derr_msg = parse_json_api_response(dres)
                    if derr_status is None and isinstance(dparsed, dict):
                        detail_payload = dparsed
                    else:
                        warnings.append(f"Detail fetch failed for posting {pid}: {derr_msg}")
                        if derr_status == DiscoveryStatus.BLOCKED:
                            partial_reason = f"Detail endpoint blocked on posting {pid}: {derr_msg}"
                            break

                accumulated.append(_map_sr_job(item, detail_payload, target, list_url))

            if partial_reason:
                break

            offset += len(items)
            if total_found is not None and offset >= total_found:
                break
            if len(items) < self.page_size:
                break
        else:
            if total_found is None or offset < total_found:
                partial_reason = (
                    f"Reached configured max_pages={self.max_pages} cap "
                    f"(fetched offset={offset}, totalFound={total_found})"
                )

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
