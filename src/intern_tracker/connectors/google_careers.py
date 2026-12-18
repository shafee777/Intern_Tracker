"""Google Careers public SSR AF_initDataCallback (ds:1) connector."""

from __future__ import annotations

import json
import re
import time
from datetime import datetime, timezone
from typing import Any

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

DEFAULT_GOOGLE_RESULTS_URL = "https://www.google.com/about/careers/applications/jobs/results/"
_DS1_RX = re.compile(
    r"AF_initDataCallback\(\{key:\s*'ds:1',\s*hash:\s*'[^']+',\s*data:(.*?)(?:,\s*sideChannel:\s*\{\s*\})?\}\);",
    re.DOTALL,
)


def _extract_ds1_payload(html_text: str) -> tuple[list[Any] | None, int | None]:
    match = _DS1_RX.search(html_text)
    if not match:
        return None, None
    try:
        ds1 = json.loads(match.group(1))
    except Exception:
        return None, None
    if not isinstance(ds1, list) or not ds1 or not isinstance(ds1[0], list):
        return None, None
    total = ds1[2] if len(ds1) > 2 and isinstance(ds1[2], int) else None
    return ds1[0], total


def _text_block(field: Any) -> str | None:
    if isinstance(field, list) and len(field) >= 2 and isinstance(field[1], str) and field[1].strip():
        return field[1].strip()
    if isinstance(field, str) and field.strip():
        return field.strip()
    return None


def _parse_google_ts(raw: Any) -> str | None:
    if isinstance(raw, list) and raw and isinstance(raw[0], (int, float)) and raw[0] > 0:
        try:
            # Google careers ds:1 stores [target_or_epoch_s, nanos]; guard plausible UNIX timestamps
            ts = float(raw[0])
            if 1_400_000_000 <= ts <= 2_000_000_000:
                return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()
        except (OverflowError, OSError, ValueError):
            return None
    return None


def _extract_google_locations(item: list[Any]) -> tuple[str | None, list[str]]:
    locs: list[str] = []
    raw_locs = item[9] if len(item) > 9 and isinstance(item[9], list) else []
    for entry in raw_locs:
        if isinstance(entry, list) and entry and isinstance(entry[0], str) and entry[0].strip():
            locs.append(entry[0].strip())
        elif isinstance(entry, str) and entry.strip():
            locs.append(entry.strip())
    return join_unique_locations(*locs), locs


def _map_google_job(
    item: list[Any],
    *,
    target: CompanyBoardTarget,
    source_endpoint: str,
) -> DiscoveredRawJob:
    ext_id = str(item[0]).strip() if len(item) > 0 and item[0] is not None else None
    title = str(item[1]).strip() if len(item) > 1 and isinstance(item[1], str) else None
    apply_url = str(item[2]).strip() if len(item) > 2 and isinstance(item[2], str) else None
    job_url = (
        f"https://www.google.com/about/careers/applications/jobs/results/{ext_id}"
        if ext_id
        else (apply_url or target.careers_url or DEFAULT_GOOGLE_RESULTS_URL)
    )

    sections: list[str] = []
    for heading, idx in (
        ("About the job", 10),
        ("Responsibilities", 3),
        ("Minimum qualifications", 4),
        ("Preferred qualifications", 19),
    ):
        if len(item) > idx:
            val = _text_block(item[idx])
            if val:
                sections.append(f"<h3>{heading}</h3>\n{val}")

    joined_loc, loc_list = _extract_google_locations(item)
    company_entity = str(item[7]).strip() if len(item) > 7 and isinstance(item[7], str) else "Google"
    in_person_note = _text_block(item[15]) if len(item) > 15 else None
    workplace_raw = "On-site" if in_person_note and "in-person" in in_person_note.lower() else None

    return DiscoveredRawJob(
        company_id=target.company_id,
        source_provider="Google",
        connector_name="google_careers_ssr",
        source_board_identifier=target.ats_identifier or "google",
        source_scope=target.source_scope,
        external_job_id=ext_id,
        original_title=title,
        original_description="\n\n".join(sections) if sections else None,
        original_location=joined_loc,
        workplace_raw=workplace_raw,
        published_at=_parse_google_ts(item[12] if len(item) > 12 else None),
        original_job_url=job_url,
        application_url=apply_url or job_url,
        source_url=source_endpoint,
        raw_payload={"id": ext_id, "title": title, "locations": loc_list, "company": company_entity},
        extraction_metadata={
            "google_locations": loc_list,
            "company_entity": company_entity,
        },
    )


class GoogleCareersConnector(JobBoardConnector):
    """Connector for Google Careers SSR results pages."""

    provider_name = "Google"
    connector_name = "google_careers_ssr"

    def __init__(
        self,
        *,
        base_url: str = DEFAULT_GOOGLE_RESULTS_URL,
        max_pages: int = 20,
        max_jobs: int = 500,
    ) -> None:
        self.base_url = base_url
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
        raw_seen = 0
        total_count: int | None = None
        last_status: int | None = None
        partial_reason: str | None = None

        loc_q = "?location=India&" if target.india_first else "?"
        first_endpoint = f"{self.base_url}{loc_q}page=1"

        while pages_fetched < self.max_pages:
            page_num = pages_fetched + 1
            endpoint = f"{self.base_url}{loc_q}page={page_num}"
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
                partial_reason = f"Google Careers pagination interrupted at page={page_num}: {res.error}"
                break

            block_reason = detect_access_block(res.status_code, res.text)
            if block_reason or res.status_code in {401, 403, 429}:
                err = block_reason or f"HTTP {res.status_code} blocked on Google Careers"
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
                msg = f"HTTP {res.status_code} from Google Careers"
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

            items, parsed_total = _extract_ds1_payload(res.text)
            if items is None:
                if pages_fetched > 0:
                    break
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
                    error_details="Google Careers ds:1 payload not found in HTML response",
                    source_coverage=SourceCoverage.NONE,
                )

            pages_fetched += 1
            if parsed_total is not None:
                total_count = parsed_total
            if not items:
                break

            new_on_page = 0
            for item in items:
                if not isinstance(item, list) or len(item) < 2:
                    continue
                raw_seen += 1
                ext_id = str(item[0]).strip() if item[0] is not None else ""
                if ext_id and ext_id in seen_ids:
                    continue
                if ext_id:
                    seen_ids.add(ext_id)
                new_on_page += 1
                if len(raw_jobs) >= self.max_jobs:
                    partial_reason = f"Stopped at configured max_jobs={self.max_jobs} cap (total={total_count})"
                    break
                joined_loc, loc_list = _extract_google_locations(item)
                if target.india_first and loc_list and not is_india_or_remote_india(
                    locations=loc_list,
                    workplace_text=joined_loc,
                ):
                    continue
                raw_jobs.append(_map_google_job(item, target=target, source_endpoint=endpoint))

            if partial_reason or new_on_page == 0:
                break
            if total_count is not None and raw_seen >= total_count:
                break

        if (
            partial_reason is None
            and pages_fetched >= self.max_pages
            and total_count is not None
            and raw_seen < total_count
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
