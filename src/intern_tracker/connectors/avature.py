"""Avature SSR careers portal connector (/SearchJobs/India & /JobDetail/...)."""

from __future__ import annotations

import html
import re
import time
from urllib.parse import urlencode

from bs4 import BeautifulSoup

from intern_tracker.connectors.base import (
    JobBoardConnector,
    build_discovery_result,
    build_non_fetch_result,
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

_AVATURE_ID_RX = re.compile(r"/JobDetail/(?:[^/]+/)?(\d+)")
_AVATURE_SKIP_DETAIL_TITLE_RX = re.compile(
    r"(?<![a-z0-9])(?:"
    r"director|vice\s+president|\bvp\b|\bsvp\b|\bevp\b|chief\b|"
    r"principal\b|distinguished|fellow|sr\.?\s+manager|senior\s+manager|"
    r"section\s+manager|program\s+manager|project\s+manager|"
    r"staff\s+(?:software|engineer|scientist|data|sre|security)"
    r")(?![a-z0-9])",
    re.I,
)


def _extract_avature_detail_description(html_text: str) -> str | None:
    soup = BeautifulSoup(html_text, "lxml")
    for sel in ("div.article__content", "div.job__description", "section.section--content", "main"):
        node = soup.select_one(sel)
        if node and len(node.get_text(" ", strip=True)) > 80:
            return str(node)
    return None


class AvatureConnector(JobBoardConnector):
    """Connector for Avature SSR career portals."""

    provider_name = "Avature"
    connector_name = "avature_ssr"

    def __init__(
        self,
        *,
        max_pages: int = 10,
        max_jobs: int = 150,
        fetch_details: bool = True,
    ) -> None:
        self.max_pages = max_pages
        self.max_jobs = max_jobs
        self.fetch_details = fetch_details

    async def fetch_jobs(
        self,
        target: CompanyBoardTarget,
        client: AsyncHttpClient,
    ) -> ConnectorDiscoveryResult:
        host = (target.board_host or "").strip()
        prefix = (target.board_site or "/careers").rstrip("/")
        if not host:
            return build_non_fetch_result(
                target,
                connector_name=self.connector_name,
                status=DiscoveryStatus.UNSUPPORTED,
                error_details=f"Missing verified Avature host for '{target.company_name}'",
            )

        started_at = utcnow()
        t0 = time.monotonic()
        loc_seg = "/SearchJobs/India" if target.india_first else "/SearchJobs"
        first_endpoint = f"https://{host}{prefix}{loc_seg}?jobOffset=0"

        raw_jobs: list[DiscoveredRawJob] = []
        warnings: list[str] = []
        seen_ids: set[str] = set()
        pages_fetched = 0
        offset = 0
        last_status: int | None = None
        partial_reason: str | None = None

        while pages_fetched < self.max_pages:
            endpoint = f"https://{host}{prefix}{loc_seg}?{urlencode({'jobOffset': offset})}"
            res = await client.get(endpoint, headers={"Accept": "text/html,application/xhtml+xml"})
            last_status = res.status_code

            if res.error:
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
                        http_status=last_status,
                        error_details=res.error,
                        source_coverage=SourceCoverage.NONE,
                    )
                partial_reason = f"Avature pagination interrupted at jobOffset={offset}: {res.error}"
                break

            block_reason = detect_access_block(res.status_code, res.text)
            if block_reason or res.status_code in {401, 403, 429}:
                err = block_reason or f"HTTP {res.status_code} blocked on Avature portal"
                if pages_fetched == 0:
                    return build_discovery_result(
                        target,
                        connector_name=self.connector_name,
                        source_endpoint=endpoint,
                        status=DiscoveryStatus.BLOCKED,
                        raw_jobs=[],
                        started_at=started_at,
                        duration_ms=int((time.monotonic() - t0) * 1000),
                        pages_fetched=0,
                        http_status=last_status,
                        error_details=err,
                        source_coverage=SourceCoverage.NONE,
                    )
                partial_reason = err
                break

            if res.status_code >= 400:
                msg = f"HTTP {res.status_code} from Avature portal"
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
                        http_status=last_status,
                        error_details=msg,
                        source_coverage=SourceCoverage.NONE,
                    )
                partial_reason = msg
                break

            soup = BeautifulSoup(res.text, "lxml")
            articles = soup.select("article.article--result")
            pages_fetched += 1
            if not articles:
                break

            new_on_page = 0
            for art in articles:
                link = art.select_one('h3 a[href*="JobDetail"], a.link[href*="JobDetail"]')
                if link is None:
                    continue
                href = str(link.get("href") or "").strip()
                title = html.unescape(link.get_text(" ", strip=True))
                id_m = _AVATURE_ID_RX.search(href)
                ext_id = id_m.group(1) if id_m else href
                if ext_id in seen_ids:
                    continue
                seen_ids.add(ext_id)
                new_on_page += 1

                if len(raw_jobs) >= self.max_jobs:
                    partial_reason = f"Stopped at configured max_jobs={self.max_jobs} cap"
                    break

                loc_el = art.select_one("span.list-item-location")
                loc_text = html.unescape(loc_el.get_text(" ", strip=True)) if loc_el else ""
                if (
                    target.india_first
                    and loc_text
                    and "multiple" not in loc_text.lower()
                    and not is_india_or_remote_india(locations=[loc_text], workplace_text=loc_text)
                ):
                    continue

                fam_el = art.select_one("span.list-item-family")
                dept = html.unescape(fam_el.get_text(" ", strip=True)) if fam_el else None
                job_url = href if href.startswith("http") else f"https://{host}{href}"

                desc: str | None = None
                skip_detail = bool(title and _AVATURE_SKIP_DETAIL_TITLE_RX.search(title))
                if self.fetch_details and not skip_detail:
                    dres = await client.get(job_url, headers={"Accept": "text/html,application/xhtml+xml"})
                    if not dres.error and dres.status_code == 200:
                        desc = _extract_avature_detail_description(dres.text)

                raw_jobs.append(
                    DiscoveredRawJob(
                        company_id=target.company_id,
                        source_provider="Avature",
                        connector_name="avature_ssr",
                        source_board_identifier=target.ats_identifier or host,
                        source_scope=target.source_scope,
                        external_job_id=ext_id,
                        original_title=title or None,
                        original_description=desc,
                        original_location=join_unique_locations(loc_text) if loc_text else None,
                        department=dept or None,
                        category=dept or None,
                        original_job_url=job_url,
                        application_url=job_url,
                        source_url=endpoint,
                        raw_payload={"title": title, "href": href, "location": loc_text, "family": dept},
                        extraction_metadata={"avature_host": host, "detail_fetched": desc is not None},
                    )
                )

            if partial_reason or new_on_page == 0:
                break
            offset += len(articles)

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
