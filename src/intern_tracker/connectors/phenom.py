"""Phenom People SSR phApp.ddo career portal connector."""

from __future__ import annotations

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

_PHENOM_DDO_RX = re.compile(r"phApp\.ddo\s*=\s*(\{.*?\});", re.DOTALL)


def _prefix_to_lang_country(prefix: str) -> tuple[str, str]:
    parts = [p for p in prefix.strip("/").split("/") if p]
    if len(parts) >= 2 and parts[0].lower() not in {"global", "imea"} and len(parts[0]) == 2:
        country = parts[0].lower()
        lang = f"{parts[1].lower()}_{country}"
        return lang, country
    return "en_global", "global"


def _extract_phenom_jobs(html_text: str) -> tuple[list[dict[str, Any]] | None, int | None]:
    match = _PHENOM_DDO_RX.search(html_text)
    if not match:
        return None, None
    try:
        ddo = json.loads(match.group(1))
    except Exception:
        return None, None
    ers = ddo.get("eagerLoadRefineSearch") if isinstance(ddo, dict) else None
    if not isinstance(ers, dict):
        return None, None
    data = ers.get("data") if isinstance(ers.get("data"), dict) else {}
    jobs = data.get("jobs")
    if not isinstance(jobs, list):
        return None, None
    total = ers.get("totalHits")
    return [j for j in jobs if isinstance(j, dict)], (total if isinstance(total, int) else None)


def _extract_phenom_locations(item: dict[str, Any]) -> tuple[str | None, str | None, list[str]]:
    locs: list[str] = []
    for key in ("cityStateCountry", "location", "cityState"):
        val = item.get(key)
        if isinstance(val, str) and val.strip():
            locs.append(val.strip())
            break
    mlocs = item.get("multi_location")
    if isinstance(mlocs, list):
        for loc in mlocs:
            if isinstance(loc, str) and loc.strip() and loc.strip() not in locs:
                locs.append(loc.strip())
    country = item.get("country").strip() if isinstance(item.get("country"), str) and item["country"].strip() else None
    return join_unique_locations(*locs), country, locs


def _map_phenom_job(
    item: dict[str, Any],
    *,
    host: str,
    prefix: str,
    target: CompanyBoardTarget,
    source_endpoint: str,
) -> DiscoveredRawJob:
    raw_id = item.get("reqId") or item.get("jobId") or item.get("jobSeqNo")
    external_id = str(raw_id).strip() if raw_id is not None and str(raw_id).strip() else None
    seq = item.get("jobSeqNo")
    job_url = (
        f"https://{host}{prefix}/job/{seq}"
        if isinstance(seq, str) and seq.strip()
        else source_endpoint
    )
    joined_loc, country, loc_list = _extract_phenom_locations(item)

    parts: list[str] = []
    teaser = item.get("descriptionTeaser")
    if isinstance(teaser, str) and teaser.strip():
        parts.append(teaser.strip())
    skills = item.get("ml_skills")
    if isinstance(skills, list) and skills:
        parts.append("Skills: " + ", ".join(str(s).strip() for s in skills if str(s).strip()))

    dept = item.get("department") or item.get("category")
    return DiscoveredRawJob(
        company_id=target.company_id,
        source_provider="Phenom",
        connector_name="phenom_ddo_ssr",
        source_board_identifier=target.ats_identifier or host,
        source_scope=target.source_scope,
        external_job_id=external_id,
        original_title=item.get("title").strip() if isinstance(item.get("title"), str) else None,
        original_description="\n\n".join(parts) if parts else None,
        original_location=joined_loc,
        department=str(dept).strip() if isinstance(dept, str) and dept.strip() else None,
        category=str(item.get("category")).strip() if isinstance(item.get("category"), str) else None,
        employment_type_raw=str(item.get("type")).strip() if isinstance(item.get("type"), str) else None,
        published_at=item.get("postedDate") if isinstance(item.get("postedDate"), str) else None,
        original_job_url=job_url,
        application_url=job_url,
        source_url=source_endpoint,
        raw_payload=dict(item),
        extraction_metadata={
            "phenom_host": host,
            "phenom_country": country,
            "phenom_locations": loc_list,
        },
    )


class PhenomConnector(JobBoardConnector):
    """Connector for Phenom People SSR phApp.ddo career portals."""

    provider_name = "Phenom"
    connector_name = "phenom_ddo_ssr"

    def __init__(self, *, max_pages: int = 20, max_jobs: int = 250) -> None:
        self.max_pages = max_pages
        self.max_jobs = max_jobs

    async def fetch_jobs(
        self,
        target: CompanyBoardTarget,
        client: AsyncHttpClient,
    ) -> ConnectorDiscoveryResult:
        host = (target.board_host or "").strip()
        prefix = (target.board_site or "/global/en").rstrip("/")
        if not host:
            return build_non_fetch_result(
                target,
                connector_name=self.connector_name,
                status=DiscoveryStatus.UNSUPPORTED,
                error_details=f"Missing verified Phenom People career host for '{target.company_name}'",
            )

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

        india_q = "&rk=India" if target.india_first else ""
        first_endpoint = f"https://{host}{prefix}/search-results?from=0&s=1{india_q}"

        while pages_fetched < self.max_pages:
            endpoint = f"https://{host}{prefix}/search-results?from={offset}&s=1{india_q}"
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
                partial_reason = f"Phenom pagination interrupted at from={offset}: {res.error}"
                break

            block_reason = detect_access_block(res.status_code, res.text)
            if block_reason or res.status_code in {401, 403, 429}:
                err = block_reason or f"HTTP {res.status_code} blocked on Phenom portal"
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
                msg = f"HTTP {res.status_code} from Phenom portal"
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

            items, parsed_total = _extract_phenom_jobs(res.text)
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
                    error_details="Phenom phApp.ddo jobs payload not found",
                    source_coverage=SourceCoverage.NONE,
                )

            pages_fetched += 1
            if parsed_total is not None:
                total_hits = parsed_total

            if (
                pages_fetched == 1
                and target.india_first
                and (total_hits == 0 or not items or (total_hits is not None and total_hits > 100))
            ):
                widget_res = await self._fetch_phenom_widgets(
                    target,
                    client,
                    host=host,
                    prefix=prefix,
                    started_at=started_at,
                    t0=t0,
                )
                if widget_res is not None:
                    return widget_res

            if not items:
                break

            for item in items:
                ext_id = str(item.get("reqId") or item.get("jobId") or item.get("jobSeqNo") or "").strip()
                if ext_id and ext_id in seen_ids:
                    continue
                if ext_id:
                    seen_ids.add(ext_id)
                if len(raw_jobs) >= self.max_jobs:
                    partial_reason = f"Stopped at configured max_jobs={self.max_jobs} cap (total={total_hits})"
                    break
                joined_loc, country, loc_list = _extract_phenom_locations(item)
                if target.india_first and (loc_list or country) and not is_india_or_remote_india(
                    country_code=country,
                    locations=loc_list,
                    workplace_text=joined_loc,
                ):
                    continue
                raw_jobs.append(
                    _map_phenom_job(
                        item,
                        host=host,
                        prefix=prefix,
                        target=target,
                        source_endpoint=endpoint,
                    )
                )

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
            partial_reason = f"Reached configured max_pages={self.max_pages} cap (total={total_hits})"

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

    async def _fetch_phenom_widgets(
        self,
        target: CompanyBoardTarget,
        client: AsyncHttpClient,
        *,
        host: str,
        prefix: str,
        started_at,
        t0: float,
    ) -> ConnectorDiscoveryResult | None:
        base_path_match = re.match(r"^(.*?)/(?:[a-z]{2}/[a-z]{2}|global/[a-z]{2}|imea/[a-z]{2})$", prefix, re.I)
        widget_base = (base_path_match.group(1).rstrip("/") if base_path_match else "")
        endpoint = f"https://{host}{widget_base}/widgets"
        lang, country = _prefix_to_lang_country(prefix)
        raw_jobs: list[DiscoveredRawJob] = []
        warnings: list[str] = []
        seen_ids: set[str] = set()
        pages_fetched = 0
        offset = 0
        total_hits: int | None = None
        last_status: int | None = None
        partial_reason: str | None = None
        page_size = 50

        while pages_fetched < self.max_pages:
            body = {
                "lang": lang,
                "deviceType": "desktop",
                "country": country,
                "pageName": "search-results",
                "ddoKey": "refineSearch",
                "sortBy": "",
                "subsearch": "",
                "from": offset,
                "jobs": True,
                "counts": True,
                "all_fields": ["category", "country", "state", "city", "type", "location"],
                "size": page_size,
                "clearAll": False,
                "jdsource": "facets",
                "isSliderEnable": False,
                "siteType": "external",
                "keywords": "",
                "global": country == "global",
                "selected_fields": {"country": ["India"]} if target.india_first else {},
            }
            res = await client.post(endpoint, json=body, headers={"Accept": "application/json"})
            last_status = res.status_code
            parsed, err_status, err_msg = parse_json_api_response(res)
            if err_status is not None or not isinstance(parsed, dict):
                if pages_fetched == 0:
                    return None
                partial_reason = err_msg or f"Phenom /widgets interrupted at from={offset}: HTTP {res.status_code}"
                break

            rs = parsed.get("refineSearch") if isinstance(parsed, dict) else None
            if not isinstance(rs, dict) or rs.get("status") not in (None, 200):
                if pages_fetched == 0:
                    return None
                break
            data = rs.get("data") if isinstance(rs.get("data"), dict) else {}
            items = data.get("jobs") if isinstance(data.get("jobs"), list) else None
            if items is None:
                if pages_fetched == 0:
                    return None
                break

            pages_fetched += 1
            if isinstance(rs.get("totalHits"), int):
                total_hits = rs["totalHits"]
            if not items:
                break

            for item in items:
                if not isinstance(item, dict):
                    continue
                ext_id = str(item.get("reqId") or item.get("jobId") or item.get("jobSeqNo") or "").strip()
                if ext_id and ext_id in seen_ids:
                    continue
                if ext_id:
                    seen_ids.add(ext_id)
                if len(raw_jobs) >= self.max_jobs:
                    partial_reason = f"Stopped at configured max_jobs={self.max_jobs} cap (total={total_hits})"
                    break
                joined_loc, item_country, loc_list = _extract_phenom_locations(item)
                if target.india_first and (loc_list or item_country) and not is_india_or_remote_india(
                    country_code=item_country,
                    locations=loc_list,
                    workplace_text=joined_loc,
                ):
                    continue
                raw_jobs.append(
                    _map_phenom_job(
                        item,
                        host=host,
                        prefix=prefix,
                        target=target,
                        source_endpoint=endpoint,
                    )
                )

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
            partial_reason = f"Reached configured max_pages={self.max_pages} cap (total={total_hits})"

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
            source_endpoint=endpoint,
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
