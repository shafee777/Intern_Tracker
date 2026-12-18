"""JazzHR public career portal HTML + JSON-LD connector ({subdomain}.applytojob.com/apply)."""

from __future__ import annotations

import html
import json
import re
import time
from typing import Any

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

_JAZZHR_LINK_RX = re.compile(
    r'href=["\'](https?://[a-z0-9.-]+\.applytojob\.com/apply/([A-Za-z0-9]+)/([^"\'?#]+))["\']',
    re.I,
)
_JSON_LD_RX = re.compile(r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', re.DOTALL | re.I)
_TITLE_TAG_RX = re.compile(r'<title>(.*?)</title>', re.DOTALL | re.I)
_LOC_DIV_RX = re.compile(r'<div[^>]+title=["\']Location["\'][^>]*>(.*?)</div>', re.DOTALL | re.I)
_EMP_DIV_RX = re.compile(r'id=["\']resumator-job-employment["\'][^>]*>(.*?)</div>', re.DOTALL | re.I)
_DESC_DIV_RX = re.compile(
    r'<div[^>]+id=["\']job-description["\'][^>]*>(.*?)</div>\s*(?:<div|<aside|</section)',
    re.DOTALL | re.I,
)


def _strip_tags(raw: str | None) -> str:
    if not raw:
        return ""
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", raw))).strip()


def _extract_jobposting_ld(html_text: str) -> dict[str, Any] | None:
    for match in _JSON_LD_RX.finditer(html_text):
        try:
            obj = json.loads(match.group(1).strip(), strict=False)
        except Exception:
            continue
        if isinstance(obj, dict) and obj.get("@type") == "JobPosting":
            return obj
    return None


def _extract_jazz_location(posting: dict[str, Any] | None, html_text: str) -> tuple[str | None, str | None, list[str]]:
    locs: list[str] = []
    country: str | None = None
    if posting:
        raw_loc = posting.get("jobLocation")
        entries = raw_loc if isinstance(raw_loc, list) else ([raw_loc] if isinstance(raw_loc, dict) else [])
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            addr = entry.get("address") if isinstance(entry.get("address"), dict) else {}
            parts = [
                str(addr.get(k)).strip()
                for k in ("addressLocality", "addressRegion", "addressCountry")
                if isinstance(addr.get(k), str) and str(addr.get(k)).strip()
            ]
            if parts:
                label = ", ".join(parts)
                if label not in locs:
                    locs.append(label)
            if country is None and isinstance(addr.get("addressCountry"), str) and addr["addressCountry"].strip():
                country = addr["addressCountry"].strip()

    if not locs and (m_loc := _LOC_DIV_RX.search(html_text)):
        loc_txt = _strip_tags(m_loc.group(1))
        if loc_txt:
            locs.append(loc_txt)

    return join_unique_locations(*locs), country, locs


def _extract_jazz_title(posting: dict[str, Any] | None, html_text: str, slug: str) -> str | None:
    if posting and isinstance(posting.get("title"), str) and posting["title"].strip():
        return html.unescape(posting["title"]).strip()
    if m_title := _TITLE_TAG_RX.search(html_text):
        t = _strip_tags(m_title.group(1))
        if " - " in t:
            return t.split(" - ")[0].strip() or None
        if t:
            return t
    return slug.replace("-", " ").strip() or None


class JazzHRConnector(JobBoardConnector):
    """Connector for JazzHR public boards ({subdomain}.applytojob.com/apply)."""

    provider_name = "JazzHR"
    connector_name = "jazzhr_html"

    def __init__(self, *, max_jobs: int = 100) -> None:
        self.max_jobs = max_jobs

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
                error_details=f"Missing verified *.applytojob.com host for '{target.company_name}'",
            )

        started_at = utcnow()
        t0 = time.monotonic()
        endpoint = f"https://{host}/apply"

        res = await client.get(endpoint, headers={"Accept": "text/html,application/xhtml+xml"})
        duration_ms = int((time.monotonic() - t0) * 1000)

        if res.error:
            return build_discovery_result(
                target,
                connector_name=self.connector_name,
                source_endpoint=endpoint,
                status=DiscoveryStatus.FAILED,
                raw_jobs=[],
                started_at=started_at,
                duration_ms=duration_ms,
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
                source_endpoint=endpoint,
                status=DiscoveryStatus.BLOCKED,
                raw_jobs=[],
                started_at=started_at,
                duration_ms=duration_ms,
                pages_fetched=0,
                http_status=res.status_code,
                error_details=block_reason or f"HTTP {res.status_code} blocked on JazzHR",
                source_coverage=SourceCoverage.NONE,
            )

        if res.status_code >= 400:
            return build_discovery_result(
                target,
                connector_name=self.connector_name,
                source_endpoint=endpoint,
                status=DiscoveryStatus.FAILED,
                raw_jobs=[],
                started_at=started_at,
                duration_ms=duration_ms,
                pages_fetched=0,
                http_status=res.status_code,
                error_details=f"HTTP {res.status_code} from JazzHR board {endpoint}",
                source_coverage=SourceCoverage.NONE,
            )

        seen_entries: dict[str, tuple[str, str]] = {}
        for m in _JAZZHR_LINK_RX.finditer(res.text):
            full_url, job_id, slug = m.group(1), m.group(2), m.group(3)
            if job_id not in seen_entries:
                seen_entries[job_id] = (full_url.replace("http://", "https://"), slug)

        if not seen_entries:
            return build_discovery_result(
                target,
                connector_name=self.connector_name,
                source_endpoint=endpoint,
                status=DiscoveryStatus.EMPTY_SUCCESS,
                raw_jobs=[],
                started_at=started_at,
                duration_ms=int((time.monotonic() - t0) * 1000),
                pages_fetched=1,
                http_status=res.status_code,
                is_full_sync=not target.india_first,
                pagination_complete=True,
                source_coverage=SourceCoverage.FULL,
            )

        raw_jobs: list[DiscoveredRawJob] = []
        warnings: list[str] = []
        pages_fetched = 1
        capped = False

        for job_id, (detail_url, slug) in seen_entries.items():
            if len(raw_jobs) >= self.max_jobs:
                capped = True
                warnings.append(f"Stopped at configured max_jobs={self.max_jobs} cap")
                break
            dres = await client.get(detail_url, headers={"Accept": "text/html,application/xhtml+xml"})
            pages_fetched += 1
            if dres.error or dres.status_code >= 400:
                warnings.append(f"Skipped JazzHR detail {job_id}: HTTP {dres.status_code or dres.error}")
                continue

            posting = _extract_jobposting_ld(dres.text)
            title = _extract_jazz_title(posting, dres.text, slug)
            joined_loc, country, loc_list = _extract_jazz_location(posting, dres.text)

            if target.india_first and (loc_list or country) and not is_india_or_remote_india(
                country_code=country,
                locations=loc_list,
                workplace_text=joined_loc,
            ):
                continue

            desc = posting.get("description") if posting and isinstance(posting.get("description"), str) else None
            if not desc and (m_desc := _DESC_DIV_RX.search(dres.text)):
                desc = m_desc.group(1)

            emp_raw = (
                str(posting.get("employmentType")).strip()
                if posting and isinstance(posting.get("employmentType"), str) and posting["employmentType"].strip()
                else None
            )
            if not emp_raw and (m_emp := _EMP_DIV_RX.search(dres.text)):
                emp_raw = _strip_tags(m_emp.group(1)) or None

            raw_jobs.append(
                DiscoveredRawJob(
                    company_id=target.company_id,
                    source_provider="JazzHR",
                    connector_name=self.connector_name,
                    source_board_identifier=target.ats_identifier or host.split(".")[0],
                    source_scope=target.source_scope,
                    external_job_id=job_id,
                    original_title=title,
                    original_description=desc,
                    original_location=joined_loc,
                    employment_type_raw=emp_raw,
                    published_at=posting.get("datePosted") if posting and isinstance(posting.get("datePosted"), str) else None,
                    original_job_url=detail_url,
                    application_url=detail_url,
                    source_url=endpoint,
                    raw_payload=dict(posting) if posting else {"id": job_id, "url": detail_url, "title": title},
                    extraction_metadata={
                        "jazzhr_host": host,
                        "jazzhr_country": country,
                        "jazzhr_locations": loc_list,
                    },
                )
            )

        if capped:
            status = DiscoveryStatus.PARTIAL
            coverage = SourceCoverage.PARTIAL
            pagination_complete = False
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
            source_endpoint=endpoint,
            status=status,
            raw_jobs=raw_jobs,
            started_at=started_at,
            duration_ms=int((time.monotonic() - t0) * 1000),
            pages_fetched=pages_fetched,
            http_status=res.status_code,
            error_details=warnings[0] if capped else None,
            warnings=warnings,
            is_full_sync=(not capped and not target.india_first),
            pagination_complete=pagination_complete,
            source_coverage=coverage,
        )
