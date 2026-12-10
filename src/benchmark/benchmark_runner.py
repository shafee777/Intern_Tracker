"""Read-only benchmark orchestrator for baseline, openroles, and strata-harvest."""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable

from benchmark.config import (
    DEFAULT_DB_PATH,
    MAX_COMPANY_TIMEOUT_SECONDS,
    capture_db_integrity_snapshot,
    verify_db_integrity,
)
from benchmark.metrics import compute_library_metrics
from benchmark.openroles_adapter import inspect_openroles_library, run_openroles_benchmark
from benchmark.schemas import (
    BenchmarkManifest,
    LibraryRunResult,
    ManifestCompanyEntry,
)
from benchmark.strata_harvest_adapter import (
    inspect_strata_harvest_library,
    run_strata_harvest_benchmark,
)

SUPPORTED_BASELINE_CONNECTOR_PROVIDERS = {"Greenhouse", "Lever"}


def build_baseline_result(
    entry: ManifestCompanyEntry,
    *,
    benchmark_id: str,
) -> LibraryRunResult:
    """Construct baseline result strictly from existing persisted & dry-run findings (read-only)."""
    provider = entry.current_proposed_ats_provider or "Unknown"
    dry_status = entry.dry_run_enrichment_status or entry.persisted_enrichment_status

    if dry_status in {"VERIFIED", "PARTIALLY_VERIFIED"}:
        if provider in SUPPORTED_BASELINE_CONNECTOR_PROVIDERS and entry.current_proposed_ats_identifier:
            exec_status = "CONNECTOR_SUPPORTED_READY"
        elif provider != "Unknown":
            exec_status = "ATS_DETECTED_NO_CONNECTOR"
        else:
            exec_status = "CAREERS_ONLY_ATS_UNKNOWN"
    elif dry_status == "FAILED":
        exec_status = "FAILED"
    else:
        exec_status = entry.dry_run_coverage_status or "NEEDS_MANUAL_REVIEW"

    return LibraryRunResult(
        benchmark_id=benchmark_id,
        company_id=entry.company_id,
        company_name=entry.company_name,
        library_name="intern_tracker_baseline",
        library_version="0.2.0",
        execution_status=exec_status,
        official_careers_url=entry.official_careers_url,
        target_url_used=entry.benchmark_target_url,
        detected_provider=provider,
        detected_board_identifier=entry.current_proposed_ats_identifier,
        provider_detection_method=(
            "official_careers_page_link" if provider != "Unknown" else "unknown"
        ),
        board_identifier_source_url=entry.official_careers_url,
        duration_ms=0,
        number_of_pages=0,
        number_of_jobs=0,
        pagination_complete=False,
        llm_used=False,
        browser_used=False,
        notes=[
            f"Baseline dry-run status={dry_status}; persisted status={entry.persisted_enrichment_status}; "
            f"existing job connectors support only Greenhouse & Lever (jobs table unchanged: 0 rows)."
        ],
    )


async def execute_benchmark(
    manifest: BenchmarkManifest,
    *,
    db_path: Path = DEFAULT_DB_PATH,
    openroles_runner: Callable[..., Awaitable[LibraryRunResult]] = run_openroles_benchmark,
    strata_runner: Callable[..., Awaitable[LibraryRunResult]] = run_strata_harvest_benchmark,
    timeout_seconds: float = MAX_COMPANY_TIMEOUT_SECONDS,
    check_db_integrity: bool = True,
) -> dict[str, Any]:
    """Execute read-only benchmark across all manifest companies with DB integrity verification."""
    db_before = capture_db_integrity_snapshot(db_path) if check_db_integrity else None

    benchmark_id = str(uuid.uuid4())
    started_at = datetime.now(timezone.utc).isoformat()
    manifest_by_id = {c.company_id: c for c in manifest.companies}

    openroles_info = inspect_openroles_library()
    strata_info = inspect_strata_harvest_library()

    baseline_results: list[LibraryRunResult] = []
    openroles_results: list[LibraryRunResult] = []
    strata_results: list[LibraryRunResult] = []

    # Run per-company sequentially with conservative pacing so shared ATS hosts
    # (boards-api.greenhouse.io, api.lever.co, api.ashbyhq.com) are never hammered concurrently.
    for entry in manifest.companies:
        baseline_results.append(build_baseline_result(entry, benchmark_id=benchmark_id))

        or_res = await openroles_runner(
            entry,
            benchmark_id=benchmark_id,
            timeout_seconds=timeout_seconds,
        )
        openroles_results.append(or_res)

        sh_res = await strata_runner(
            entry,
            benchmark_id=benchmark_id,
            timeout_seconds=timeout_seconds,
        )
        strata_results.append(sh_res)

    db_verification: dict[str, Any]
    if check_db_integrity and db_before is not None:
        db_after = capture_db_integrity_snapshot(db_path)
        db_verification = verify_db_integrity(db_before, db_after)
    else:
        db_verification = {"unchanged": True, "skipped": True}

    baseline_metrics = compute_library_metrics(
        baseline_results,
        manifest_by_id,
        dependency_summary={"packages": ["SQLAlchemy", "httpx", "beautifulsoup4", "pydantic"]},
    )
    openroles_metrics = compute_library_metrics(
        openroles_results,
        manifest_by_id,
        dependency_summary={
            "version": openroles_info["version"],
            "runtime_dependencies": openroles_info["runtime_dependencies"],
        },
    )
    strata_metrics = compute_library_metrics(
        strata_results,
        manifest_by_id,
        dependency_summary={
            "version": strata_info["version"],
            "core_dependencies": strata_info["core_dependencies"],
            "llm_extra_installed": strata_info["llm_extra_installed"],
            "stealth_extra_installed": strata_info["stealth_extra_installed"],
        },
    )

    finished_at = datetime.now(timezone.utc).isoformat()
    return {
        "benchmark_id": benchmark_id,
        "started_at": started_at,
        "finished_at": finished_at,
        "manifest_summary": {
            "total_companies": manifest.total_companies,
            "status_quotas": manifest.status_quotas,
            "source_dry_run_report": manifest.source_dry_run_report,
        },
        "library_inspection": {
            "openroles": openroles_info,
            "strata_harvest": strata_info,
        },
        "database_integrity_verification": db_verification,
        "metrics": {
            "baseline": baseline_metrics,
            "openroles": openroles_metrics,
            "strata_harvest": strata_metrics,
        },
        "results": {
            "baseline": [r.model_dump() for r in baseline_results],
            "openroles": [r.model_dump() for r in openroles_results],
            "strata_harvest": [r.model_dump() for r in strata_results],
        },
    }
