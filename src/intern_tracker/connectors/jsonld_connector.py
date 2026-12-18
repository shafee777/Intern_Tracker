"""Generic robots.txt-compliant Schema.org JSON-LD JobPosting connector."""

from __future__ import annotations

import hashlib
import time

from intern_tracker.connectors.base import (
    JobBoardConnector,
    build_discovery_result,
    build_non_fetch_result,
    is_india_or_remote_india,
    join_unique_locations,
    utcnow,
)
from intern_tracker.connectors.jsonld_adapter import crawl_jsonld_careers
from intern_tracker.connectors.schemas import (
    CompanyBoardTarget,
    ConnectorDiscoveryResult,
    DiscoveredRawJob,
    DiscoveryStatus,
    SourceCoverage,
)
from intern_tracker.http import AsyncHttpClient


class JsonLdCareersConnector(JobBoardConnector):
    """Connector wrapping crawl_jsonld_careers for verified public Schema.org sites."""

    provider_name = "JSON-LD"
    connector_name = "schema_org_jsonld"

    def __init__(self, *, max_pages: int = 30, max_jobs: int = 200) -> None:
        self.max_pages = max_pages
        self.max_jobs = max_jobs

    async def fetch_jobs(
        self,
        target: CompanyBoardTarget,
        client: AsyncHttpClient,
    ) -> ConnectorDiscoveryResult:
        start_url = (target.careers_url or "").strip()
        if not start_url and target.board_host:
            start_url = f"https://{target.board_host}/careers"
        if not start_url:
            return build_non_fetch_result(
                target,
                connector_name=self.connector_name,
                status=DiscoveryStatus.UNSUPPORTED,
                error_details=f"JSON-LD target '{target.company_name}' has no verified careers_url.",
            )

        started_at = utcnow()
        t0 = time.monotonic()
        crawled = await crawl_jsonld_careers(client, start_url, max_pages=self.max_pages)
        err = crawled.get("error")
        jobs = crawled.get("jobs") or []
        if err and not jobs:
            low = str(err).lower()
            status = (
                DiscoveryStatus.BLOCKED
                if any(k in low for k in ("403", "401", "429", "blocked", "captcha", "robots.txt"))
                else DiscoveryStatus.FAILED
            )
            return build_discovery_result(
                target,
                connector_name=self.connector_name,
                source_endpoint=start_url,
                status=status,
                raw_jobs=[],
                started_at=started_at,
                duration_ms=int((time.monotonic() - t0) * 1000),
                pages_fetched=int(crawled.get("pages_visited") or 0),
                error_details=str(err),
                source_coverage=SourceCoverage.NONE,
            )

        raw_jobs: list[DiscoveredRawJob] = []
        seen_ids: set[str] = set()
        for item in jobs:
            if not isinstance(item, dict):
                continue
            title = str(item.get("title") or "").strip() or None
            if not title:
                continue
            loc = str(item.get("location") or "").strip() or None
            if target.india_first and loc and not is_india_or_remote_india(
                locations=[loc],
                workplace_text=loc,
            ):
                continue
            job_url = str(item.get("url") or start_url).strip()
            ext_id = hashlib.sha1(f"{job_url}|{title}".encode("utf-8")).hexdigest()[:16]
            if ext_id in seen_ids:
                continue
            seen_ids.add(ext_id)
            if len(raw_jobs) >= self.max_jobs:
                break

            emp_raw = item.get("employment_type")
            if isinstance(emp_raw, list):
                emp_str = ", ".join(str(x).strip() for x in emp_raw if str(x).strip()) or None
            else:
                emp_str = str(emp_raw).strip() if emp_raw else None

            raw_jobs.append(
                DiscoveredRawJob(
                    company_id=target.company_id,
                    source_provider="JSON-LD",
                    connector_name=self.connector_name,
                    source_board_identifier=target.ats_identifier or target.board_host or start_url,
                    source_scope=target.source_scope,
                    external_job_id=ext_id,
                    original_title=title,
                    original_description=str(item.get("description") or "").strip() or None,
                    original_location=join_unique_locations(loc) if loc else None,
                    employment_type_raw=emp_str,
                    published_at=str(item.get("date_posted") or "").strip() or None,
                    original_job_url=job_url,
                    application_url=job_url,
                    source_url=start_url,
                    raw_payload=dict(item),
                )
            )

        status = DiscoveryStatus.SUCCESS if raw_jobs else DiscoveryStatus.EMPTY_SUCCESS
        return build_discovery_result(
            target,
            connector_name=self.connector_name,
            source_endpoint=start_url,
            status=status,
            raw_jobs=raw_jobs,
            started_at=started_at,
            duration_ms=int((time.monotonic() - t0) * 1000),
            pages_fetched=int(crawled.get("pages_visited") or 1),
            is_full_sync=not target.india_first,
            pagination_complete=True,
            source_coverage=SourceCoverage.FULL,
        )
