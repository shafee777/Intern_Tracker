"""Kenexa BrassRing public job board AJAX connector (/TGnewUI/Search/Ajax/ProcessSortAndShowMoreJobs)."""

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
from intern_tracker.http.client import detect_access_block

_CSRF_TOKEN_RX = re.compile(
    r'name=["\']__RequestVerificationToken["\'][^>]*value=["\']([^"\']+)["\']',
    re.I,
)


def _questions_map(job: dict[str, Any]) -> dict[str, str]:
    qmap: dict[str, str] = {}
    qs = job.get("Questions")
    if isinstance(qs, list):
        for q in qs:
            if not isinstance(q, dict):
                continue
            name = str(q.get("QuestionName") or "").strip().lower()
            val = q.get("Value")
            if name and isinstance(val, str) and val.strip():
                qmap[name] = html.unescape(val).strip()
    return qmap


def _map_brassring_job(
    job: dict[str, Any],
    *,
    qmap: dict[str, str],
    host: str,
    partner_id: str,
    site_id: str,
    target: CompanyBoardTarget,
    source_endpoint: str,
) -> DiscoveredRawJob:
    external_id = qmap.get("reqid") or None
    link = str(job.get("Link") or "").strip() or (
        f"https://{host}/TGnewUI/Search/home/HomeWithPreLoad?partnerid={partner_id}&siteid={site_id}&PageType=JobDetails&jobid={external_id}"
        if external_id
        else None
    )
    title = qmap.get("jobtitle")
    loc = qmap.get("formtext23") or qmap.get("location")
    dept = qmap.get("department") or qmap.get("formtext21")
    desc = qmap.get("jobdescription")
    published = qmap.get("lastupdated")

    return DiscoveredRawJob(
        company_id=target.company_id,
        source_provider="Kenexa BrassRing",
        connector_name="brassring_ajax",
        source_board_identifier=f"{partner_id}:{site_id}",
        source_scope=target.source_scope,
        external_job_id=external_id,
        original_title=title,
        original_description=desc,
        original_location=loc,
        department_raw=dept,
        published_at=published,
        original_job_url=link,
        application_url=link,
        source_url=source_endpoint,
        raw_payload=dict(job),
        extraction_metadata={
            "brassring_host": host,
            "brassring_partner_id": partner_id,
            "brassring_site_id": site_id,
            "brassring_location": loc,
        },
    )


class BrassRingConnector(JobBoardConnector):
    """Connector for Kenexa BrassRing TGnewUI Search portals."""

    provider_name = "Kenexa BrassRing"
    connector_name = "brassring_ajax"

    def __init__(self, *, max_pages: int = 15, max_jobs: int = 300) -> None:
        self.max_pages = max_pages
        self.max_jobs = max_jobs

    async def fetch_jobs(
        self,
        target: CompanyBoardTarget,
        client: AsyncHttpClient,
    ) -> ConnectorDiscoveryResult:
        host = (target.board_host or "").strip()
        partner_id = (target.ats_identifier or "").strip()
        site_id = (target.board_site or "").strip()
        if not host or not partner_id or not site_id:
            return build_non_fetch_result(
                target,
                connector_name=self.connector_name,
                status=DiscoveryStatus.UNSUPPORTED,
                error_details=f"Missing verified BrassRing host/partnerid/siteid for '{target.company_name}'",
            )

        started_at = utcnow()
        t0 = time.monotonic()
        home_url = f"https://{host}/TGnewUI/Search/Home/Home?partnerid={partner_id}&siteid={site_id}"
        ajax_url = f"https://{host}/TGnewUI/Search/Ajax/ProcessSortAndShowMoreJobs"

        home_res = await client.get(home_url, headers={"Accept": "text/html,application/xhtml+xml"})
        duration_ms = int((time.monotonic() - t0) * 1000)

        if home_res.error:
            return build_discovery_result(
                target,
                connector_name=self.connector_name,
                source_endpoint=home_url,
                status=DiscoveryStatus.FAILED,
                raw_jobs=[],
                started_at=started_at,
                duration_ms=duration_ms,
                pages_fetched=0,
                http_status=home_res.status_code,
                error_details=home_res.error,
                source_coverage=SourceCoverage.NONE,
            )

        block_reason = detect_access_block(home_res.status_code, home_res.text)
        if block_reason or home_res.status_code in {401, 403, 429}:
            return build_discovery_result(
                target,
                connector_name=self.connector_name,
                source_endpoint=home_url,
                status=DiscoveryStatus.BLOCKED,
                raw_jobs=[],
                started_at=started_at,
                duration_ms=duration_ms,
                pages_fetched=0,
                http_status=home_res.status_code,
                error_details=block_reason or f"HTTP {home_res.status_code} blocked on BrassRing",
                source_coverage=SourceCoverage.NONE,
            )

        if home_res.status_code >= 400:
            return build_discovery_result(
                target,
                connector_name=self.connector_name,
                source_endpoint=home_url,
                status=DiscoveryStatus.FAILED,
                raw_jobs=[],
                started_at=started_at,
                duration_ms=duration_ms,
                pages_fetched=0,
                http_status=home_res.status_code,
                error_details=f"HTTP {home_res.status_code} from BrassRing portal {home_url}",
                source_coverage=SourceCoverage.NONE,
            )

        m_tok = _CSRF_TOKEN_RX.search(home_res.text)
        token = m_tok.group(1) if m_tok else ""
        ajax_headers = {
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "Content-Type": "application/json; charset=UTF-8",
            "X-Requested-With": "XMLHttpRequest",
            "RequestVerificationToken": token,
            "Origin": f"https://{host}",
            "Referer": home_url,
        }

        raw_jobs: list[DiscoveredRawJob] = []
        seen_ids: set[str] = set()
        pages_fetched = 1
        last_http_status = home_res.status_code
        capped = False
        pagination_complete = False
        warnings: list[str] = []

        for page_num in range(1, self.max_pages + 1):
            payload = {
                "partnerId": partner_id,
                "siteId": site_id,
                "keyword": "",
                "location": "India" if target.india_first else "",
                "keywordCustomSolrFields": "",
                "locationCustomSolrFields": "",
                "linkId": "",
                "Latitude": 0,
                "Longitude": 0,
                "facetfilterfields": {},
                "powersearchoptions": {},
                "SortType": "LastUpdated",
                "pageNumber": page_num,
                "encryptedSessionValue": "",
            }
            res = await client.post(ajax_url, json=payload, headers=ajax_headers)
            data = None
            err_status = None
            err_msg = None
            # BrassRing AJAX endpoint returns valid JSON with Content-Type: text/html; charset=utf-8.
            if res.ok and not res.blocked_reason and res.text.lstrip().startswith("{"):
                try:
                    data = json.loads(res.text)
                except json.JSONDecodeError as exc:
                    err_status = DiscoveryStatus.FAILED
                    err_msg = f"Malformed JSON from Kenexa BrassRing {ajax_url}: {exc.msg}"
            else:
                data, err_status, err_msg = parse_json_api_response(res)
            if err_status is not None or not isinstance(data, dict):
                return build_discovery_result(
                    target,
                    connector_name=self.connector_name,
                    source_endpoint=ajax_url,
                    status=err_status or DiscoveryStatus.FAILED,
                    raw_jobs=raw_jobs,
                    started_at=started_at,
                    duration_ms=int((time.monotonic() - t0) * 1000),
                    pages_fetched=pages_fetched,
                    http_status=res.status_code,
                    error_details=err_msg or f"Unexpected non-object JSON payload from Kenexa BrassRing {ajax_url}",
                    source_coverage=SourceCoverage.PARTIAL if raw_jobs else SourceCoverage.NONE,
                )

            pages_fetched += 1
            last_http_status = res.status_code
            jobs_wrapper = data.get("Jobs") if isinstance(data, dict) else None
            job_list = jobs_wrapper.get("Job") if isinstance(jobs_wrapper, dict) else None
            jobs_count = data.get("JobsCount") if isinstance(data, dict) else None

            if not isinstance(job_list, list) or not job_list:
                pagination_complete = True
                break

            added_this_page = 0
            for item in job_list:
                if not isinstance(item, dict):
                    continue
                qmap = _questions_map(item)
                req_id = qmap.get("reqid") or ""
                if req_id and req_id in seen_ids:
                    continue
                if req_id:
                    seen_ids.add(req_id)

                loc_val = qmap.get("formtext23") or qmap.get("location")
                if target.india_first and loc_val and not is_india_or_remote_india(
                    locations=[loc_val],
                    workplace_text=loc_val,
                ):
                    continue

                raw_jobs.append(
                    _map_brassring_job(
                        item,
                        qmap=qmap,
                        host=host,
                        partner_id=partner_id,
                        site_id=site_id,
                        target=target,
                        source_endpoint=ajax_url,
                    )
                )
                added_this_page += 1
                if len(raw_jobs) >= self.max_jobs:
                    capped = True
                    warnings.append(f"Stopped at configured max_jobs={self.max_jobs} cap")
                    break

            if capped:
                break
            if added_this_page == 0 and len(job_list) > 0:
                # BrassRing repeats or returns empty tail past JobsCount
                pagination_complete = True
                break
            if isinstance(jobs_count, int) and len(seen_ids) >= jobs_count:
                pagination_complete = True
                break
        else:
            warnings.append(f"Stopped at configured max_pages={self.max_pages} cap")

        if capped or not pagination_complete:
            status = DiscoveryStatus.PARTIAL
            coverage = SourceCoverage.PARTIAL
        elif not raw_jobs:
            status = DiscoveryStatus.EMPTY_SUCCESS
            coverage = SourceCoverage.FULL
        else:
            status = DiscoveryStatus.SUCCESS
            coverage = SourceCoverage.FULL

        return build_discovery_result(
            target,
            connector_name=self.connector_name,
            source_endpoint=ajax_url,
            status=status,
            raw_jobs=raw_jobs,
            started_at=started_at,
            duration_ms=int((time.monotonic() - t0) * 1000),
            pages_fetched=pages_fetched,
            http_status=last_http_status,
            error_details=warnings[0] if (capped or not pagination_complete) and warnings else None,
            warnings=warnings,
            is_full_sync=(pagination_complete and not capped and not target.india_first),
            pagination_complete=(pagination_complete and not capped),
            source_coverage=coverage,
        )
