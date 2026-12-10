"""Isolated adapter for `strata-harvest` (read-only, LLM disabled, no stealth bypass)."""

from __future__ import annotations

import asyncio
import importlib.util
import time
import uuid
from typing import Any
from urllib.parse import urlparse

from benchmark.config import BENCHMARK_USER_AGENT, MAX_COMPANY_TIMEOUT_SECONDS
from benchmark.schemas import ExtractedJobRecord, LibraryRunResult, ManifestCompanyEntry
from benchmark.source_validator import validate_and_normalize_jobs

_CANONICAL_PROVIDER_MAP: dict[str, str] = {
    "greenhouse": "Greenhouse",
    "lever": "Lever",
    "ashby": "Ashby",
    "workday": "Workday",
    "icims": "iCIMS",
    "rippling": "Rippling",
    "workable": "Workable",
    "bamboohr": "BambooHR",
    "smartrecruiters": "SmartRecruiters",
    "personio": "Personio",
    "jobvite": "Jobvite",
    "teamtailor": "Teamtailor",
    "recruitee": "Recruitee",
    "pinpoint": "Pinpoint",
    "breezy": "Breezy",
    "phenom": "Phenom",
    "eightfold": "Eightfold",
    "sap_successfactors": "SuccessFactors",
    "generic": "Custom",
    "unknown": "Unknown",
}


def inspect_strata_harvest_library() -> dict[str, Any]:
    """Inspect installed `strata-harvest` version, optional extras, and LLM/stealth flags."""
    import strata_harvest
    from strata_harvest.models import ATSProvider
    from strata_harvest.parsers.base import _REGISTRY

    return {
        "package_name": "strata-harvest",
        "version": getattr(strata_harvest, "__version__", "unknown"),
        "python_requires": ">=3.12",
        "core_dependencies": ["httpx>=0.27", "pydantic>=2.0"],
        "supported_ats_enum": [p.value for p in ATSProvider],
        "registered_parsers": {k.value: v.__name__ for k, v in _REGISTRY.items()},
        "llm_extra_installed": importlib.util.find_spec("litellm") is not None,
        "browser_extra_installed": importlib.util.find_spec("crawl4ai") is not None,
        "stealth_extra_installed": importlib.util.find_spec("curl_cffi") is not None,
        "exa_extra_installed": importlib.util.find_spec("exa_py") is not None,
        "llm_default_model": "gemini/gemini-2.5-flash",
        "llm_disable_mechanism": (
            "No explicit disable_llm flag on Crawler; LLM fallback is inactive when "
            "litellm ([llm] extra) is not installed and llm_provider=None"
        ),
        "license": "MIT",
    }


def _extract_board_identifier(ats_info: Any, target_url: str) -> tuple[str | None, str | None]:
    api_url = getattr(ats_info, "api_url", None)
    provider = getattr(ats_info.provider, "value", "unknown")
    if api_url:
        parsed = urlparse(api_url)
        parts = [p for p in parsed.path.strip("/").split("/") if p]
        if provider == "greenhouse" and "boards" in parts:
            idx = parts.index("boards")
            if idx + 1 < len(parts):
                return parts[idx + 1], api_url
        if provider == "lever" and "postings" in parts:
            idx = parts.index("postings")
            if idx + 1 < len(parts):
                return parts[idx + 1], api_url
        if provider == "smartrecruiters" and "companies" in parts:
            idx = parts.index("companies")
            if idx + 1 < len(parts):
                return parts[idx + 1], api_url

    if getattr(ats_info, "detection_method", "") == "url_pattern":
        parsed_t = urlparse(target_url)
        parts = [p for p in parsed_t.path.strip("/").split("/") if p]
        if provider in {"greenhouse", "lever", "ashby", "smartrecruiters", "workable", "rippling"} and parts:
            return parts[0], target_url
        if provider in {"workday", "recruitee", "bamboohr", "pinpoint", "breezy", "eightfold"}:
            return parsed_t.netloc.split(".")[0], target_url

    return None, (api_url or (target_url if provider != "unknown" else None))


def _map_detection_method(method: str) -> str:
    if method == "url_pattern":
        return "recognized_ats_hostname"
    if method == "dom_probe":
        return "official_careers_page_link"
    return "unknown"


def _convert_strata_job(
    listing: Any,
    *,
    source_page_url: str,
    extraction_method: str,
) -> ExtractedJobRecord:
    title = getattr(listing, "title", None)
    url = str(listing.url) if getattr(listing, "url", None) else None
    raw_data = getattr(listing, "raw_data", None) or {}
    ext_id = None
    if isinstance(raw_data, dict):
        raw_id = raw_data.get("id") or raw_data.get("jobId") or raw_data.get("requisitionId")
        if raw_id is not None:
            ext_id = str(raw_id)

    location = getattr(listing, "location", None)
    desc = getattr(listing, "description", None)
    emp_type = getattr(listing, "employment_type", None)
    dept = getattr(listing, "department", None)
    posted_dt = getattr(listing, "posted_date", None)
    posted_str = posted_dt.isoformat() if posted_dt is not None else None

    snippets: list[str] = []
    if title:
        snippets.append(f"title={title}")
    if location:
        snippets.append(f"location={location}")
    if desc:
        snippets.append(f"desc_preview={desc[:160]}")

    return ExtractedJobRecord(
        original_title=title,
        original_job_url=url,
        application_url=url,
        external_job_id=ext_id,
        location=location,
        description=desc,
        employment_type=emp_type,
        department_team=dept,
        posted_date=posted_str,
        source_page_url=source_page_url,
        extraction_method=extraction_method,
        evidence_snippets=snippets,
        raw_source_data=dict(raw_data) if isinstance(raw_data, dict) else {},
    )


async def run_strata_harvest_benchmark(
    entry: ManifestCompanyEntry,
    *,
    benchmark_id: str | None = None,
    timeout_seconds: float = MAX_COMPANY_TIMEOUT_SECONDS,
) -> LibraryRunResult:
    """Run strata-harvest ATS detection + extraction safely with LLM & stealth disabled."""
    import strata_harvest
    from strata_harvest.crawler import create_crawler
    from strata_harvest.detector import detect_ats
    from strata_harvest.models import ATSProvider
    from strata_harvest.utils import http as sh_http
    from strata_harvest.utils import robots as sh_robots
    from strata_harvest import crawler as sh_crawler
    from strata_harvest import detector as sh_detector
    from strata_harvest.parsers import ashby as sh_ashby
    from strata_harvest.parsers import greenhouse as sh_greenhouse
    from strata_harvest.parsers import lever as sh_lever
    from strata_harvest.parsers import smartrecruiters as sh_sr

    bid = benchmark_id or str(uuid.uuid4())
    version = getattr(strata_harvest, "__version__", "unknown")
    target_url = entry.benchmark_target_url
    if not target_url:
        return LibraryRunResult(
            benchmark_id=bid,
            company_id=entry.company_id,
            company_name=entry.company_name,
            library_name="strata-harvest",
            library_version=version,
            execution_status="SKIPPED",
            official_careers_url=entry.official_careers_url,
            target_url_used=None,
            extraction_error="No official careers URL or company website available",
        )

    # Safety assertion: ensure LLM fallback and stealth bypass extras are absent/disabled
    if importlib.util.find_spec("litellm") is not None:
        return LibraryRunResult(
            benchmark_id=bid,
            company_id=entry.company_id,
            company_name=entry.company_name,
            library_name="strata-harvest",
            library_version=version,
            execution_status="FAILED",
            official_careers_url=entry.official_careers_url,
            target_url_used=target_url,
            extraction_error="Safety guard: litellm is installed; refusing automatic LLM execution",
        )

    metrics: dict[str, Any] = {
        "requests": 0,
        "status_codes": [],
        "page_status_codes": [],
        "rate_limit_events": 0,
        "last_error": None,
        "blocked_status": None,
        "robots_status": None,
        "robots_content_len": None,
        "robots_error": None,
    }
    orig_safe_fetch = sh_http.safe_fetch

    async def _tracked_safe_fetch(*args: Any, **kwargs: Any) -> Any:
        metrics["requests"] += 1
        req_url = str(args[0]) if args else str(kwargs.get("url", ""))
        res = await orig_safe_fetch(*args, **kwargs)
        is_robots = req_url.endswith("/robots.txt")
        if is_robots:
            metrics["robots_status"] = getattr(res, "status_code", None)
            content = getattr(res, "content", None)
            metrics["robots_content_len"] = len(content) if content is not None else 0
            metrics["robots_error"] = getattr(res, "error", None)
        if getattr(res, "status_code", None) is not None:
            sc = int(res.status_code)
            metrics["status_codes"].append(sc)
            if not is_robots:
                metrics["page_status_codes"].append(sc)
                if sc in (401, 403):
                    metrics["blocked_status"] = sc
            if sc == 429:
                metrics["rate_limit_events"] += 1
        if getattr(res, "error", None):
            metrics["last_error"] = str(res.error)
        return res

    sh_http.safe_fetch = _tracked_safe_fetch
    sh_robots.safe_fetch = _tracked_safe_fetch
    sh_crawler.safe_fetch = _tracked_safe_fetch
    sh_detector.safe_fetch = _tracked_safe_fetch
    sh_ashby.safe_fetch = _tracked_safe_fetch
    sh_greenhouse.safe_fetch = _tracked_safe_fetch
    sh_lever.safe_fetch = _tracked_safe_fetch
    sh_sr.safe_fetch = _tracked_safe_fetch

    start = time.monotonic()
    try:
        async def _execute() -> LibraryRunResult:
            # Phase 1: Separate ATS detection
            ats_info = await detect_ats(
                target_url,
                timeout=15.0,
                user_agent=BENCHMARK_USER_AGENT,
                allow_private=False,
            )
            detected_provider = _CANONICAL_PROVIDER_MAP.get(
                ats_info.provider.value, ats_info.provider.value.title()
            )
            board_id, board_src_url = _extract_board_identifier(ats_info, target_url)
            det_method = _map_detection_method(ats_info.detection_method)

            # Phase 2: Scraping/extraction with LLM disabled and conservative pacing
            crawler = create_crawler(
                rate_limit=0.5,
                per_domain_rate=0.5,
                timeout=15.0,
                user_agent=BENCHMARK_USER_AGENT,
                headless=False,
                llm_provider=None,
                llm_api_key=None,
                allow_private=False,
                respect_robots=True,
            )
            scrape_res = await crawler.scrape(target_url)

            # Update provider if crawler's second-pass detection discovered one
            scrape_provider_val = scrape_res.ats_info.provider.value
            if detected_provider == "Unknown" and scrape_provider_val != "unknown":
                detected_provider = _CANONICAL_PROVIDER_MAP.get(
                    scrape_provider_val, scrape_provider_val.title()
                )
                board_id, board_src_url = _extract_board_identifier(
                    scrape_res.ats_info, target_url
                )
                det_method = _map_detection_method(scrape_res.ats_info.detection_method)

            last_status = (
                metrics["blocked_status"]
                or (
                    metrics["page_status_codes"][-1]
                    if metrics["page_status_codes"]
                    else (metrics["status_codes"][-1] if metrics["status_codes"] else None)
                )
            )
            blocked_reason: str | None = None
            extraction_error: str | None = scrape_res.error

            notes: list[str] = []
            if metrics["blocked_status"] in (401, 403):
                execution_status = "BLOCKED"
                blocked_reason = f"HTTP {metrics['blocked_status']} access restricted"
            elif scrape_res.error and "robots.txt disallows" in scrape_res.error.lower():
                execution_status = "BLOCKED"
                r_stat = metrics["robots_status"]
                r_len = metrics["robots_content_len"]
                r_err = metrics["robots_error"]
                if r_stat == 200 and (r_len or 0) > 0 and not r_err:
                    blocked_reason = f"Blocked by site robots.txt directive ({scrape_res.error})"
                else:
                    blocked_reason = (
                        f"Library limitation (strata-harvest RobotsTxtChecker fails closed when "
                        f"robots.txt status={r_stat}, len={r_len}, error={r_err}): {scrape_res.error}"
                    )
                    notes.append(
                        "strata-harvest 0.1.11 RobotsTxtChecker leaves RobotFileParser unparsed on "
                        "404/empty/timeout instead of allowing per permissive default"
                    )
            elif scrape_res.jobs:
                execution_status = "SUCCESS"
            elif scrape_res.error:
                execution_status = "FAILED"
            elif scrape_res.fetch_ok:
                execution_status = "EMPTY_SUCCESS"
            else:
                execution_status = "FAILED"
                extraction_error = metrics["last_error"] or "Fetch failed"

            # Pagination completeness assessment from observed strata-harvest behavior
            if scrape_res.jobs and ats_info.provider in {
                ATSProvider.GREENHOUSE,
                ATSProvider.ASHBY,
            }:
                pagination_complete = True
            elif scrape_res.jobs and ats_info.provider == ATSProvider.LEVER:
                pagination_complete = len(scrape_res.jobs) < 100
            else:
                pagination_complete = False

            ext_method = (
                f"strata_harvest_{scrape_provider_val}"
                if scrape_provider_val != "unknown"
                else "strata_harvest_fallback"
            )
            converted_jobs = [
                _convert_strata_job(
                    j,
                    source_page_url=board_src_url or target_url,
                    extraction_method=ext_method,
                )
                for j in scrape_res.jobs
            ]
            validated_jobs = validate_and_normalize_jobs(
                company_id=entry.company_id,
                library_name="strata-harvest",
                detected_provider=detected_provider,
                detected_board_identifier=board_id,
                jobs=converted_jobs,
            )

            if ats_info.provider == ATSProvider.UNKNOWN and not scrape_res.jobs:
                notes.append(
                    "ATS unknown and litellm ([llm] extra) is disabled; no LLM extraction performed"
                )

            return LibraryRunResult(
                benchmark_id=bid,
                company_id=entry.company_id,
                company_name=entry.company_name,
                library_name="strata-harvest",
                library_version=version,
                execution_status=execution_status,
                official_careers_url=entry.official_careers_url,
                target_url_used=target_url,
                detected_provider=detected_provider,
                detected_board_identifier=board_id,
                provider_detection_method=det_method,
                board_identifier_source_url=board_src_url,
                http_status=last_status,
                final_url_after_redirects=scrape_res.url,
                duration_ms=int((time.monotonic() - start) * 1000),
                number_of_pages=1 if scrape_res.fetch_ok else 0,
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

        return await asyncio.wait_for(_execute(), timeout=timeout_seconds)
    except asyncio.TimeoutError:
        return LibraryRunResult(
            benchmark_id=bid,
            company_id=entry.company_id,
            company_name=entry.company_name,
            library_name="strata-harvest",
            library_version=version,
            execution_status="TIMEOUT",
            official_careers_url=entry.official_careers_url,
            target_url_used=target_url,
            duration_ms=int((time.monotonic() - start) * 1000),
            extraction_error=f"Exceeded {timeout_seconds:.1f}s outer timeout",
            llm_used=False,
            browser_used=False,
            http_request_count=metrics["requests"],
        )
    except Exception as exc:  # noqa: BLE001
        return LibraryRunResult(
            benchmark_id=bid,
            company_id=entry.company_id,
            company_name=entry.company_name,
            library_name="strata-harvest",
            library_version=version,
            execution_status="FAILED",
            official_careers_url=entry.official_careers_url,
            target_url_used=target_url,
            duration_ms=int((time.monotonic() - start) * 1000),
            extraction_error=f"{type(exc).__name__}: {exc}",
            llm_used=False,
            browser_used=False,
            http_request_count=metrics["requests"],
        )
    finally:
        sh_http.safe_fetch = orig_safe_fetch
        sh_robots.safe_fetch = orig_safe_fetch
        sh_crawler.safe_fetch = orig_safe_fetch
        sh_detector.safe_fetch = orig_safe_fetch
        sh_ashby.safe_fetch = orig_safe_fetch
        sh_greenhouse.safe_fetch = orig_safe_fetch
        sh_lever.safe_fetch = orig_safe_fetch
        sh_sr.safe_fetch = orig_safe_fetch
