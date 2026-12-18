"""Atlassian official public careers SSR table connector (www.atlassian.com/company/careers/all-jobs)."""

from __future__ import annotations

import html
import re
import time

from bs4 import BeautifulSoup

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

DEFAULT_ATLASSIAN_ALL_JOBS_URL = "https://www.atlassian.com/company/careers/all-jobs"
_DETAILS_ID_RX = re.compile(r"/company/careers/details/(\d+)")
_SENIOR_TITLE_SKIP_RX = re.compile(
    r"(?<![a-z0-9])(?:director|vice\s+president|\bvp\b|principal|staff\b|senior\s+manager|executive\s+assistant)(?![a-z0-9])",
    re.IGNORECASE,
)


def _extract_atlassian_detail_desc(html_text: str) -> str | None:
    soup = BeautifulSoup(html_text, "lxml")
    meta = soup.find("meta", attrs={"name": "description"})
    meta_desc = str(meta.get("content") or "").strip() if meta else ""
    main = soup.select_one("main, article, [class*='job-details'], [class*='jobDescription']")
    body = main.get_text("\n", strip=True) if main else ""
    if body and len(body) > 120:
        return body[:12000]
    return meta_desc or None


class AtlassianConnector(JobBoardConnector):
    """Connector for Atlassian's unauthenticated SSR all-jobs directory."""

    provider_name = "Atlassian"
    connector_name = "atlassian_ssr_html"

    def __init__(
        self,
        *,
        endpoint: str = DEFAULT_ATLASSIAN_ALL_JOBS_URL,
        max_jobs: int = 500,
        fetch_details: bool = True,
        detail_budget: int = 25,
    ) -> None:
        self.endpoint = endpoint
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

        res = await client.get(self.endpoint, headers={"Accept": "text/html,application/xhtml+xml"})
        if res.error:
            return build_discovery_result(
                target,
                connector_name=self.connector_name,
                source_endpoint=self.endpoint,
                status=DiscoveryStatus.FAILED,
                raw_jobs=[],
                started_at=started_at,
                duration_ms=int((time.monotonic() - t0) * 1000),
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
                source_endpoint=self.endpoint,
                status=DiscoveryStatus.BLOCKED,
                raw_jobs=[],
                started_at=started_at,
                duration_ms=int((time.monotonic() - t0) * 1000),
                pages_fetched=0,
                http_status=res.status_code,
                error_details=block_reason or f"HTTP {res.status_code} blocked on Atlassian all-jobs",
                source_coverage=SourceCoverage.NONE,
            )

        if res.status_code >= 400:
            return build_discovery_result(
                target,
                connector_name=self.connector_name,
                source_endpoint=self.endpoint,
                status=DiscoveryStatus.FAILED,
                raw_jobs=[],
                started_at=started_at,
                duration_ms=int((time.monotonic() - t0) * 1000),
                pages_fetched=0,
                http_status=res.status_code,
                error_details=f"HTTP {res.status_code} from Atlassian all-jobs",
                source_coverage=SourceCoverage.NONE,
            )

        soup = BeautifulSoup(res.text, "lxml")
        raw_jobs: list[DiscoveredRawJob] = []
        seen_ids: set[str] = set()
        details_fetched = 0

        for tr in soup.select("tr"):
            link = tr.select_one('a[href*="/company/careers/details/"]')
            if link is None:
                continue
            href = str(link.get("href") or "").strip()
            title = html.unescape(link.get_text(" ", strip=True)).strip()
            if not href or not title:
                continue

            tds = [td.get_text(" ", strip=True) for td in tr.select("td")]
            loc_raw = tds[1] if len(tds) > 1 else ""
            # Atlassian SSR table renders Bengaluru as "Bengaluru or Remote" without ", India"
            loc_for_check = f"{loc_raw}, India" if "bengaluru" in loc_raw.lower() and "india" not in loc_raw.lower() else loc_raw
            if target.india_first and loc_for_check and not is_india_or_remote_india(
                locations=[loc_for_check],
                workplace_text=loc_for_check,
            ):
                continue

            id_m = _DETAILS_ID_RX.search(href)
            ext_id = id_m.group(1) if id_m else href
            if ext_id in seen_ids:
                continue
            seen_ids.add(ext_id)
            if len(raw_jobs) >= self.max_jobs:
                break

            job_url = href if href.startswith("http") else f"https://www.atlassian.com{href}"
            desc: str | None = None
            if (
                self.fetch_details
                and details_fetched < self.detail_budget
                and not _SENIOR_TITLE_SKIP_RX.search(title)
            ):
                details_fetched += 1
                dres = await client.get(job_url, headers={"Accept": "text/html,application/xhtml+xml"})
                if not dres.error and dres.status_code == 200 and not detect_access_block(dres.status_code, dres.text):
                    desc = _extract_atlassian_detail_desc(dres.text)

            raw_jobs.append(
                DiscoveredRawJob(
                    company_id=target.company_id,
                    source_provider="Atlassian",
                    connector_name=self.connector_name,
                    source_board_identifier="www.atlassian.com",
                    source_scope=target.source_scope,
                    external_job_id=ext_id,
                    original_title=title,
                    original_description=desc,
                    original_location=join_unique_locations(loc_for_check) if loc_for_check else None,
                    published_at=None,
                    original_job_url=job_url,
                    application_url=job_url,
                    source_url=self.endpoint,
                    raw_payload={"title": title, "location": loc_raw, "href": href},
                    extraction_metadata={"detail_fetched": desc is not None},
                )
            )

        status = DiscoveryStatus.SUCCESS if raw_jobs else DiscoveryStatus.EMPTY_SUCCESS
        return build_discovery_result(
            target,
            connector_name=self.connector_name,
            source_endpoint=self.endpoint,
            status=status,
            raw_jobs=raw_jobs,
            started_at=started_at,
            duration_ms=int((time.monotonic() - t0) * 1000),
            pages_fetched=1,
            http_status=res.status_code,
            is_full_sync=not target.india_first,
            pagination_complete=True,
            source_coverage=SourceCoverage.FULL,
        )
