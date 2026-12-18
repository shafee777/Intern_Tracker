"""Trakstar Hire public careers HTML + JSON-LD JobPosting connector ({tenant}.hire.trakstar.com)."""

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

_TRAKSTAR_JOB_LINK_RX = re.compile(r'href="(/jobs/[A-Za-z0-9_-]+/?)"', re.I)
_JSON_LD_RX = re.compile(r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', re.DOTALL | re.I)
_TITLE_TAG_RX = re.compile(r'<title>(.*?)</title>', re.DOTALL | re.I)


def _extract_jobposting_ld(html_text: str) -> dict[str, Any] | None:
    for match in _JSON_LD_RX.finditer(html_text):
        raw = match.group(1).strip()
        try:
            obj = json.loads(raw, strict=False)
        except Exception:
            continue
        if isinstance(obj, dict) and obj.get("@type") == "JobPosting":
            return obj
    return None


def _extract_ld_location(posting: dict[str, Any]) -> tuple[str | None, str | None, list[str]]:
    locs: list[str] = []
    country: str | None = None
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
    return join_unique_locations(*locs), country, locs


def _map_trakstar_job(
    posting: dict[str, Any],
    *,
    host: str,
    rel_path: str,
    fallback_title: str | None,
    target: CompanyBoardTarget,
    source_endpoint: str,
) -> DiscoveredRawJob:
    clean_rel = "/" + rel_path.strip("/") + "/"
    parts = [p for p in clean_rel.strip("/").split("/") if p]
    external_id = parts[1] if len(parts) >= 2 else rel_path
    job_url = f"https://{host}{clean_rel}"

    raw_title = posting.get("title")
    clean_title = html.unescape(raw_title).strip() if isinstance(raw_title, str) and raw_title.strip() else fallback_title
    joined_loc, country, loc_list = _extract_ld_location(posting)
    wp = "Remote" if str(posting.get("jobLocationType") or "").upper() == "TELECOMMUTE" else None
    emp = posting.get("employmentType")

    return DiscoveredRawJob(
        company_id=target.company_id,
        source_provider="Trakstar Hire",
        connector_name="trakstar_ldjson",
        source_board_identifier=target.ats_identifier or host.split(".")[0],
        source_scope=target.source_scope,
        external_job_id=external_id,
        original_title=clean_title,
        original_description=posting.get("description") if isinstance(posting.get("description"), str) else None,
        original_location=joined_loc,
        employment_type_raw=str(emp).strip() if isinstance(emp, str) and emp.strip() else None,
        workplace_raw=wp,
        published_at=posting.get("datePosted") if isinstance(posting.get("datePosted"), str) else None,
        original_job_url=job_url,
        application_url=job_url,
        source_url=source_endpoint,
        raw_payload=dict(posting),
        extraction_metadata={
            "trakstar_host": host,
            "trakstar_country": country,
            "trakstar_locations": loc_list,
        },
    )


class TrakstarConnector(JobBoardConnector):
    """Connector for Trakstar Hire public boards ({tenant}.hire.trakstar.com)."""

    provider_name = "Trakstar Hire"
    connector_name = "trakstar_ldjson"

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
                error_details=f"Missing verified *.hire.trakstar.com host for '{target.company_name}'",
            )

        started_at = utcnow()
        t0 = time.monotonic()
        endpoint = f"https://{host}/"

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
                error_details=block_reason or f"HTTP {res.status_code} blocked on Trakstar Hire",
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
                error_details=f"HTTP {res.status_code} from Trakstar Hire board {endpoint}",
                source_coverage=SourceCoverage.NONE,
            )

        seen_paths: list[str] = list(
            dict.fromkeys("/" + p.strip("/") + "/" for p in _TRAKSTAR_JOB_LINK_RX.findall(res.text))
        )
        if not seen_paths:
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

        for rel_path in seen_paths:
            if len(raw_jobs) >= self.max_jobs:
                capped = True
                warnings.append(f"Stopped at configured max_jobs={self.max_jobs} cap")
                break
            durl = f"https://{host}{rel_path}"
            dres = await client.get(durl, headers={"Accept": "text/html,application/xhtml+xml"})
            pages_fetched += 1
            if dres.error or dres.status_code >= 400:
                warnings.append(f"Skipped Trakstar detail {rel_path}: HTTP {dres.status_code or dres.error}")
                continue
            posting = _extract_jobposting_ld(dres.text)
            if not posting:
                warnings.append(f"Missing JobPosting JSON-LD on {rel_path}")
                continue

            fallback_title: str | None = None
            if m_title := _TITLE_TAG_RX.search(dres.text):
                raw_t = html.unescape(re.sub(r"<[^>]+>", "", m_title.group(1))).strip()
                if " - " in raw_t:
                    raw_t = raw_t.split(" - ")[0].strip()
                fallback_title = raw_t or None

            joined_loc, country, loc_list = _extract_ld_location(posting)
            wp_txt = "Remote" if str(posting.get("jobLocationType") or "").upper() == "TELECOMMUTE" else joined_loc
            if target.india_first and (loc_list or country) and not is_india_or_remote_india(
                country_code=country,
                locations=loc_list,
                workplace_text=wp_txt,
            ):
                continue

            raw_jobs.append(
                _map_trakstar_job(
                    posting,
                    host=host,
                    rel_path=rel_path,
                    fallback_title=fallback_title,
                    target=target,
                    source_endpoint=endpoint,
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
