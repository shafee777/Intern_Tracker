"""Upstox public careers Next.js RSC job payload connector (upstox.com/careers/)."""

from __future__ import annotations

import json
import time
from typing import Any

from intern_tracker.connectors.base import (
    JobBoardConnector,
    build_discovery_result,
    is_india_or_remote_india,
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

_DEFAULT_UPSTOX_CAREERS_URL = "https://upstox.com/careers/"


def _extract_upstox_initial_jobs(html_text: str) -> list[dict[str, Any]] | None:
    """Decode the Next.js RSC `initialJobs` JSON array without hitting external blocked APIs."""
    marker = '\\"initialJobs\\":'
    idx = html_text.find(marker)
    if idx != -1:
        start_chunk = html_text.rfind('self.__next_f.push([1,"', 0, idx)
        end_chunk = html_text.find('"])</script>', idx)
        if start_chunk != -1 and end_chunk != -1:
            raw_escaped = html_text[start_chunk + len('self.__next_f.push([1,"') : end_chunk]
            try:
                decoded = json.loads('"' + raw_escaped + '"')
                j_idx = decoded.find('"initialJobs":')
                if j_idx != -1:
                    parsed, _ = json.JSONDecoder().raw_decode(decoded[j_idx + len('"initialJobs":') :])
                    if isinstance(parsed, list):
                        return [x for x in parsed if isinstance(x, dict)]
            except Exception:
                pass

    plain_marker = '"initialJobs":'
    p_idx = html_text.find(plain_marker)
    if p_idx != -1:
        try:
            parsed, _ = json.JSONDecoder().raw_decode(html_text[p_idx + len(plain_marker) :])
            if isinstance(parsed, list):
                return [x for x in parsed if isinstance(x, dict)]
        except Exception:
            pass
    return None


def _build_upstox_description(item: dict[str, Any]) -> str | None:
    parts: list[str] = []
    if isinstance(item.get("description"), str) and item["description"].strip():
        parts.append(item["description"].strip())
    for key, label in (("requirements", "Requirements"), ("responsibilities", "Responsibilities")):
        vals = item.get(key)
        if isinstance(vals, list):
            clean = [str(v).strip() for v in vals if isinstance(v, str) and v.strip()]
            if clean:
                parts.append(f"{label}:\n" + "\n".join(f"- {v}" for v in clean))
    return "\n\n".join(parts) if parts else None


class UpstoxCareersConnector(JobBoardConnector):
    """Connector for Upstox public Next.js SSR careers page."""

    provider_name = "Upstox"
    connector_name = "upstox_rsc_json"

    async def fetch_jobs(
        self,
        target: CompanyBoardTarget,
        client: AsyncHttpClient,
    ) -> ConnectorDiscoveryResult:
        started_at = utcnow()
        t0 = time.monotonic()
        endpoint = _DEFAULT_UPSTOX_CAREERS_URL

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
                error_details=block_reason or f"HTTP {res.status_code} blocked on Upstox careers",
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
                error_details=f"HTTP {res.status_code} from Upstox careers {endpoint}",
                source_coverage=SourceCoverage.NONE,
            )

        jobs = _extract_upstox_initial_jobs(res.text)
        if jobs is None:
            return build_discovery_result(
                target,
                connector_name=self.connector_name,
                source_endpoint=endpoint,
                status=DiscoveryStatus.FAILED,
                raw_jobs=[],
                started_at=started_at,
                duration_ms=duration_ms,
                pages_fetched=1,
                http_status=res.status_code,
                error_details="Could not locate initialJobs JSON in Upstox careers HTML",
                source_coverage=SourceCoverage.NONE,
            )

        raw_jobs: list[DiscoveredRawJob] = []
        for item in jobs:
            if item.get("isActive") is False:
                continue
            loc = str(item.get("location") or "").strip() or None
            if target.india_first and loc and not is_india_or_remote_india(locations=[loc], workplace_text=loc):
                continue
            job_id = str(item.get("id") or "").strip() or None
            apply_url = (
                f"https://upstox.darwinbox.in/ms/candidatev2/main/careers/jobDetails/{job_id}?from=all"
                if job_id
                else endpoint
            )
            raw_jobs.append(
                DiscoveredRawJob(
                    company_id=target.company_id,
                    source_provider="Upstox",
                    connector_name=self.connector_name,
                    source_board_identifier=target.ats_identifier or "upstox",
                    source_scope=target.source_scope,
                    external_job_id=job_id,
                    original_title=item.get("title").strip() if isinstance(item.get("title"), str) else None,
                    original_description=_build_upstox_description(item),
                    original_location=loc,
                    department_raw=item.get("department").strip() if isinstance(item.get("department"), str) else None,
                    employment_type_raw=item.get("workType").strip() if isinstance(item.get("workType"), str) else None,
                    workplace_raw=item.get("locationType").strip() if isinstance(item.get("locationType"), str) else None,
                    published_at=item.get("postedDate") if isinstance(item.get("postedDate"), str) else None,
                    original_job_url=endpoint,
                    application_url=apply_url,
                    source_url=endpoint,
                    raw_payload=dict(item),
                    extraction_metadata={"upstox_location": loc},
                )
            )

        status = DiscoveryStatus.EMPTY_SUCCESS if not raw_jobs else DiscoveryStatus.SUCCESS
        return build_discovery_result(
            target,
            connector_name=self.connector_name,
            source_endpoint=endpoint,
            status=status,
            raw_jobs=raw_jobs,
            started_at=started_at,
            duration_ms=duration_ms,
            pages_fetched=1,
            http_status=res.status_code,
            is_full_sync=not target.india_first,
            pagination_complete=True,
            source_coverage=SourceCoverage.FULL,
        )
