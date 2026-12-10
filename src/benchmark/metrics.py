"""Benchmark metrics computation (ATS detection, extraction, relevance, efficiency, quality)."""

from __future__ import annotations

import statistics
from typing import Any

from benchmark.schemas import LibraryRunResult, ManifestCompanyEntry


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return float(sorted_vals[0])
    idx = (len(sorted_vals) - 1) * pct
    lo = int(idx)
    hi = min(lo + 1, len(sorted_vals) - 1)
    frac = idx - lo
    return float(sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac)


def _normalize_provider_name(name: str | None) -> str:
    low = (name or "").strip().lower()
    aliases = {
        "oracle recruiting": "oracle",
        "sap successfactors": "successfactors",
        "custom/json-ld": "other",
        "custom": "other",
    }
    return aliases.get(low, low or "unknown")


def compute_library_metrics(
    results: list[LibraryRunResult],
    manifest_by_id: dict[str, ManifestCompanyEntry],
    *,
    dependency_summary: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute all Section 9 metrics for one library without conflating outcome categories."""
    total_companies = len(results)

    # 1. ATS Detection
    correct_provider = 0
    incorrect_provider = 0
    unknown_provider = 0
    correct_board_id = 0
    guessed_board_id = 0
    redirect_detected = 0

    for r in results:
        m = manifest_by_id.get(r.company_id)
        det_prov = r.detected_provider or "Unknown"
        if det_prov == "Unknown":
            unknown_provider += 1
        elif m and m.expected_provider:
            if _normalize_provider_name(det_prov) == _normalize_provider_name(m.expected_provider):
                correct_provider += 1
            else:
                incorrect_provider += 1

        if r.provider_detection_method == "guess_or_heuristic":
            guessed_board_id += 1
        elif (
            r.detected_board_identifier
            and m
            and m.current_proposed_ats_identifier
            and r.detected_board_identifier.lower() == m.current_proposed_ats_identifier.lower()
        ):
            correct_board_id += 1

        if (
            r.final_url_after_redirects
            and r.target_url_used
            and r.final_url_after_redirects.rstrip("/") != r.target_url_used.rstrip("/")
        ):
            redirect_detected += 1

    # 2. Job Extraction
    all_jobs = [j for r in results for j in r.jobs]
    valid_jobs = [j for j in all_jobs if j.validation_status in {"VALID", "VALID_PARTIAL"}]
    invalid_jobs = [j for j in all_jobs if j.validation_status == "INVALID"]
    duplicate_jobs = [j for j in all_jobs if j.validation_status == "DUPLICATE"]

    companies_with_valid_job = sum(
        1
        for r in results
        if any(j.validation_status in {"VALID", "VALID_PARTIAL"} for j in r.jobs)
    )
    complete_pagination = sum(1 for r in results if r.pagination_complete)
    incomplete_pagination = sum(
        1 for r in results if r.number_of_jobs > 0 and not r.pagination_complete
    )

    missing_title = sum(1 for j in all_jobs if "title" in j.missing_fields)
    missing_location = sum(1 for j in all_jobs if "location" in j.missing_fields)
    missing_description = sum(1 for j in all_jobs if "description" in j.missing_fields)
    valid_application_urls = sum(
        1
        for j in all_jobs
        if "missing_or_invalid_application_url" not in j.validation_flags
        and "aggregator_application_url" not in j.validation_flags
        and "generic_application_url" not in j.validation_flags
    )

    # 3. Relevance (computed on valid/partial-valid jobs only to avoid counting invalid pages)
    internship_count = sum(1 for j in valid_jobs if j.relevance.internship_explicitly_mentioned)
    graduate_count = sum(
        1 for j in valid_jobs if j.relevance.graduate_early_career_explicitly_mentioned
    )
    fresher_count = sum(
        1 for j in valid_jobs if j.relevance.fresher_entry_level_explicitly_mentioned
    )
    grad_2027_count = sum(1 for j in valid_jobs if j.relevance.grad_2027_explicitly_stated)
    india_relevant_jobs = sum(
        1 for j in valid_jobs if j.relevance.india_location_explicitly_supported
    )
    remote_india_jobs = sum(
        1 for j in valid_jobs if j.relevance.remote_india_explicitly_supported
    )
    sde_roles = sum(1 for j in valid_jobs if j.relevance.sde_software_relevant)
    ai_ml_roles = sum(1 for j in valid_jobs if j.relevance.ai_ml_relevant)
    data_roles = sum(1 for j in valid_jobs if j.relevance.data_relevant)
    cloud_roles = sum(1 for j in valid_jobs if j.relevance.cloud_platform_devops_relevant)
    overall_relevant_jobs = sum(1 for j in valid_jobs if j.relevance.candidate_relevant_overall)

    # 4. Efficiency
    durations = sorted(float(r.duration_ms) for r in results)
    avg_ms = round(statistics.mean(durations), 2) if durations else 0.0
    median_ms = round(statistics.median(durations), 2) if durations else 0.0
    p95_ms = round(_percentile(durations, 0.95), 2) if durations else 0.0
    http_requests = sum(r.http_request_count for r in results)
    error_count = sum(
        1 for r in results if r.execution_status in {"FAILED", "TIMEOUT"}
    )
    blocked_count = sum(1 for r in results if r.execution_status == "BLOCKED")
    unsupported_count = sum(1 for r in results if r.execution_status == "UNSUPPORTED")
    rate_limit_events = sum(r.rate_limit_events for r in results)
    browser_usage_count = sum(1 for r in results if r.browser_used)
    llm_usage_count = sum(1 for r in results if r.llm_used)
    total_llm_cost = round(sum(r.llm_cost_usd for r in results), 6)

    # 5. Quality (precision only from manually validated sample; recall UNKNOWN when full board count unknown)
    sampled_jobs = [j for j in all_jobs if j.in_manual_sample]
    sample_valid = sum(1 for j in sampled_jobs if j.validation_status in {"VALID", "VALID_PARTIAL"})
    sample_precision: float | None = (
        round(sample_valid / len(sampled_jobs), 4) if sampled_jobs else None
    )
    sample_fp_rate: float | None = (
        round((len(sampled_jobs) - sample_valid) / len(sampled_jobs), 4)
        if sampled_jobs
        else None
    )

    status_breakdown: dict[str, int] = {}
    for r in results:
        status_breakdown[r.execution_status] = status_breakdown.get(r.execution_status, 0) + 1

    return {
        "companies_evaluated": total_companies,
        "execution_status_breakdown": status_breakdown,
        "ats_detection": {
            "correct_provider_count_on_evidenced": correct_provider,
            "incorrect_provider_count_on_evidenced": incorrect_provider,
            "unknown_provider_count": unknown_provider,
            "non_unknown_provider_count": total_companies - unknown_provider,
            "correct_board_identifier_count": correct_board_id,
            "guessed_identifier_count": guessed_board_id,
            "redirects_observed_count": redirect_detected,
        },
        "job_extraction": {
            "companies_with_at_least_one_valid_job": companies_with_valid_job,
            "total_extracted_jobs": len(all_jobs),
            "valid_job_count": len(valid_jobs),
            "invalid_listing_count": len(invalid_jobs),
            "duplicate_count": len(duplicate_jobs),
            "companies_with_complete_pagination": complete_pagination,
            "companies_with_incomplete_pagination": incomplete_pagination,
            "jobs_with_missing_title": missing_title,
            "jobs_with_missing_location": missing_location,
            "jobs_with_missing_description": missing_description,
            "jobs_with_valid_application_urls": valid_application_urls,
        },
        "relevance": {
            "internship_count": internship_count,
            "graduate_early_career_count": graduate_count,
            "fresher_entry_level_count": fresher_count,
            "explicit_2027_eligibility_count": grad_2027_count,
            "india_relevant_jobs": india_relevant_jobs,
            "remote_india_jobs": remote_india_jobs,
            "sde_software_roles": sde_roles,
            "ai_ml_roles": ai_ml_roles,
            "data_roles": data_roles,
            "cloud_platform_roles": cloud_roles,
            "candidate_relevant_overall_jobs": overall_relevant_jobs,
        },
        "efficiency": {
            "avg_runtime_ms_per_company": avg_ms,
            "median_runtime_ms": median_ms,
            "p95_runtime_ms": p95_ms,
            "http_request_count": http_requests,
            "error_count": error_count,
            "error_rate": round(error_count / total_companies, 4) if total_companies else 0.0,
            "blocked_count": blocked_count,
            "unsupported_count": unsupported_count,
            "rate_limit_events": rate_limit_events,
            "browser_usage_count": browser_usage_count,
            "llm_usage_count": llm_usage_count,
            "estimated_llm_cost_usd": total_llm_cost,
            "dependency_summary": dependency_summary or {},
        },
        "quality": {
            "manually_validated_sample_size": len(sampled_jobs),
            "sample_valid_count": sample_valid,
            "sample_precision": sample_precision,
            "sample_false_positive_rate": sample_fp_rate,
            "recall": "UNKNOWN",
            "recall_note": (
                "Complete ground-truth open requisition count across all 50 external boards "
                "cannot be established from a bounded 3-page read-only sample."
            ),
        },
    }
