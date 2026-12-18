"""Eightfold AI PCSX public careers JSON connector (/api/pcsx/search & /api/pcsx/position_details)."""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any

from intern_tracker.connectors.base import (
    JobBoardConnector,
    build_discovery_result,
    build_non_fetch_result,
    is_india_or_remote_india,
    join_unique_locations,
    parse_json_api_response,
    should_fetch_detail_for_title,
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


def _unix_ts_to_iso(raw_ts: Any) -> str | None:
    if isinstance(raw_ts, (int, float)) and raw_ts > 0:
        try:
            return datetime.fromtimestamp(float(raw_ts), tz=timezone.utc).isoformat()
        except (OverflowError, OSError, ValueError):
            return None
    return None


def _extract_eightfold_locations(item: dict[str, Any]) -> tuple[str | None, list[str]]:
    locs: list[str] = []
    for key in ("locations", "standardizedLocations"):
        raw = item.get(key)
        if isinstance(raw, list):
            for entry in raw:
                if isinstance(entry, str) and entry.strip():
                    locs.append(entry.strip())
            if locs:
                break
    if not locs:
        single = item.get("location")
        if isinstance(single, str) and single.strip():
            locs.append(single.strip())
    return join_unique_locations(*locs), locs


def _map_eightfold_job(
    list_item: dict[str, Any],
    detail: dict[str, Any] | None,
    *,
    host: str,
    domain: str,
    target: CompanyBoardTarget,
    source_endpoint: str,
) -> DiscoveredRawJob:
    src = detail if isinstance(detail, dict) else list_item
    raw_id = src.get("id") or list_item.get("id")
    external_id = str(raw_id).strip() if raw_id is not None and str(raw_id).strip() else None

    joined_loc, loc_list = _extract_eightfold_locations(src)
    if not joined_loc:
        joined_loc, loc_list = _extract_eightfold_locations(list_item)

    pos_url = src.get("positionUrl") or list_item.get("positionUrl")
    public_url = src.get("publicUrl")
    if isinstance(public_url, str) and public_url.strip():
        job_url = public_url.strip()
    elif isinstance(pos_url, str) and pos_url.strip():
        job_url = (
            pos_url.strip()
            if pos_url.strip().startswith("http")
            else f"https://{host}{pos_url.strip()}"
        )
    elif external_id:
        job_url = f"https://{host}/careers/job/{external_id}"
    else:
        job_url = target.careers_url

    wp_raw = src.get("workLocationOption") or list_item.get("workLocationOption")
    dept = src.get("department") or list_item.get("department")
    posted_iso = _unix_ts_to_iso(src.get("postedTs") or list_item.get("postedTs"))

    merged_payload = dict(list_item)
    if isinstance(detail, dict):
        merged_payload["detail"] = detail

    return DiscoveredRawJob(
        company_id=target.company_id,
        source_provider="Eightfold",
        connector_name="eightfold_pcsx_api",
        source_board_identifier=target.ats_identifier or domain,
        source_scope=target.source_scope,
        external_job_id=external_id,
        original_title=src.get("name") if isinstance(src.get("name"), str) else None,
        original_description=src.get("jobDescription") if isinstance(src.get("jobDescription"), str) else None,
        original_location=joined_loc,
        department=dept.strip() if isinstance(dept, str) and dept.strip() else None,
        category=dept.strip() if isinstance(dept, str) and dept.strip() else None,
        workplace_raw=str(wp_raw).strip() if isinstance(wp_raw, str) and wp_raw.strip() else None,
        published_at=posted_iso,
        original_job_url=job_url,
        application_url=job_url,
        source_url=source_endpoint,
        raw_payload=merged_payload,
        extraction_metadata={
            "eightfold_host": host,
            "eightfold_domain": domain,
            "eightfold_ats_job_id": src.get("atsJobId") or src.get("displayJobId"),
            "eightfold_locations": loc_list,
            "detail_fetched": detail is not None,
        },
    )


class EightfoldConnector(JobBoardConnector):
    """Connector for Eightfold AI public PCSX job search & detail endpoints."""

    provider_name = "Eightfold"
    connector_name = "eightfold_pcsx_api"

    def __init__(
        self,
        *,
        max_pages: int = 10,
        max_jobs: int = 100,
        fetch_details: bool = True,
        detail_budget: int = 80,
    ) -> None:
        self.max_pages = max_pages
        self.max_jobs = max_jobs
        self.fetch_details = fetch_details
        self.detail_budget = detail_budget

    async def fetch_jobs(
        self,
        target: CompanyBoardTarget,
        client: AsyncHttpClient,
    ) -> ConnectorDiscoveryResult:
        host = (target.board_host or "").strip()
        domain = (target.board_site or "").strip()
        if not host or not domain:
            return build_non_fetch_result(
                target,
                connector_name=self.connector_name,
                status=DiscoveryStatus.UNSUPPORTED,
                error_details=(
                    f"Missing verified Eightfold host/domain for '{target.company_name}' "
                    "(refusing to guess domain parameter)"
                ),
            )

        started_at = utcnow()
        t0 = time.monotonic()
        base_search = f"https://{host}/api/pcsx/search"
        location_param = "India" if target.india_first else ""

        accumulated: list[DiscoveredRawJob] = []
        warnings: list[str] = []
        seen_ids: set[str] = set()
        pages_fetched = 0
        start_offset = 0
        total_count: int | None = None
        last_http_status: int | None = None
        partial_reason: str | None = None
        detail_budget_left = self.detail_budget
        first_endpoint = f"{base_search}?domain={domain}&query=&location={location_param}&start=0"

        while pages_fetched < self.max_pages:
            endpoint = f"{base_search}?domain={domain}&query=&location={location_param}&start={start_offset}"
            res = await client.get(endpoint, headers={"Accept": "application/json"})
            last_http_status = res.status_code

            parsed, err_status, err_msg = parse_json_api_response(res)
            if err_status is not None:
                if pages_fetched == 0:
                    return build_discovery_result(
                        target,
                        connector_name=self.connector_name,
                        source_endpoint=endpoint,
                        status=err_status,
                        raw_jobs=[],
                        started_at=started_at,
                        duration_ms=int((time.monotonic() - t0) * 1000),
                        pages_fetched=0,
                        http_status=last_http_status,
                        error_details=err_msg,
                        source_coverage=SourceCoverage.NONE,
                    )
                partial_reason = f"Eightfold pagination interrupted at start={start_offset}: {err_msg}"
                break

            data = parsed.get("data") if isinstance(parsed, dict) else None
            positions = data.get("positions") if isinstance(data, dict) else None
            if not isinstance(positions, list):
                msg = f"Unexpected Eightfold JSON structure at start={start_offset}"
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
                        http_status=last_http_status,
                        error_details=msg,
                        source_coverage=SourceCoverage.NONE,
                    )
                partial_reason = msg
                break

            pages_fetched += 1
            if isinstance(data.get("count"), int):
                total_count = data["count"]

            if not positions:
                break

            for item in positions:
                if not isinstance(item, dict):
                    warnings.append("Skipped malformed non-object Eightfold position")
                    continue
                pos_id = str(item.get("id") or "").strip()
                if pos_id and pos_id in seen_ids:
                    continue
                if pos_id:
                    seen_ids.add(pos_id)

                if len(accumulated) >= self.max_jobs:
                    partial_reason = f"Stopped at configured max_jobs={self.max_jobs} cap (total={total_count})"
                    break

                _, pre_locs = _extract_eightfold_locations(item)
                if target.india_first and pre_locs and not is_india_or_remote_india(locations=pre_locs):
                    continue

                detail_data: dict[str, Any] | None = None
                title_str = str(item.get("name") or "")
                if self.fetch_details and pos_id and should_fetch_detail_for_title(title_str, detail_budget_left):
                    detail_budget_left = max(0, detail_budget_left - 1)
                    detail_url = (
                        f"https://{host}/api/pcsx/position_details"
                        f"?domain={domain}&position_id={pos_id}&hl=en"
                    )
                    dres = await client.get(detail_url, headers={"Accept": "application/json"})
                    dparsed, derr_status, derr_msg = parse_json_api_response(dres)
                    if derr_status is None and isinstance(dparsed, dict) and isinstance(dparsed.get("data"), dict):
                        detail_data = dparsed["data"]
                    elif derr_status == DiscoveryStatus.BLOCKED:
                        partial_reason = f"Eightfold detail blocked: {derr_msg}"
                        break
                    else:
                        warnings.append(f"Eightfold detail skipped for {pos_id}: {derr_msg}")

                src_for_loc = detail_data if isinstance(detail_data, dict) else item
                joined_loc, loc_list = _extract_eightfold_locations(src_for_loc)
                if target.india_first and not is_india_or_remote_india(
                    locations=loc_list,
                    workplace_text=joined_loc,
                ):
                    continue

                accumulated.append(
                    _map_eightfold_job(
                        item,
                        detail_data,
                        host=host,
                        domain=domain,
                        target=target,
                        source_endpoint=endpoint,
                    )
                )

            if partial_reason:
                break

            start_offset += len(positions)
            if total_count is not None and start_offset >= total_count:
                break

        if (
            partial_reason is None
            and pages_fetched >= self.max_pages
            and total_count is not None
            and start_offset < total_count
        ):
            partial_reason = f"Reached configured max_pages={self.max_pages} cap (total={total_count})"

        if partial_reason:
            status = DiscoveryStatus.PARTIAL
            pagination_complete = False
            coverage = SourceCoverage.PARTIAL
            warnings.append(partial_reason)
        elif not accumulated:
            status = DiscoveryStatus.EMPTY_SUCCESS
            pagination_complete = True
            coverage = SourceCoverage.FULL
        else:
            status = DiscoveryStatus.SUCCESS
            pagination_complete = True
            coverage = SourceCoverage.FULL

        return build_discovery_result(
            target,
            connector_name=self.connector_name,
            source_endpoint=first_endpoint,
            status=status,
            raw_jobs=accumulated,
            started_at=started_at,
            duration_ms=int((time.monotonic() - t0) * 1000),
            pages_fetched=pages_fetched,
            http_status=last_http_status,
            error_details=partial_reason,
            warnings=warnings,
            is_full_sync=(status in {DiscoveryStatus.SUCCESS, DiscoveryStatus.EMPTY_SUCCESS} and not target.india_first),
            pagination_complete=pagination_complete,
            source_coverage=coverage,
        )
