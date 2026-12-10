"""Isolated adapter for the `openroles` library (read-only, bounded, no guessing)."""

from __future__ import annotations

import asyncio
import io
import logging
import time
import uuid
from typing import Any
from urllib.parse import urlparse

from benchmark.config import (
    BENCHMARK_USER_AGENT,
    MAX_COMPANY_TIMEOUT_SECONDS,
    MAX_LISTING_PAGES,
)
from benchmark.schemas import ExtractedJobRecord, LibraryRunResult, ManifestCompanyEntry
from benchmark.source_validator import validate_and_normalize_jobs

_CANONICAL_ATS_MAP: dict[str, str] = {
    "greenhouse": "Greenhouse",
    "lever": "Lever",
    "ashby": "Ashby",
    "workday": "Workday",
    "workable": "Workable",
    "teamtailor": "Teamtailor",
    "personio": "Personio",
    "recruitee": "Recruitee",
    "rippling": "Rippling",
    "jazzhr": "JazzHR",
    "gem": "Gem",
    "polymer": "Polymer",
    "manatal": "Manatal",
    "homerun": "Homerun",
    "clearcompany": "ClearCompany",
    "careersite": "Custom/JSON-LD",
}


class _LogCaptureHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())


def inspect_openroles_library() -> dict[str, Any]:
    """Inspect installed `openroles` version, capabilities, and MCP/LLM status."""
    import openroles
    from openroles import discover, models

    return {
        "package_name": "openroles",
        "version": getattr(openroles, "__version__", "unknown"),
        "python_requires": ">=3.9",
        "runtime_dependencies": [],
        "supported_ats": list(models.ATS),
        "unsupported_detected_patterns": [name for name, _, _ in discover.UNSUPPORTED],
        "llm_integration": False,
        "browser_automation": False,
        "mcp_server_present": True,
        "mcp_required_for_python_backend": False,
        "license": "MIT",
    }


def _map_detection_method(found: str) -> str:
    if found == "named":
        return "recognized_ats_hostname"
    if found == "linked":
        return "official_careers_page_link"
    if found == "guessed":
        return "guess_or_heuristic"
    return "unknown"


def _board_source_url(board: Any, target_url: str) -> str:
    if getattr(board, "found", "") == "linked":
        return target_url
    ats = getattr(board, "ats", "")
    token = getattr(board, "token", "")
    if ats == "greenhouse":
        return f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs?content=true"
    if ats == "lever":
        return f"https://api.lever.co/v0/postings/{token}?mode=json"
    if ats == "ashby":
        return f"https://api.ashbyhq.com/posting-api/job-board/{token}"
    if ats == "polymer":
        return f"https://api.polymer.co/v1/hire/organizations/{token}/jobs"
    if ats == "workday" and "/" in token:
        host_part, site = token.split("/", 1)
        return f"https://{host_part}.myworkdayjobs.com/{site}"
    return target_url


def _convert_openroles_job(
    job: Any,
    *,
    source_page_url: str,
    extraction_method: str,
) -> ExtractedJobRecord:
    title = getattr(job, "title", None) or None
    url = getattr(job, "url", None) or None
    ext_id = getattr(job, "id", None) or None
    location = getattr(job, "location", None) or None
    if not location:
        locs = getattr(job, "locations", None) or []
        if locs:
            location = "; ".join(str(x) for x in locs if x)
    desc = getattr(job, "description", None) or None
    emp_type = getattr(job, "employment_type", None) or None
    dept = getattr(job, "department", None) or None
    posted = getattr(job, "posted", None) or None

    snippets: list[str] = []
    if title:
        snippets.append(f"title={title}")
    if location:
        snippets.append(f"location={location}")
    if desc:
        snippets.append(f"desc_preview={desc[:160]}")

    raw_dict = job.to_dict() if hasattr(job, "to_dict") else {}
    return ExtractedJobRecord(
        original_title=title,
        original_job_url=url,
        application_url=url,
        external_job_id=ext_id,
        location=location,
        description=desc,
        employment_type=emp_type,
        department_team=dept,
        posted_date=posted,
        source_page_url=source_page_url,
        extraction_method=extraction_method,
        evidence_snippets=snippets,
        raw_source_data=raw_dict,
    )


def _run_openroles_sync(
    entry: ManifestCompanyEntry,
    *,
    benchmark_id: str,
    allow_careersite_fallback: bool = True,
) -> LibraryRunResult:
    import urllib.error
    import openroles
    from openroles import _http as or_http
    from openroles.models import Board, BoardError, RobotsDisallowed

    target_url = entry.benchmark_target_url
    version = getattr(openroles, "__version__", "unknown")
    if not target_url:
        return LibraryRunResult(
            benchmark_id=benchmark_id,
            company_id=entry.company_id,
            company_name=entry.company_name,
            library_name="openroles",
            library_version=version,
            execution_status="SKIPPED",
            official_careers_url=entry.official_careers_url,
            target_url_used=None,
            extraction_error="No official careers URL or company website available",
        )

    openroles.configure(
        user_agent=BENCHMARK_USER_AGENT,
        cache_dir=False,
        respect_ai_input=True,
    )
    or_http.TIMEOUT = 15

    # Track HTTP requests, status codes, redirects, and rate limits passively
    metrics: dict[str, Any] = {
        "requests": 0,
        "status_codes": [],
        "final_url": target_url,
        "rate_limit_events": 0,
        "blocked_status": None,
        "blocked_reason": None,
    }
    orig_urlopen = or_http._urlopen

    def _wrapped_urlopen(req: Any, timeout: Any) -> Any:
        metrics["requests"] += 1
        try:
            resp = orig_urlopen(req, timeout=timeout)
            status = getattr(resp, "status", None)
            if status is not None:
                metrics["status_codes"].append(int(status))
            if getattr(req, "full_url", None):
                metrics["final_url"] = str(req.full_url)
            return resp
        except urllib.error.HTTPError as exc:
            metrics["status_codes"].append(int(exc.code))
            if exc.code in (429, 503):
                metrics["rate_limit_events"] += 1
            if exc.code in (401, 403):
                metrics["blocked_status"] = int(exc.code)
                metrics["blocked_reason"] = f"HTTP {exc.code} Forbidden/Unauthorized"
            if exc.headers and exc.headers.get("Location"):
                metrics["final_url"] = str(exc.headers.get("Location"))
            raise

    log_handler = _LogCaptureHandler()
    or_logger = logging.getLogger("openroles")
    or_logger.addHandler(log_handler)

    start = time.monotonic()
    or_http._urlopen = _wrapped_urlopen
    try:
        # Phase 1: Detection only (never pass bare company name so slug guessing is avoided)
        boards = openroles.detect(target_url)
        # Filter out guessed boards from being treated as verified
        non_guessed = [b for b in boards if getattr(b, "found", "") != "guessed"]
        guessed = [b for b in boards if getattr(b, "found", "") == "guessed"]

        detected_provider = "Unknown"
        detected_board_id: str | None = None
        detection_method = "unknown"
        board_source_url: str | None = None
        notes: list[str] = []

        if non_guessed:
            primary_board = non_guessed[0]
            detected_provider = _CANONICAL_ATS_MAP.get(
                primary_board.ats, primary_board.ats.title()
            )
            detected_board_id = primary_board.token
            detection_method = _map_detection_method(primary_board.found)
            board_source_url = _board_source_url(primary_board, target_url)
        elif guessed:
            notes.append(
                f"openroles returned guessed board(s) {[str(b) for b in guessed]}; "
                "refusing to treat guessed board as verified"
            )
            detection_method = "guess_or_heuristic"

        # Check logged unsupported ATS messages from openroles.discover.in_page
        unsupported_note = next(
            (m for m in log_handler.messages if "which openroles cannot read:" in m),
            None,
        )
        if unsupported_note:
            notes.append(unsupported_note)

        # Phase 2: Extraction (kept distinct from detection)
        extracted_raw: list[Any] = []
        fetch_report: dict[str, Any] = {}
        num_pages = 0
        pagination_complete = False
        execution_status = "EMPTY_SUCCESS"
        extraction_error: str | None = None
        blocked_reason: str | None = metrics["blocked_reason"]
        extraction_method = "openroles_api"

        if non_guessed:
            primary_board = non_guessed[0]
            try:
                if primary_board.ats == "workday":
                    # Enforce max 3 pages (20 per page -> 60 jobs) and skip per-job detail bursts
                    extracted_raw = openroles.fetch(
                        primary_board,
                        limit=MAX_LISTING_PAGES * 20,
                        details=False,
                        report=fetch_report,
                    )
                    num_pages = min(MAX_LISTING_PAGES, max(1, (len(extracted_raw) + 19) // 20))
                    # Workday boards often exceed 60 postings; mark incomplete when capped at limit
                    pagination_complete = len(extracted_raw) < (MAX_LISTING_PAGES * 20)
                    extraction_method = "openroles_workday_cxs_api"
                elif primary_board.ats == "polymer":
                    extracted_raw = openroles.fetch(
                        primary_board,
                        limit=MAX_LISTING_PAGES * 20,
                        details=False,
                        report=fetch_report,
                    )
                    num_pages = 1
                    pagination_complete = len(extracted_raw) < (MAX_LISTING_PAGES * 20)
                    extraction_method = "openroles_polymer_api"
                else:
                    extracted_raw = openroles.fetch(
                        primary_board,
                        details=False,
                        report=fetch_report,
                    )
                    num_pages = 1
                    pagination_complete = True
                    extraction_method = f"openroles_{primary_board.ats}_api"

                execution_status = "SUCCESS" if extracted_raw else "EMPTY_SUCCESS"
            except RobotsDisallowed as exc:
                execution_status = "BLOCKED"
                blocked_reason = str(exc)
            except BoardError as exc:
                err_s = str(exc)
                if "403" in err_s or "401" in err_s:
                    execution_status = "BLOCKED"
                    blocked_reason = err_s
                elif "not sent:" in err_s or "429" in err_s or "503" in err_s:
                    execution_status = "BLOCKED"
                    blocked_reason = err_s
                    metrics["rate_limit_events"] += 1
                else:
                    execution_status = "FAILED"
                    extraction_error = err_s
        elif unsupported_note:
            execution_status = "UNSUPPORTED"
            extraction_error = unsupported_note
        elif metrics["blocked_status"] in (401, 403):
            execution_status = "BLOCKED"
            blocked_reason = metrics["blocked_reason"]
        elif allow_careersite_fallback and entry.official_careers_url:
            # Try openroles's built-in sitemap + schema.org/JobPosting reader on official careers URLs
            try:
                cs_board = Board("careersite", target_url, "named")
                extracted_raw = openroles.fetch(
                    cs_board,
                    limit=20,
                    report=fetch_report,
                )
                pages_listed = int(fetch_report.get(str(cs_board), {}).get("pages_listed", 0))
                pages_read = int(fetch_report.get(str(cs_board), {}).get("pages_read", 0))
                num_pages = pages_read
                pagination_complete = pages_listed > 0 and pages_read >= pages_listed
                extraction_method = "openroles_careersite_sitemap_jsonld"
                if detected_provider == "Unknown" and extracted_raw:
                    detected_provider = "Custom/JSON-LD"
                    detection_method = "sitemap"
                    board_source_url = target_url
                execution_status = "SUCCESS" if extracted_raw else "EMPTY_SUCCESS"
            except RobotsDisallowed as exc:
                execution_status = "BLOCKED"
                blocked_reason = str(exc)
            except BoardError as exc:
                execution_status = "EMPTY_SUCCESS" if detected_provider == "Unknown" else "FAILED"
                extraction_error = str(exc)
        else:
            # Check if robots.txt blocked initial page read
            parsed_t = urlparse(target_url)
            ok_robots, why_robots = openroles.robots_allows(
                parsed_t.netloc, [parsed_t.path or "/"]
            )
            if not ok_robots:
                execution_status = "BLOCKED"
                blocked_reason = why_robots
            else:
                execution_status = "EMPTY_SUCCESS"
                extraction_error = "No supported ATS board detected on target page"

        converted_jobs = [
            _convert_openroles_job(
                j,
                source_page_url=board_source_url or target_url,
                extraction_method=extraction_method,
            )
            for j in extracted_raw
        ]
        validated_jobs = validate_and_normalize_jobs(
            company_id=entry.company_id,
            library_name="openroles",
            detected_provider=detected_provider,
            detected_board_identifier=detected_board_id,
            jobs=converted_jobs,
        )

        duration_ms = int((time.monotonic() - start) * 1000)
        last_status = metrics["status_codes"][-1] if metrics["status_codes"] else None
        if metrics["blocked_status"] and not last_status:
            last_status = metrics["blocked_status"]

        return LibraryRunResult(
            benchmark_id=benchmark_id,
            company_id=entry.company_id,
            company_name=entry.company_name,
            library_name="openroles",
            library_version=version,
            execution_status=execution_status,
            official_careers_url=entry.official_careers_url,
            target_url_used=target_url,
            detected_provider=detected_provider,
            detected_board_identifier=detected_board_id,
            provider_detection_method=detection_method,
            board_identifier_source_url=board_source_url,
            http_status=last_status,
            final_url_after_redirects=metrics["final_url"],
            duration_ms=duration_ms,
            number_of_pages=num_pages,
            number_of_jobs=len(validated_jobs),
            pagination_complete=pagination_complete,
            extraction_error=extraction_error,
            blocked_reason=blocked_reason,
            llm_used=False,
            llm_cost_usd=0.0,
            browser_used=False,
            http_request_count=metrics["requests"],
            rate_limit_events=metrics["rate_limit_events"],
            jobs=validated_jobs,
            notes=notes,
        )
    finally:
        or_http._urlopen = orig_urlopen
        or_logger.removeHandler(log_handler)


async def run_openroles_benchmark(
    entry: ManifestCompanyEntry,
    *,
    benchmark_id: str | None = None,
    timeout_seconds: float = MAX_COMPANY_TIMEOUT_SECONDS,
    allow_careersite_fallback: bool = True,
) -> LibraryRunResult:
    """Run openroles benchmark for one company inside a strict outer timeout boundary."""
    bid = benchmark_id or str(uuid.uuid4())
    start = time.monotonic()
    try:
        return await asyncio.wait_for(
            asyncio.to_thread(
                _run_openroles_sync,
                entry,
                benchmark_id=bid,
                allow_careersite_fallback=allow_careersite_fallback,
            ),
            timeout=timeout_seconds,
        )
    except asyncio.TimeoutError:
        import openroles

        return LibraryRunResult(
            benchmark_id=bid,
            company_id=entry.company_id,
            company_name=entry.company_name,
            library_name="openroles",
            library_version=getattr(openroles, "__version__", "unknown"),
            execution_status="TIMEOUT",
            official_careers_url=entry.official_careers_url,
            target_url_used=entry.benchmark_target_url,
            duration_ms=int((time.monotonic() - start) * 1000),
            extraction_error=f"Exceeded {timeout_seconds:.1f}s outer timeout",
            llm_used=False,
            browser_used=False,
        )
    except Exception as exc:  # noqa: BLE001
        import openroles

        return LibraryRunResult(
            benchmark_id=bid,
            company_id=entry.company_id,
            company_name=entry.company_name,
            library_name="openroles",
            library_version=getattr(openroles, "__version__", "unknown"),
            execution_status="FAILED",
            official_careers_url=entry.official_careers_url,
            target_url_used=entry.benchmark_target_url,
            duration_ms=int((time.monotonic() - start) * 1000),
            extraction_error=f"{type(exc).__name__}: {exc}",
            llm_used=False,
            browser_used=False,
        )
