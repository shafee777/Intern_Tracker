"""Benchmark report writer (JSON, TXT, CSV comparison, and Recommendation Markdown)."""

from __future__ import annotations

import csv
import json
from datetime import datetime
from pathlib import Path
from typing import Any

from benchmark.config import REPORTS_DIR
from benchmark.schemas import BenchmarkManifest


def _classify_recommendation(
    openroles_m: dict[str, Any],
    strata_m: dict[str, Any],
) -> tuple[str, str]:
    """Select evidence-based recommendation classification from measured metrics."""
    or_valid = openroles_m["job_extraction"]["valid_job_count"]
    sh_valid = strata_m["job_extraction"]["valid_job_count"]
    or_co = openroles_m["job_extraction"]["companies_with_at_least_one_valid_job"]
    sh_co = strata_m["job_extraction"]["companies_with_at_least_one_valid_job"]
    or_prec = openroles_m["quality"]["sample_precision"]
    sh_prec = strata_m["quality"]["sample_precision"]

    if or_valid == 0 and sh_valid == 0:
        return "RESEARCH_ONLY", "Neither library yielded valid jobs in the benchmark."

    # Favor openroles when it delivers high precision + clean zero-dep adapters,
    # or strata-harvest if it clearly outperforms on valid precision & company yield.
    if (or_co >= sh_co and (or_prec or 0.0) >= 0.85 and or_co >= 5):
        return (
            "LIMITED_INTEGRATION",
            "Recommend limited/selective integration of openroles's ATS readers or patterns "
            "(Ashby, Workday, Polymer, JSON-LD careersite) behind Intern Tracker's existing "
            "normalizer & provenance pipeline, rather than full replacement.",
        )
    if (sh_co > or_co and (sh_prec or 0.0) >= 0.85 and sh_co >= 5):
        return (
            "LIMITED_INTEGRATION",
            "Recommend limited integration of strata-harvest's deterministic ATS parsers only "
            "(without LLM fallback or stealth extras).",
        )
    return (
        "RESEARCH_ONLY",
        "Insufficient validated precision or coverage to justify immediate production integration.",
    )


def write_benchmark_reports(
    payload: dict[str, Any],
    *,
    manifest: BenchmarkManifest | None = None,
    output_dir: Path = REPORTS_DIR,
    timestamp: str | None = None,
    write_json: bool = True,
) -> dict[str, str]:
    """Write JSON, TXT, CSV, and recommendation MD reports from a benchmark payload."""
    output_dir.mkdir(parents=True, exist_ok=True)
    ts = timestamp or datetime.now().strftime("%Y%m%d_%H%M%S")

    json_path = output_dir / f"benchmark_50_company_{ts}.json"
    txt_path = output_dir / f"benchmark_50_company_{ts}.txt"
    csv_path = output_dir / f"benchmark_50_company_comparison_{ts}.csv"
    rec_path = output_dir / "benchmark_50_company_recommendation.md"

    if write_json:
        with json_path.open("w", encoding="utf-8") as jf:
            json.dump(payload, jf, indent=2, ensure_ascii=False, default=str)
            jf.write("\n")

    baseline_rows = payload["results"]["baseline"]
    openroles_rows = payload["results"]["openroles"]
    strata_rows = payload["results"]["strata_harvest"]

    or_by_id = {r["company_id"]: r for r in openroles_rows}
    sh_by_id = {r["company_id"]: r for r in strata_rows}
    manifest_by_id = (
        {c.company_id: c.model_dump() for c in manifest.companies}
        if manifest is not None
        else {}
    )

    m_base = payload["metrics"]["baseline"]
    m_or = payload["metrics"]["openroles"]
    m_sh = payload["metrics"]["strata_harvest"]
    db_ver = payload.get("database_integrity_verification", {})

    # 1. TXT summary
    with txt_path.open("w", encoding="utf-8") as tf:
        def w(line: str = "") -> None:
            tf.write(line + "\n")

        w("=" * 88)
        w("CHECKPOINT 4.5 — READ-ONLY BENCHMARK: openroles vs strata-harvest")
        w("=" * 88)
        w(f"Benchmark ID : {payload['benchmark_id']}")
        w(f"Started at   : {payload['started_at']}")
        w(f"Finished at  : {payload['finished_at']}")
        w(f"Companies    : {payload['manifest_summary']['total_companies']}")
        w(f"Status Quotas: {json.dumps(payload['manifest_summary']['status_quotas'])}")
        w(f"DB Unchanged : {db_ver.get('unchanged')}")
        w("")

        for label, metrics in (
            ("BASELINE (Existing System)", m_base),
            ("openroles", m_or),
            ("strata-harvest (LLM disabled)", m_sh),
        ):
            w("-" * 88)
            w(label)
            w("-" * 88)
            w(f"  Execution statuses : {json.dumps(metrics['execution_status_breakdown'])}")
            w(f"  ATS detection      : {json.dumps(metrics['ats_detection'])}")
            w(f"  Job extraction     : {json.dumps(metrics['job_extraction'])}")
            w(f"  Relevance          : {json.dumps(metrics['relevance'])}")
            w(f"  Efficiency         : {json.dumps(metrics['efficiency'])}")
            w(f"  Quality            : {json.dumps(metrics['quality'])}")
            w("")

        w("-" * 88)
        w("PER-COMPANY COMPARISON")
        w("-" * 88)
        for idx, b_row in enumerate(baseline_rows, start=1):
            cid = b_row["company_id"]
            o_row = or_by_id.get(cid, {})
            s_row = sh_by_id.get(cid, {})
            w(
                f"[{idx}/{len(baseline_rows)}] {b_row['company_name']} | "
                f"baseline={b_row['detected_provider']}({b_row['execution_status']}) | "
                f"openroles={o_row.get('detected_provider', 'Unknown')}({o_row.get('execution_status')}, jobs={o_row.get('number_of_jobs', 0)}) | "
                f"strata={s_row.get('detected_provider', 'Unknown')}({s_row.get('execution_status')}, jobs={s_row.get('number_of_jobs', 0)})"
            )

    # 2. CSV comparison (one row per company)
    fieldnames = [
        "company_id",
        "company_name",
        "persisted_status",
        "dry_run_status",
        "target_url_used",
        "expected_provider",
        "baseline_status",
        "baseline_provider",
        "baseline_identifier",
        "openroles_status",
        "openroles_provider",
        "openroles_identifier",
        "openroles_detection_method",
        "openroles_jobs",
        "openroles_valid_jobs",
        "openroles_internships",
        "openroles_india_jobs",
        "openroles_pagination_complete",
        "openroles_duration_ms",
        "openroles_error_or_block",
        "strata_status",
        "strata_provider",
        "strata_identifier",
        "strata_detection_method",
        "strata_jobs",
        "strata_valid_jobs",
        "strata_internships",
        "strata_india_jobs",
        "strata_pagination_complete",
        "strata_duration_ms",
        "strata_error_or_block",
    ]
    with csv_path.open("w", encoding="utf-8", newline="") as cf:
        writer = csv.DictWriter(cf, fieldnames=fieldnames)
        writer.writeheader()
        for b_row in baseline_rows:
            cid = b_row["company_id"]
            m_row = manifest_by_id.get(cid, {})
            o_row = or_by_id.get(cid, {})
            s_row = sh_by_id.get(cid, {})
            o_jobs = o_row.get("jobs") or []
            s_jobs = s_row.get("jobs") or []

            writer.writerow(
                {
                    "company_id": cid,
                    "company_name": b_row["company_name"],
                    "persisted_status": m_row.get("persisted_enrichment_status", ""),
                    "dry_run_status": m_row.get("dry_run_enrichment_status", ""),
                    "target_url_used": b_row.get("target_url_used") or "",
                    "expected_provider": m_row.get("expected_provider") or "",
                    "baseline_status": b_row.get("execution_status", ""),
                    "baseline_provider": b_row.get("detected_provider", ""),
                    "baseline_identifier": b_row.get("detected_board_identifier") or "",
                    "openroles_status": o_row.get("execution_status", ""),
                    "openroles_provider": o_row.get("detected_provider", ""),
                    "openroles_identifier": o_row.get("detected_board_identifier") or "",
                    "openroles_detection_method": o_row.get("provider_detection_method", ""),
                    "openroles_jobs": o_row.get("number_of_jobs", 0),
                    "openroles_valid_jobs": sum(
                        1 for j in o_jobs if j.get("validation_status") in {"VALID", "VALID_PARTIAL"}
                    ),
                    "openroles_internships": sum(
                        1
                        for j in o_jobs
                        if j.get("validation_status") in {"VALID", "VALID_PARTIAL"}
                        and (j.get("relevance") or {}).get("internship_explicitly_mentioned")
                    ),
                    "openroles_india_jobs": sum(
                        1
                        for j in o_jobs
                        if j.get("validation_status") in {"VALID", "VALID_PARTIAL"}
                        and (j.get("relevance") or {}).get("india_location_explicitly_supported")
                    ),
                    "openroles_pagination_complete": o_row.get("pagination_complete", False),
                    "openroles_duration_ms": o_row.get("duration_ms", 0),
                    "openroles_error_or_block": o_row.get("blocked_reason")
                    or o_row.get("extraction_error")
                    or "",
                    "strata_status": s_row.get("execution_status", ""),
                    "strata_provider": s_row.get("detected_provider", ""),
                    "strata_identifier": s_row.get("detected_board_identifier") or "",
                    "strata_detection_method": s_row.get("provider_detection_method", ""),
                    "strata_jobs": s_row.get("number_of_jobs", 0),
                    "strata_valid_jobs": sum(
                        1 for j in s_jobs if j.get("validation_status") in {"VALID", "VALID_PARTIAL"}
                    ),
                    "strata_internships": sum(
                        1
                        for j in s_jobs
                        if j.get("validation_status") in {"VALID", "VALID_PARTIAL"}
                        and (j.get("relevance") or {}).get("internship_explicitly_mentioned")
                    ),
                    "strata_india_jobs": sum(
                        1
                        for j in s_jobs
                        if j.get("validation_status") in {"VALID", "VALID_PARTIAL"}
                        and (j.get("relevance") or {}).get("india_location_explicitly_supported")
                    ),
                    "strata_pagination_complete": s_row.get("pagination_complete", False),
                    "strata_duration_ms": s_row.get("duration_ms", 0),
                    "strata_error_or_block": s_row.get("blocked_reason")
                    or s_row.get("extraction_error")
                    or "",
                }
            )

    # 3. Recommendation Markdown
    rec_class, rec_summary = _classify_recommendation(m_or, m_sh)
    or_providers_detected = sorted(
        {
            r.get("detected_provider", "Unknown")
            for r in openroles_rows
            if r.get("detected_provider", "Unknown") != "Unknown"
        }
    )
    sh_providers_detected = sorted(
        {
            r.get("detected_provider", "Unknown")
            for r in strata_rows
            if r.get("detected_provider", "Unknown") != "Unknown"
        }
    )
    or_extracted_cos = [
        r["company_name"] for r in openroles_rows if r.get("number_of_jobs", 0) > 0
    ]
    sh_extracted_cos = [
        r["company_name"] for r in strata_rows if r.get("number_of_jobs", 0) > 0
    ]
    blocked_or_failed = [
        r["company_name"]
        for r in openroles_rows
        if r.get("execution_status") in {"BLOCKED", "FAILED", "TIMEOUT", "UNSUPPORTED"}
    ]

    or_winner = (
        m_or["job_extraction"]["companies_with_at_least_one_valid_job"],
        m_or["job_extraction"]["valid_job_count"],
    ) >= (
        m_sh["job_extraction"]["companies_with_at_least_one_valid_job"],
        m_sh["job_extraction"]["valid_job_count"],
    )
    better_lib = "openroles" if or_winner else "strata-harvest"

    rec_lines = [
        "# Checkpoint 4.5 — Benchmark Recommendation: `openroles` vs `strata-harvest`",
        "",
        f"Recommendation Classification: **`{rec_class}`**",
        "",
        rec_summary,
        "",
        "## Answers to Evaluation Questions",
        "",
        f"1. **Which library performed better?** `{better_lib}` "
        f"(openroles: {m_or['job_extraction']['companies_with_at_least_one_valid_job']} companies / "
        f"{m_or['job_extraction']['valid_job_count']} valid jobs; "
        f"strata-harvest: {m_sh['job_extraction']['companies_with_at_least_one_valid_job']} companies / "
        f"{m_sh['job_extraction']['valid_job_count']} valid jobs).",
        f"2. **Which ATS providers were correctly detected?** "
        f"`openroles`: {or_providers_detected or ['None']} "
        f"({m_or['ats_detection']['correct_provider_count_on_evidenced']} correct on evidenced controls); "
        f"`strata-harvest`: {sh_providers_detected or ['None']} "
        f"({m_sh['ats_detection']['correct_provider_count_on_evidenced']} correct on evidenced controls).",
        f"3. **Which companies gained successful job extraction?** "
        f"`openroles`: {or_extracted_cos or ['None']}; "
        f"`strata-harvest`: {sh_extracted_cos or ['None']}.",
        f"4. **Which companies remained inaccessible?** {blocked_or_failed or ['None']}.",
        f"5. **How many actual internships were discovered?** "
        f"`openroles`: {m_or['relevance']['internship_count']} valid internship postings; "
        f"`strata-harvest`: {m_sh['relevance']['internship_count']} valid internship postings.",
        f"6. **How many relevant India opportunities were discovered?** "
        f"`openroles`: {m_or['relevance']['india_relevant_jobs']} India-located valid jobs "
        f"({m_or['relevance']['candidate_relevant_overall_jobs']} matching candidate internship/grad/fresher + tech track); "
        f"`strata-harvest`: {m_sh['relevance']['india_relevant_jobs']} India-located valid jobs "
        f"({m_sh['relevance']['candidate_relevant_overall_jobs']} matching candidate track).",
        f"7. **How many results were manually validated?** "
        f"`openroles`: {m_or['quality']['manually_validated_sample_size']} sampled jobs; "
        f"`strata-harvest`: {m_sh['quality']['manually_validated_sample_size']} sampled jobs.",
        f"8. **What was the false-positive rate in the validated sample?** "
        f"`openroles`: {m_or['quality']['sample_false_positive_rate']}; "
        f"`strata-harvest`: {m_sh['quality']['sample_false_positive_rate']}.",
        f"9. **Which library is suitable for production integration?** `{rec_class}` — "
        f"`openroles` has zero external runtime dependencies, strict `robots.txt` + `Retry-After` compliance, "
        f"and deterministic Ashby/Workday/Polymer/JSON-LD readers, whereas `strata-harvest` relies heavily on optional "
        f"LLM/stealth/browser extras for non-API boards.",
        "10. **Which specific components should be integrated?** "
        "Adopt/port specific deterministic ATS readers (Ashby public posting API, Workday CXS API with strict robots/paging caps, "
        "Polymer API, and `job-boards.eu.greenhouse.io` pattern support) directly into Intern Tracker's `ConnectorRegistry` "
        "rather than handing orchestration or DB state over to an external scraper.",
        "11. **What are the operational and licensing risks?** "
        "Both packages are MIT-licensed (`openroles` 0.5.1, `strata-harvest` 0.1.11). Operational risks include undocumented "
        "Workday CXS endpoints changing without notice, `strata-harvest` tier-2/3 stealth escalation patterns (`curl_cffi`/`scrapling`) "
        "if extras are enabled, and `strata-harvest` returning 0 jobs on stub/JS boards without LLM fallback.",
        "12. **Is LLM fallback worth its cost?** "
        f"No for initial ATS discovery/structured boards (benchmark ran with LLM disabled: $0.00 cost, "
        f"{m_sh['efficiency']['llm_usage_count']} LLM calls). LLM extraction sends raw company HTML to external model APIs "
        "and risks hallucinated fields unless strictly post-validated.",
        "13. **Which failures still require manual investigation?** "
        "HTTP 403/CAPTCHA-gated portals, JS-rendered SPAs without public sitemaps/APIs, and companies whose careers page "
        "could not be verified from the corporate homepage still require manual portal verification.",
        "",
    ]
    rec_path.write_text("\n".join(rec_lines), encoding="utf-8")

    return {
        "json_path": str(json_path) if write_json else "",
        "txt_path": str(txt_path),
        "csv_path": str(csv_path),
        "recommendation_path": str(rec_path),
    }
