"""SAP SuccessFactors RMK public careers HTML connector (/search/?q=&locationsearch=)."""

from __future__ import annotations

import html
import re
import time
from datetime import datetime, timezone
from urllib.parse import quote_plus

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

_ID_FROM_PATH_RX = re.compile(r"/(\d+)/?$")


def _parse_rmk_date(raw: str | None) -> str | None:
    if not raw or not raw.strip():
        return None
    text = raw.strip()
    for fmt in ("%b %d, %Y", "%B %d, %Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=timezone.utc).isoformat()
        except ValueError:
            continue
    return None


def _extract_rmk_detail_description(html_text: str) -> str | None:
    soup = BeautifulSoup(html_text, "lxml")
    node = soup.find(class_=re.compile(r"jobdescription", re.I))
    if node is None:
        return None
    return str(node)


class SAPSuccessFactorsConnector(JobBoardConnector):
    """Connector for SAP SuccessFactors RMK / Career Site Builder public search tables."""

    provider_name = "SAP SuccessFactors"
    connector_name = "sapsf_rmk_html"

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
        if not host:
            return build_non_fetch_result(
                target,
                connector_name=self.connector_name,
                status=DiscoveryStatus.UNSUPPORTED,
                error_details=(
                    f"Missing verified RMK careers host for '{target.company_name}' "
                    "(stateful *.sapsf.com CSB/RCM portals require session/CSRF tokens; skipping without bypass)"
                ),
            )

        started_at = utcnow()
        t0 = time.monotonic()
        loc_q = "&locationsearch=India" if target.india_first else ""
        first_endpoint = f"https://{host}/search/?q={loc_q}&startrow=0"

        raw_jobs: list[DiscoveredRawJob] = []
        warnings: list[str] = []
        seen_ids: set[str] = set()
        pages_fetched = 0
        startrow = 0
        last_status: int | None = None
        partial_reason: str | None = None

        while pages_fetched < self.max_pages:
            endpoint = f"https://{host}/search/?q={loc_q}&startrow={startrow}"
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
                partial_reason = f"SAPSF RMK interrupted at startrow={startrow}: {res.error}"
                break

            block_reason = detect_access_block(res.status_code, res.text)
            if block_reason or res.status_code in {401, 403, 429}:
                err = block_reason or f"HTTP {res.status_code} blocked on RMK portal"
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
                msg = f"HTTP {res.status_code} from RMK portal"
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
            rows = soup.select("tr.data-row")
            pages_fetched += 1
            if not rows:
                break

            new_on_page = 0
            for tr in rows:
                link = tr.select_one("a.jobTitle-link")
                if link is None:
                    continue
                href = str(link.get("href") or "").strip()
                title = html.unescape(link.get_text(" ", strip=True))
                id_m = _ID_FROM_PATH_RX.search(href)
                ext_id = id_m.group(1) if id_m else href
                if ext_id and ext_id in seen_ids:
                    continue
                if ext_id:
                    seen_ids.add(ext_id)
                new_on_page += 1
                if len(raw_jobs) >= self.max_jobs:
                    partial_reason = f"Stopped at configured max_jobs={self.max_jobs} cap"
                    break

                loc_el = tr.select_one("td.colLocation span.jobLocation") or tr.select_one("span.jobLocation")
                loc_text = loc_el.get_text(" ", strip=True) if loc_el else ""
                if target.india_first and loc_text and not is_india_or_remote_india(locations=[loc_text]):
                    continue

                fac_el = tr.select_one("td.colFacility span.jobFacility") or tr.select_one("span.jobFacility")
                dept = html.unescape(fac_el.get_text(" ", strip=True)) if fac_el else None
                date_el = tr.select_one("td.colDate span.jobDate") or tr.select_one("span.jobDate")
                posted_iso = _parse_rmk_date(date_el.get_text(" ", strip=True) if date_el else None)

                job_url = href if href.startswith("http") else f"https://{host}{href}"
                desc: str | None = None
                if self.fetch_details and href:
                    dres = await client.get(job_url, headers={"Accept": "text/html,application/xhtml+xml"})
                    if not dres.error and dres.status_code == 200:
                        desc = _extract_rmk_detail_description(dres.text)

                raw_jobs.append(
                    DiscoveredRawJob(
                        company_id=target.company_id,
                        source_provider="SAP SuccessFactors",
                        connector_name="sapsf_rmk_html",
                        source_board_identifier=target.ats_identifier or host,
                        source_scope=target.source_scope,
                        external_job_id=ext_id or quote_plus(title),
                        original_title=title or None,
                        original_description=desc,
                        original_location=join_unique_locations(loc_text) if loc_text else None,
                        department=dept or None,
                        category=dept or None,
                        published_at=posted_iso,
                        original_job_url=job_url,
                        application_url=job_url,
                        source_url=endpoint,
                        raw_payload={"title": title, "href": href, "location": loc_text, "facility": dept},
                        extraction_metadata={"sapsf_rmk_host": host, "detail_fetched": desc is not None},
                    )
                )

            if partial_reason or new_on_page == 0 or len(rows) < 25:
                break
            startrow += len(rows)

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
