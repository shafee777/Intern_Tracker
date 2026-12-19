"""Kula ATS public careers Next.js RSC payload connector (https://careers.kula.ai/<slug>)."""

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
from intern_tracker.http.client import detect_access_block

_NEXT_F_PUSH_RX = re.compile(r'self\.__next_f\.push\(\[\d+,"((?:\\.|[^"\\])*)"\]\)', re.DOTALL)
_RSC_TEXT_HEADER_RX = re.compile(rb"(?:^|\n)([0-9a-f]+):T([0-9a-f]+),")
_JSON_LD_RX = re.compile(r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', re.DOTALL | re.I)


def _extract_kula_jsonld_description(html_text: str) -> str | None:
    for match in _JSON_LD_RX.finditer(html_text):
        try:
            obj = json.loads(match.group(1))
        except Exception:
            continue
        candidates = obj if isinstance(obj, list) else [obj]
        for cand in candidates:
            if isinstance(cand, dict) and cand.get("@type") == "JobPosting":
                desc = cand.get("description")
                if isinstance(desc, str) and desc.strip():
                    return desc.strip()
    return None


def _decode_rsc_stream(html: str) -> str:
    parts: list[str] = []
    for match in _NEXT_F_PUSH_RX.finditer(html):
        raw_chunk = match.group(1)
        try:
            parts.append(json.loads(f'"{raw_chunk}"'))
        except Exception:
            parts.append(raw_chunk)
    return "".join(parts)


def _extract_rsc_text_blocks(stream: str) -> dict[str, str]:
    blocks: dict[str, str] = {}
    stream_bytes = stream.encode("utf-8", errors="ignore")
    for match in _RSC_TEXT_HEADER_RX.finditer(stream_bytes):
        ref_id = match.group(1).decode("ascii", errors="ignore")
        byte_len = int(match.group(2).decode("ascii"), 16)
        start = match.end()
        blocks[ref_id] = stream_bytes[start : start + byte_len].decode("utf-8", errors="replace")
    return blocks


def _extract_kula_jobs_array(stream: str) -> tuple[list[dict[str, Any]] | None, bool]:
    match = re.search(r'"jobs"\s*:\s*\[', stream)
    if match:
        arr_start = stream.find("[", match.start())
        try:
            parsed, _ = json.JSONDecoder().raw_decode(stream, arr_start)
            if isinstance(parsed, list):
                return [item for item in parsed if isinstance(item, dict)], True
        except Exception:
            return None, False
    return None, False


def _extract_kula_locations(item: dict[str, Any]) -> tuple[str | None, str | None, list[str], str | None]:
    ats_job = item.get("ats_job") if isinstance(item.get("ats_job"), dict) else {}
    offices = ats_job.get("offices") if isinstance(ats_job.get("offices"), list) else []
    locs: list[str] = []
    country_code: str | None = None
    workplace = ats_job.get("workplace")
    for office in offices:
        if not isinstance(office, dict):
            continue
        loc = office.get("location")
        if isinstance(loc, str) and loc.strip():
            locs.append(loc.strip())
        else:
            parts = [
                str(office.get(k)).strip()
                for k in ("city", "state", "country")
                if isinstance(office.get(k), str) and str(office.get(k)).strip()
            ]
            if parts:
                locs.append(", ".join(parts))
        if country_code is None and isinstance(office.get("country_code"), str) and office["country_code"].strip():
            country_code = office["country_code"].strip()
        if not workplace and isinstance(office.get("workplace"), str) and office["workplace"].strip():
            workplace = office["workplace"].strip()
    return join_unique_locations(*locs), country_code, locs, (str(workplace).strip() if workplace else None)


def _map_kula_job(
    item: dict[str, Any],
    *,
    slug: str,
    html_text: str,
    rsc_texts: dict[str, str],
    target: CompanyBoardTarget,
    source_endpoint: str,
) -> DiscoveredRawJob:
    raw_id = item.get("id")
    external_id = str(raw_id).strip() if raw_id is not None and str(raw_id).strip() else None
    ats_job = item.get("ats_job") if isinstance(item.get("ats_job"), dict) else {}
    dept_obj = ats_job.get("ats_department") if isinstance(ats_job.get("ats_department"), dict) else {}
    dept_name = dept_obj.get("name")

    raw_desc = ats_job.get("job_description")
    desc: str | None = None
    if isinstance(raw_desc, str):
        if raw_desc.startswith("$") and len(raw_desc) > 1:
            desc = rsc_texts.get(raw_desc[1:])
        else:
            desc = raw_desc

    joined_loc, _, loc_list, workplace = _extract_kula_locations(item)

    job_url = f"https://careers.kula.ai/{slug}"
    if external_id:
        href_m = re.search(
            rf'href="(/{re.escape(slug)}/{re.escape(external_id)}[^"]*)"',
            html_text,
        )
        if href_m:
            job_url = f"https://careers.kula.ai{href_m.group(1)}"

    emp_raw = ats_job.get("work_type_name") or ats_job.get("employment_type")

    return DiscoveredRawJob(
        company_id=target.company_id,
        source_provider="Kula",
        connector_name="kula_rsc_html",
        source_board_identifier=target.ats_identifier or slug,
        source_scope=target.source_scope,
        external_job_id=external_id,
        original_title=item.get("title").strip() if isinstance(item.get("title"), str) else None,
        original_description=desc,
        original_location=joined_loc,
        department=dept_name.strip() if isinstance(dept_name, str) and dept_name.strip() else None,
        category=dept_name.strip() if isinstance(dept_name, str) and dept_name.strip() else None,
        employment_type_raw=str(emp_raw).strip() if isinstance(emp_raw, str) and emp_raw.strip() else None,
        workplace_raw=workplace,
        published_at=item.get("launch_at") if isinstance(item.get("launch_at"), str) else None,
        original_job_url=job_url,
        application_url=job_url,
        source_url=source_endpoint,
        raw_payload=dict(item),
        extraction_metadata={
            "kula_slug": slug,
            "kula_locations": loc_list,
            "description_resolved": bool(desc),
        },
    )


class KulaConnector(JobBoardConnector):
    """Connector for Kula ATS hosted career pages (careers.kula.ai/<slug>)."""

    provider_name = "Kula"
    connector_name = "kula_rsc_html"

    def __init__(self, *, max_jobs: int = 250, fetch_details: bool = True, detail_budget: int = 80) -> None:
        self.max_jobs = max_jobs
        self.fetch_details = fetch_details
        self.detail_budget = detail_budget

    async def fetch_jobs(
        self,
        target: CompanyBoardTarget,
        client: AsyncHttpClient,
    ) -> ConnectorDiscoveryResult:
        slug = (target.board_site or target.board_host or "").strip()
        if not slug:
            return build_non_fetch_result(
                target,
                connector_name=self.connector_name,
                status=DiscoveryStatus.UNSUPPORTED,
                error_details=f"Missing verified Kula board slug for '{target.company_name}'",
            )

        started_at = utcnow()
        t0 = time.monotonic()
        endpoint = f"https://careers.kula.ai/{slug}"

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
                error_details=block_reason or f"HTTP {res.status_code} blocked on Kula board",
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
                error_details=f"HTTP {res.status_code} from Kula board {endpoint}",
                source_coverage=SourceCoverage.NONE,
            )

        stream = _decode_rsc_stream(res.text)
        jobs_list, found = _extract_kula_jobs_array(stream)
        if not found or jobs_list is None:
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
                error_details="Kula RSC jobs payload not found in HTML response",
                source_coverage=SourceCoverage.NONE,
            )

        rsc_texts = _extract_rsc_text_blocks(stream)
        raw_jobs: list[DiscoveredRawJob] = []
        warnings: list[str] = []
        capped = False
        detail_budget_left = self.detail_budget

        for item in jobs_list:
            if item.get("listed") is False or item.get("is_confidential") is True or item.get("on_career_page") is False:
                continue
            if len(raw_jobs) >= self.max_jobs:
                capped = True
                warnings.append(f"Stopped at configured max_jobs={self.max_jobs} cap")
                break
            joined_loc, country_code, loc_list, workplace = _extract_kula_locations(item)
            if target.india_first and loc_list and not is_india_or_remote_india(
                country_code=country_code,
                locations=loc_list,
                workplace_text=joined_loc or workplace,
            ):
                continue
            raw_job = _map_kula_job(
                item,
                slug=slug,
                html_text=res.text,
                rsc_texts=rsc_texts,
                target=target,
                source_endpoint=endpoint,
            )
            if (
                self.fetch_details
                and (not raw_job.original_description or len(raw_job.original_description.strip()) < 50)
                and raw_job.original_job_url
                and raw_job.original_job_url != endpoint
                and should_fetch_detail_for_title(raw_job.original_title, detail_budget_left)
            ):
                detail_budget_left = max(0, detail_budget_left - 1)
                dres = await client.get(
                    raw_job.original_job_url,
                    headers={"Accept": "text/html,application/xhtml+xml"},
                )
                if dres.ok and dres.text:
                    ld_desc = _extract_kula_jsonld_description(dres.text)
                    if ld_desc:
                        raw_job = raw_job.model_copy(
                            update={
                                "original_description": ld_desc,
                                "extraction_metadata": {
                                    **raw_job.extraction_metadata,
                                    "description_resolved": True,
                                    "description_source": "jsonld_detail",
                                },
                            }
                        )
            raw_jobs.append(raw_job)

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
            duration_ms=duration_ms,
            pages_fetched=1,
            http_status=res.status_code,
            error_details=warnings[0] if capped else None,
            warnings=warnings,
            is_full_sync=(not capped and not target.india_first),
            pagination_complete=pagination_complete,
            source_coverage=coverage,
        )
