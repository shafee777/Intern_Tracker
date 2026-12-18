"""Amazon Jobs public JSON API connector (https://www.amazon.jobs/en/search.json)."""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlencode

from intern_tracker.connectors.base import (
    JobBoardConnector,
    build_discovery_result,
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

DEFAULT_AMAZON_JOBS_ENDPOINT = "https://www.amazon.jobs/en/search.json"


def _parse_amazon_date(raw: Any) -> str | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    for fmt in ("%B %d, %Y", "%b %d, %Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=timezone.utc).isoformat()
        except ValueError:
            continue
    return text


def _build_amazon_description(item: dict[str, Any]) -> str | None:
    sections: list[str] = []
    for label, key in (
        (None, "description"),
        ("Basic Qualifications", "basic_qualifications"),
        ("Preferred Qualifications", "preferred_qualifications"),
    ):
        val = item.get(key)
        if isinstance(val, str) and val.strip():
            sections.append(f"<h3>{label}</h3>\n{val.strip()}" if label else val.strip())
    return "\n\n".join(sections) if sections else None


def _extract_amazon_locations(item: dict[str, Any]) -> tuple[str | None, str | None, list[str]]:
    locs: list[str] = []
    norm_loc = item.get("normalized_location")
    if isinstance(norm_loc, str) and norm_loc.strip():
        locs.append(norm_loc.strip())
    raw_loc = item.get("location")
    if isinstance(raw_loc, str) and raw_loc.strip() and raw_loc.strip() not in locs:
        locs.append(raw_loc.strip())
    country_code = item.get("country_code")
    cc = str(country_code).strip() if isinstance(country_code, str) and country_code.strip() else None
    return join_unique_locations(*locs), cc, locs


def _map_amazon_job(
    item: dict[str, Any],
    *,
    target: CompanyBoardTarget,
    source_endpoint: str,
) -> DiscoveredRawJob:
    raw_id = item.get("id_icims") or item.get("id")
    external_id = str(raw_id).strip() if raw_id is not None and str(raw_id).strip() else None
    joined_loc, cc, loc_list = _extract_amazon_locations(item)

    job_path = item.get("job_path")
    if isinstance(job_path, str) and job_path.strip():
        job_url = (
            job_path.strip()
            if job_path.strip().startswith("http")
            else f"https://www.amazon.jobs{job_path.strip()}"
        )
    elif external_id:
        job_url = f"https://www.amazon.jobs/en/jobs/{external_id}"
    else:
        job_url = target.careers_url or "https://www.amazon.jobs/en/"

    apply_url = item.get("url_next_step")
    emp_raw = item.get("job_schedule_type")
    if item.get("is_intern") is True and "intern" not in str(emp_raw or "").lower():
        emp_raw = f"Intern / {emp_raw}" if emp_raw else "Internship"

    dept = item.get("job_family") or item.get("job_category") or item.get("business_category")

    return DiscoveredRawJob(
        company_id=target.company_id,
        source_provider="Amazon",
        connector_name="amazon_jobs_api",
        source_board_identifier=target.ats_identifier or "amazon",
        source_scope=target.source_scope,
        external_job_id=external_id,
        original_title=item.get("title").strip() if isinstance(item.get("title"), str) else None,
        original_description=_build_amazon_description(item),
        original_location=joined_loc,
        department=str(dept).strip() if isinstance(dept, str) and dept.strip() else None,
        category=str(item.get("job_category")).strip() if isinstance(item.get("job_category"), str) else None,
        employment_type_raw=str(emp_raw).strip() if isinstance(emp_raw, str) and emp_raw.strip() else None,
        published_at=_parse_amazon_date(item.get("posted_date")),
        original_job_url=job_url,
        application_url=apply_url.strip() if isinstance(apply_url, str) and apply_url.strip() else job_url,
        source_url=source_endpoint,
        raw_payload=dict(item),
        extraction_metadata={
            "amazon_country_code": cc,
            "amazon_locations": loc_list,
            "is_intern": item.get("is_intern"),
            "university_job": item.get("university_job"),
            "company_entity": item.get("company_name"),
        },
    )


class AmazonJobsConnector(JobBoardConnector):
    """Connector for Amazon Jobs public search.json feed."""

    provider_name = "Amazon"
    connector_name = "amazon_jobs_api"

    def __init__(
        self,
        *,
        endpoint: str = DEFAULT_AMAZON_JOBS_ENDPOINT,
        page_size: int = 100,
        max_pages: int = 25,
        max_jobs: int = 2500,
    ) -> None:
        self.endpoint = endpoint
        self.page_size = page_size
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
        offset = 0
        total_hits: int | None = None
        last_status: int | None = None
        partial_reason: str | None = None

        base_params: list[tuple[str, str]] = [("result_limit", str(self.page_size)), ("sort", "recent")]
        if target.india_first:
            base_params.append(("normalized_country_code[]", "IND"))

        first_endpoint = f"{self.endpoint}?{urlencode(base_params + [('offset', '0')])}"

        while pages_fetched < self.max_pages:
            query_url = f"{self.endpoint}?{urlencode(base_params + [('offset', str(offset))])}"
            res = await client.get(query_url, headers={"Accept": "application/json"})
            last_status = res.status_code

            parsed, err_status, err_msg = parse_json_api_response(res)
            if err_status is not None:
                if pages_fetched == 0:
                    return build_discovery_result(
                        target,
                        connector_name=self.connector_name,
                        source_endpoint=query_url,
                        status=err_status,
                        raw_jobs=[],
                        started_at=started_at,
                        duration_ms=int((time.monotonic() - t0) * 1000),
                        pages_fetched=0,
                        http_status=last_status,
                        error_details=err_msg,
                        source_coverage=SourceCoverage.NONE,
                    )
                partial_reason = f"Amazon Jobs pagination interrupted at offset={offset}: {err_msg}"
                break

            items = parsed.get("jobs") if isinstance(parsed, dict) else None
            if not isinstance(items, list):
                msg = f"Unexpected Amazon Jobs JSON structure at offset={offset}"
                if pages_fetched == 0:
                    return build_discovery_result(
                        target,
                        connector_name=self.connector_name,
                        source_endpoint=query_url,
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
            if isinstance(parsed.get("hits"), int):
                total_hits = parsed["hits"]

            if not items:
                break

            for item in items:
                if not isinstance(item, dict):
                    warnings.append("Skipped malformed non-object Amazon job item")
                    continue
                ext_id = str(item.get("id_icims") or item.get("id") or "").strip()
                if ext_id and ext_id in seen_ids:
                    continue
                if ext_id:
                    seen_ids.add(ext_id)
                if len(raw_jobs) >= self.max_jobs:
                    partial_reason = f"Stopped at configured max_jobs={self.max_jobs} cap (hits={total_hits})"
                    break
                joined_loc, cc, loc_list = _extract_amazon_locations(item)
                if target.india_first and (loc_list or cc) and not is_india_or_remote_india(
                    country_code=cc,
                    locations=loc_list,
                    workplace_text=joined_loc,
                ):
                    continue
                raw_jobs.append(_map_amazon_job(item, target=target, source_endpoint=query_url))

            if partial_reason:
                break

            offset += len(items)
            if total_hits is not None and offset >= total_hits:
                break

        if (
            partial_reason is None
            and pages_fetched >= self.max_pages
            and total_hits is not None
            and offset < total_hits
        ):
            partial_reason = f"Reached configured max_pages={self.max_pages} cap (hits={total_hits})"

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
