"""Full registry validation audit report service (JSON + non-truncated TXT)."""

from __future__ import annotations

import json
import uuid
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from intern_tracker.config import PROJECT_ROOT, Settings, get_settings
from intern_tracker.db.models import (
    Company,
    CompanyEnrichment,
    EnrichmentAuditLog,
    EnrichmentFieldEvidence,
)
from intern_tracker.http import OptionalPlaywrightAdapter
from intern_tracker.schemas.enrichment import EnrichmentStatus
from intern_tracker.services.audit_diagnostics import redact_sensitive_url
from intern_tracker.services.db_updater import EnrichmentRepository
from intern_tracker.services.enrichment_service import CompanyEnrichmentService

TRACKED_FIELDS = (
    "careers_url",
    "ats_provider",
    "ats_identifier",
    "job_source_type",
    "funding_stage",
    "employee_range",
    "internship_eligible",
    "india_locations",
    "contact_source",
)

COVERAGE_CATEGORIES = (
    "Enrichment completed",
    "Enrichment failed",
    "Blocked/inaccessible",
    "Manual review required",
    "Not attempted",
    "Unsupported",
)

RUN_STATUSES = (
    EnrichmentStatus.VERIFIED.value,
    EnrichmentStatus.PARTIALLY_VERIFIED.value,
    EnrichmentStatus.FAILED.value,
    EnrichmentStatus.NEEDS_MANUAL_REVIEW.value,
    "NOT_ATTEMPTED",
)

DRY_RUN_NOTICE = (
    "DRY-RUN NOTICE: Dry-run enrichment proposals were NOT persisted to the database. "
    "Persisted database snapshots (Sections A and C) and current-run dry-run results "
    "(Sections B, D, E, ATS distribution, and connector candidates) describe separate datasets "
    "and must not be compared as if they represent the same dataset."
)

NON_PROOF_DISCLAIMER = (
    "NOTE: HTTP 403/401, anti-bot/CAPTCHA gates, SSL/TLS failures, timeouts, and missing "
    "Playwright browser support are recorded as access or tooling limitations and are NEVER "
    "treated as proof that a company has no careers page."
)

CONNECTOR_READINESS_DISCLAIMER = (
    "CONNECTOR READINESS NOTICE: ATS provider detection alone does not confirm connector "
    "readiness or end-to-end job ingestion support. Each candidate requires verified board "
    "identifier validation, endpoint/pagination verification, and an implemented connector."
)


def capture_persisted_snapshot(session: Session) -> dict[str, Any]:
    """Capture a complete snapshot of persisted database state."""
    repo = EnrichmentRepository()
    stats = repo.get_stats(session)

    ats_rows = session.execute(
        select(Company.ats_provider, func.count()).group_by(Company.ats_provider)
    ).all()
    persisted_ats = {
        str(provider): int(count)
        for provider, count in sorted(ats_rows, key=lambda kv: (-kv[1], str(kv[0])))
    }

    evidence_total = session.scalar(select(func.count()).select_from(EnrichmentFieldEvidence)) or 0
    evidence_applied = (
        session.scalar(
            select(func.count())
            .select_from(EnrichmentFieldEvidence)
            .where(EnrichmentFieldEvidence.was_applied.is_(True))
        )
        or 0
    )
    evidence_rejected = (
        session.scalar(
            select(func.count())
            .select_from(EnrichmentFieldEvidence)
            .where(EnrichmentFieldEvidence.verification_status == "REJECTED")
        )
        or 0
    )
    audit_log_count = session.scalar(select(func.count()).select_from(EnrichmentAuditLog)) or 0

    return {
        "stats": stats.model_dump(),
        "persisted_ats_distribution": persisted_ats,
        "evidence_records_total": int(evidence_total),
        "evidence_records_applied": int(evidence_applied),
        "evidence_records_rejected": int(evidence_rejected),
        "audit_log_count": int(audit_log_count),
    }


def _classify_coverage_status(outcome: dict[str, Any]) -> str:
    """Classify an attempted company outcome into the required audit coverage categories."""
    status = outcome.get("status")
    if status in {EnrichmentStatus.VERIFIED.value, EnrichmentStatus.PARTIALLY_VERIFIED.value}:
        return "Enrichment completed"

    diag = outcome.get("diagnostics") or {}
    manual_reason = str(outcome.get("needs_manual_review_reason") or "").lower()
    err_msg = str(outcome.get("error_message") or "").lower()
    website = str(outcome.get("website") or "").strip().lower()

    if (
        diag.get("captcha_detections")
        or diag.get("blocked_reasons")
        or "access restricted" in manual_reason
        or "anti-bot" in manual_reason
        or "captcha" in manual_reason
        or "access restricted" in err_msg
    ):
        return "Blocked/inaccessible"

    if (
        diag.get("browser_limitations")
        or "playwright" in manual_reason
        or (website and not website.startswith(("http://", "https://")))
        or status == "UNSUPPORTED"
    ):
        return "Unsupported"

    if status == EnrichmentStatus.FAILED.value:
        return "Enrichment failed"

    return "Manual review required"


def _persisted_company_values(company: Company) -> dict[str, Any]:
    return {
        "careers_url": company.careers_url,
        "ats_provider": company.ats_provider or "Unknown",
        "ats_identifier": company.ats_identifier,
        "job_source_type": company.job_source_type or "Unknown",
        "funding_stage": company.funding_stage or "Unknown",
        "employee_range": company.employee_range or "Unknown",
        "internship_eligible": company.internship_eligible or "Unknown",
        "india_locations": list(company.india_locations or []),
        "contact_source": list(company.contact_source or []),
    }


def _empty_proposed_values() -> dict[str, Any]:
    return {
        "careers_url": None,
        "ats_provider": "Unknown",
        "ats_label": "Unknown",
        "ats_identifier": None,
        "job_source_type": "Unknown",
        "job_source_label": "Unknown",
        "funding_stage": "Unknown",
        "employee_range": "Unknown",
        "internship_eligible": "Unknown",
        "india_locations": [],
        "contact_source": [],
        "endpoint_url": None,
        "endpoint_verified": False,
    }


def _empty_diagnostics() -> dict[str, Any]:
    return {
        "http_errors": [],
        "redirects": [],
        "captcha_detections": [],
        "ssl_failures": [],
        "browser_limitations": [],
        "blocked_reasons": [],
        "browser_fallback_used": False,
        "candidate_careers_url": None,
    }


def _extract_ats_evidence_meta(entry: dict[str, Any]) -> tuple[str | None, str, str]:
    for ev in entry.get("evidence_snippets") or []:
        if ev.get("field_name") == "ats_provider":
            return (
                ev.get("source_url"),
                str(ev.get("confidence_level") or "Low"),
                str(ev.get("verification_status") or "UNVERIFIED"),
            )
    proposed = entry.get("proposed_values") or {}
    fallback_url = proposed.get("endpoint_url") or proposed.get("careers_url")
    return fallback_url, "Unknown", "UNVERIFIED"


def build_full_validation_report(
    session: Session,
    *,
    outcomes: list[dict[str, Any]],
    snapshot_before: dict[str, Any],
    snapshot_after: dict[str, Any],
    dry_run: bool = True,
    generated_at: str | None = None,
) -> dict[str, Any]:
    """Assemble the complete registry audit report from DB snapshots and run outcomes."""
    outcomes_by_id: dict[str, dict[str, Any]] = {
        str(item["company_id"]): item for item in outcomes
    }

    rows = session.execute(
        select(Company, CompanyEnrichment)
        .outerjoin(CompanyEnrichment, Company.company_id == CompanyEnrichment.company_id)
        .order_by(Company.priority.asc(), Company.company_name.asc())
    ).all()

    company_entries: list[dict[str, Any]] = []
    for company, enrichment in rows:
        cid_str = str(company.company_id)
        persisted_status_before = (
            enrichment.enrichment_status if enrichment is not None else "PENDING"
        )
        persisted_vals = _persisted_company_values(company)
        outcome = outcomes_by_id.get(cid_str)

        if outcome is None:
            company_entries.append(
                {
                    "company_id": cid_str,
                    "company_name": company.company_name,
                    "priority": company.priority,
                    "website": redact_sensitive_url(company.website),
                    "persisted_status_before": persisted_status_before,
                    "run_status": "NOT_ATTEMPTED",
                    "coverage_status": "Not attempted",
                    "attempted": False,
                    "dry_run": dry_run,
                    "proposed_values": _empty_proposed_values(),
                    "persisted_values_before": persisted_vals,
                    "evidence_count": 0,
                    "evidence_urls": [],
                    "evidence_snippets": [],
                    "fields_updated": [],
                    "fields_skipped": [],
                    "diagnostics": _empty_diagnostics(),
                    "error_message": None,
                    "needs_manual_review_reason": None,
                    "duration_ms": 0,
                }
            )
            continue

        company_entries.append(
            {
                "company_id": cid_str,
                "company_name": company.company_name,
                "priority": company.priority,
                "website": outcome.get("website") or redact_sensitive_url(company.website),
                "persisted_status_before": outcome.get("previous_status")
                or persisted_status_before,
                "run_status": outcome.get("status") or "FAILED",
                "coverage_status": _classify_coverage_status(outcome),
                "attempted": True,
                "dry_run": bool(outcome.get("dry_run", dry_run)),
                "proposed_values": outcome.get("proposed_values") or _empty_proposed_values(),
                "persisted_values_before": outcome.get("persisted_before") or persisted_vals,
                "evidence_count": int(outcome.get("evidence_count") or 0),
                "evidence_urls": list(outcome.get("evidence_urls") or []),
                "evidence_snippets": list(outcome.get("evidence_snippets") or []),
                "fields_updated": list(outcome.get("field_updates") or []),
                "fields_skipped": list(outcome.get("fields_skipped_details") or []),
                "diagnostics": outcome.get("diagnostics") or _empty_diagnostics(),
                "error_message": outcome.get("error_message"),
                "needs_manual_review_reason": outcome.get("needs_manual_review_reason"),
                "duration_ms": int(outcome.get("duration_ms") or 0),
            }
        )

    attempted_entries = [e for e in company_entries if e["attempted"]]
    not_attempted_entries = [e for e in company_entries if not e["attempted"]]

    # Section B: Current dry-run (or current-run) summary
    current_run_summary = {
        "dry_run": dry_run,
        "dry_run_persisted": not dry_run,
        "total_registry_companies": len(company_entries),
        "companies_attempted": len(attempted_entries),
        "companies_not_attempted": len(not_attempted_entries),
        "proposed_careers_verified": sum(
            1 for e in attempted_entries if e["proposed_values"].get("careers_url") is not None
        ),
        "proposed_ats_identified": sum(
            1
            for e in attempted_entries
            if (e["proposed_values"].get("ats_provider") or "Unknown") != "Unknown"
        ),
        "proposed_internship_yes": sum(
            1
            for e in attempted_entries
            if e["proposed_values"].get("internship_eligible") == "Yes"
        ),
        "proposed_internship_no": sum(
            1
            for e in attempted_entries
            if e["proposed_values"].get("internship_eligible") == "No"
        ),
        "proposed_india_locations_found": sum(
            1 for e in attempted_entries if bool(e["proposed_values"].get("india_locations"))
        ),
        "proposed_contacts_found": sum(
            1 for e in attempted_entries if bool(e["proposed_values"].get("contact_source"))
        ),
        "total_evidence_records_collected": sum(e["evidence_count"] for e in attempted_entries),
        "companies_with_http_errors": sum(
            1 for e in attempted_entries if bool(e["diagnostics"].get("http_errors"))
        ),
        "companies_with_redirects": sum(
            1 for e in attempted_entries if bool(e["diagnostics"].get("redirects"))
        ),
        "companies_with_captcha": sum(
            1 for e in attempted_entries if bool(e["diagnostics"].get("captcha_detections"))
        ),
        "companies_with_ssl_failures": sum(
            1 for e in attempted_entries if bool(e["diagnostics"].get("ssl_failures"))
        ),
        "companies_with_browser_limitations": sum(
            1 for e in attempted_entries if bool(e["diagnostics"].get("browser_limitations"))
        ),
    }

    # Section D: Current-run proposed field update counts
    proposed_field_update_counts: dict[str, dict[str, Any]] = {}
    for field in TRACKED_FIELDS:
        updated_cnt = sum(
            1
            for e in attempted_entries
            if any(upd.get("field") == field for upd in e["fields_updated"])
        )
        skipped_items = [
            sk
            for e in attempted_entries
            for sk in e["fields_skipped"]
            if sk.get("field") == field
        ]
        skip_reasons = Counter(str(sk.get("reason") or "Skipped") for sk in skipped_items)
        proposed_field_update_counts[field] = {
            "proposed_updates": updated_cnt,
            "skipped": len(skipped_items),
            "skip_reasons": dict(sorted(skip_reasons.items(), key=lambda kv: (-kv[1], kv[0]))),
        }

    # Section E: Current-run status counts
    run_status_counter = Counter(e["run_status"] for e in company_entries)
    coverage_counter = Counter(e["coverage_status"] for e in company_entries)
    current_run_status_counts = {
        "by_run_status": {st: int(run_status_counter.get(st, 0)) for st in RUN_STATUSES},
        "by_coverage_status": {
            cat: int(coverage_counter.get(cat, 0)) for cat in COVERAGE_CATEGORIES
        },
    }

    # Section 5: ATS Distribution (from actual proposed ats_provider values, Unknown kept separate)
    provider_buckets: dict[str, list[dict[str, Any]]] = {}
    unknown_companies: list[dict[str, Any]] = []
    for entry in attempted_entries:
        proposed = entry["proposed_values"]
        provider = proposed.get("ats_provider") or "Unknown"
        ev_url, conf, ver_status = _extract_ats_evidence_meta(entry)
        item = {
            "company_id": entry["company_id"],
            "company_name": entry["company_name"],
            "ats_provider": provider,
            "ats_label": proposed.get("ats_label") or "Unknown",
            "ats_identifier": proposed.get("ats_identifier"),
            "job_source_type": proposed.get("job_source_type") or "Unknown",
            "endpoint_verified": bool(proposed.get("endpoint_verified", False)),
            "evidence_url": ev_url,
            "confidence": conf,
            "verification_status": ver_status,
            "run_status": entry["run_status"],
            "coverage_status": entry["coverage_status"],
        }
        if provider == "Unknown":
            unknown_companies.append(item)
        else:
            provider_buckets.setdefault(provider, []).append(item)

    identified_providers: dict[str, dict[str, Any]] = {}
    for provider, items in sorted(
        provider_buckets.items(), key=lambda kv: (-len(kv[1]), kv[0])
    ):
        identified_providers[provider] = {
            "provider": provider,
            "count": len(items),
            "companies": items,
        }

    ats_distribution = {
        "basis": "actual_proposed_ats_provider",
        "identified_provider_total": sum(len(v) for v in provider_buckets.values()),
        "identified_providers": identified_providers,
        "unknown_provider": {
            "provider": "Unknown",
            "count": len(unknown_companies),
            "companies": unknown_companies,
        },
        "not_attempted": {
            "count": len(not_attempted_entries),
            "companies": [
                {
                    "company_id": e["company_id"],
                    "company_name": e["company_name"],
                    "persisted_ats_provider": e["persisted_values_before"]["ats_provider"],
                    "run_status": e["run_status"],
                }
                for e in not_attempted_entries
            ],
        },
    }

    # Section 6: Connector Candidate Report
    connector_candidates: dict[str, Any] = {
        "readiness_disclaimer": CONNECTOR_READINESS_DISCLAIMER,
        "greenhouse_candidates": [],
        "lever_candidates": [],
        "ashby_candidates": [],
        "workday_candidates": [],
        "oracle_recruiting_candidates": [],
        "icims_candidates": [],
        "other_custom_platforms": [],
        "unknown_providers": [],
        "not_attempted": [
            {
                "company_id": e["company_id"],
                "company_name": e["company_name"],
                "run_status": e["run_status"],
                "coverage_status": e["coverage_status"],
            }
            for e in not_attempted_entries
        ],
    }

    bucket_map = {
        "Greenhouse": "greenhouse_candidates",
        "Lever": "lever_candidates",
        "Ashby": "ashby_candidates",
        "Workday": "workday_candidates",
        "Oracle": "oracle_recruiting_candidates",
        "iCIMS": "icims_candidates",
        "Other": "other_custom_platforms",
        "SmartRecruiters": "other_custom_platforms",
        "Recruitee": "other_custom_platforms",
        "Taleo": "other_custom_platforms",
        "Unknown": "unknown_providers",
    }

    for entry in attempted_entries:
        proposed = entry["proposed_values"]
        provider = proposed.get("ats_provider") or "Unknown"
        ev_url, conf, ver_status = _extract_ats_evidence_meta(entry)
        candidate_item = {
            "company_id": entry["company_id"],
            "company_name": entry["company_name"],
            "ats_provider": provider,
            "ats_label": proposed.get("ats_label") or "Unknown",
            "ats_identifier": proposed.get("ats_identifier"),
            "job_source_type": proposed.get("job_source_type") or "Unknown",
            "endpoint_verified": bool(proposed.get("endpoint_verified", False)),
            "evidence_url": ev_url,
            "confidence": conf,
            "verification_status": ver_status,
            "run_status": entry["run_status"],
            "coverage_status": entry["coverage_status"],
        }
        target_key = bucket_map.get(provider, "other_custom_platforms")
        connector_candidates[target_key].append(candidate_item)

    persisted_unchanged = snapshot_before == snapshot_after
    now_iso = generated_at or datetime.now(timezone.utc).isoformat()

    return {
        "report_type": "company_registry_full_validation_audit",
        "generated_at": now_iso,
        "dry_run": dry_run,
        "dry_run_persisted": not dry_run,
        "notice": DRY_RUN_NOTICE if dry_run else "Changes from this run were persisted to the database.",
        "non_proof_disclaimer": NON_PROOF_DISCLAIMER,
        "persisted_db_unchanged": persisted_unchanged,
        "sections": {
            "A_persisted_database_snapshot_before": snapshot_before,
            "B_current_dry_run_results": current_run_summary,
            "C_persisted_database_snapshot_after": snapshot_after,
            "D_current_run_proposed_field_update_counts": proposed_field_update_counts,
            "E_current_run_status_counts": current_run_status_counts,
        },
        "ats_distribution": ats_distribution,
        "connector_candidates": connector_candidates,
        "companies": company_entries,
    }


def _fmt_val(val: Any) -> str:
    if val is None:
        return "null"
    if isinstance(val, (list, dict)):
        return json.dumps(val, ensure_ascii=False, default=str)
    return str(val)


def write_validation_report_files(
    report: dict[str, Any],
    *,
    output_dir: Path | None = None,
    timestamp: str | None = None,
) -> tuple[Path, Path]:
    """Write complete machine-readable JSON and non-truncated human-readable TXT reports."""
    target_dir = output_dir or (PROJECT_ROOT / "reports")
    target_dir.mkdir(parents=True, exist_ok=True)
    ts = timestamp or datetime.now().strftime("%Y%m%d_%H%M%S")

    json_path = target_dir / f"company_validation_full_{ts}.json"
    txt_path = target_dir / f"company_validation_full_{ts}.txt"

    with json_path.open("w", encoding="utf-8") as jf:
        json.dump(report, jf, indent=2, ensure_ascii=False, default=str)
        jf.write("\n")

    sections = report["sections"]
    sec_a = sections["A_persisted_database_snapshot_before"]
    sec_b = sections["B_current_dry_run_results"]
    sec_c = sections["C_persisted_database_snapshot_after"]
    sec_d = sections["D_current_run_proposed_field_update_counts"]
    sec_e = sections["E_current_run_status_counts"]
    ats_dist = report["ats_distribution"]
    conn_cands = report["connector_candidates"]

    with txt_path.open("w", encoding="utf-8") as tf:
        def w(line: str = "") -> None:
            tf.write(line + "\n")

        w("=" * 88)
        w("COMPANY REGISTRY FULL VALIDATION AUDIT REPORT")
        w("=" * 88)
        w(f"Generated at       : {report['generated_at']}")
        w(f"Dry-run mode       : {report['dry_run']}")
        w(f"Dry-run persisted  : {report['dry_run_persisted']}")
        w(f"Persisted DB intact: {report['persisted_db_unchanged']}")
        w("")
        w(report["notice"])
        w(report["non_proof_disclaimer"])
        w("")

        w("-" * 88)
        w("SECTION A: PERSISTED DATABASE SNAPSHOT BEFORE RUN")
        w("-" * 88)
        for k, v in sec_a["stats"].items():
            w(f"  {k}: {v}")
        w(f"  evidence_records_total: {sec_a['evidence_records_total']}")
        w(f"  evidence_records_applied: {sec_a['evidence_records_applied']}")
        w(f"  evidence_records_rejected: {sec_a['evidence_records_rejected']}")
        w(f"  audit_log_count: {sec_a['audit_log_count']}")
        w(f"  persisted_ats_distribution: {_fmt_val(sec_a['persisted_ats_distribution'])}")
        w("")

        w("-" * 88)
        w("SECTION B: CURRENT DRY-RUN RESULTS (PROPOSALS ONLY — NOT PERSISTED)" if report["dry_run"] else "SECTION B: CURRENT RUN RESULTS")
        w("-" * 88)
        for k, v in sec_b.items():
            w(f"  {k}: {v}")
        w("")

        w("-" * 88)
        w("SECTION C: PERSISTED DATABASE SNAPSHOT AFTER RUN")
        w("-" * 88)
        for k, v in sec_c["stats"].items():
            w(f"  {k}: {v}")
        w(f"  evidence_records_total: {sec_c['evidence_records_total']}")
        w(f"  evidence_records_applied: {sec_c['evidence_records_applied']}")
        w(f"  evidence_records_rejected: {sec_c['evidence_records_rejected']}")
        w(f"  audit_log_count: {sec_c['audit_log_count']}")
        w(f"  persisted_ats_distribution: {_fmt_val(sec_c['persisted_ats_distribution'])}")
        w(f"  persisted_db_unchanged: {report['persisted_db_unchanged']}")
        w("")

        w("-" * 88)
        w("SECTION D: CURRENT-RUN PROPOSED FIELD UPDATE COUNTS")
        w("-" * 88)
        for field, counts in sec_d.items():
            w(
                f"  {field}: proposed_updates={counts['proposed_updates']}, "
                f"skipped={counts['skipped']}, skip_reasons={_fmt_val(counts['skip_reasons'])}"
            )
        w("")

        w("-" * 88)
        w("SECTION E: CURRENT-RUN STATUS & COVERAGE COUNTS")
        w("-" * 88)
        w("  By Run Status:")
        for st, cnt in sec_e["by_run_status"].items():
            w(f"    {st}: {cnt}")
        w("  By Coverage Category:")
        for cat, cnt in sec_e["by_coverage_status"].items():
            w(f"    {cat}: {cnt}")
        w("")

        w("-" * 88)
        w("SECTION F: ATS PROVIDER DISTRIBUTION (ACTUAL PROPOSED ats_provider VALUES)")
        w("-" * 88)
        w(f"  Identified ATS companies: {ats_dist['identified_provider_total']}")
        for provider, pdata in ats_dist["identified_providers"].items():
            w("")
            w(f"  Provider: {provider} (count={pdata['count']})")
            for c in pdata["companies"]:
                w(
                    f"    - {c['company_name']} | label={c['ats_label']} | "
                    f"ats_identifier={_fmt_val(c['ats_identifier'])} | "
                    f"job_source_type={c['job_source_type']} | "
                    f"evidence_url={_fmt_val(c['evidence_url'])} | "
                    f"confidence={c['confidence']} | "
                    f"verification={c['verification_status']} | "
                    f"run_status={c['run_status']}"
                )
        w("")
        unk = ats_dist["unknown_provider"]
        w(f"  Unknown Provider (kept separate, count={unk['count']}):")
        for c in unk["companies"]:
            w(
                f"    - {c['company_name']} | ats_identifier={_fmt_val(c['ats_identifier'])} | "
                f"job_source_type={c['job_source_type']} | "
                f"evidence_url={_fmt_val(c['evidence_url'])} | "
                f"confidence={c['confidence']} | "
                f"verification={c['verification_status']} | "
                f"run_status={c['run_status']} | "
                f"coverage={c['coverage_status']}"
            )
        if ats_dist["not_attempted"]["count"] > 0:
            w("")
            w(f"  Not Attempted in Current Run (count={ats_dist['not_attempted']['count']}):")
            for c in ats_dist["not_attempted"]["companies"]:
                w(
                    f"    - {c['company_name']} | persisted_ats_provider={c['persisted_ats_provider']} | "
                    f"run_status={c['run_status']}"
                )
        w("")

        w("-" * 88)
        w("SECTION G: CONNECTOR CANDIDATE REPORT")
        w("-" * 88)
        w(f"  {conn_cands['readiness_disclaimer']}")
        candidate_groups = [
            ("Greenhouse candidates", "greenhouse_candidates"),
            ("Lever candidates", "lever_candidates"),
            ("Ashby candidates", "ashby_candidates"),
            ("Workday candidates", "workday_candidates"),
            ("Oracle Recruiting candidates", "oracle_recruiting_candidates"),
            ("iCIMS candidates", "icims_candidates"),
            ("Other/custom platforms", "other_custom_platforms"),
            ("Unknown providers", "unknown_providers"),
        ]
        for label, key in candidate_groups:
            items = conn_cands[key]
            w("")
            w(f"  {label} ({len(items)}):")
            if not items:
                w("    - None")
            else:
                for c in items:
                    w(
                        f"    - {c['company_name']} | provider={c['ats_provider']} "
                        f"({c['ats_label']}) | ats_identifier={_fmt_val(c['ats_identifier'])} | "
                        f"job_source_type={c['job_source_type']} | "
                        f"endpoint_verified={c['endpoint_verified']} | "
                        f"evidence_url={_fmt_val(c['evidence_url'])} | "
                        f"run_status={c['run_status']}"
                    )
        if conn_cands["not_attempted"]:
            w("")
            w(f"  Not attempted ({len(conn_cands['not_attempted'])}):")
            for c in conn_cands["not_attempted"]:
                w(f"    - {c['company_name']} | run_status={c['run_status']}")
        w("")

        w("-" * 88)
        w(f"SECTION H: FULL REGISTRY PER-COMPANY AUDIT ({len(report['companies'])} COMPANIES)")
        w("-" * 88)
        for idx, entry in enumerate(report["companies"], start=1):
            pv = entry["proposed_values"]
            diag = entry["diagnostics"]
            w("")
            w(f"[{idx}/{len(report['companies'])}] {entry['company_name']} ({entry['priority']})")
            w(f"  company_id               : {entry['company_id']}")
            w(f"  company_name             : {entry['company_name']}")
            w(f"  website                  : {_fmt_val(entry['website'])}")
            w(f"  persisted_status_before  : {entry['persisted_status_before']}")
            w(f"  run_status               : {entry['run_status']}")
            w(f"  coverage_status          : {entry['coverage_status']}")
            w(f"  proposed_careers_url     : {_fmt_val(pv['careers_url'])}")
            w(f"  proposed_ats_provider    : {pv['ats_provider']} (label={pv['ats_label']})")
            w(f"  proposed_ats_identifier  : {_fmt_val(pv['ats_identifier'])}")
            w(f"  proposed_job_source_type : {pv['job_source_type']} (label={pv['job_source_label']})")
            w(f"  proposed_funding_stage   : {pv['funding_stage']}")
            w(f"  proposed_employee_range  : {pv['employee_range']}")
            w(f"  proposed_internship_elig : {pv['internship_eligible']}")
            w(f"  proposed_india_locations : {_fmt_val(pv['india_locations'])}")
            w(f"  evidence_count           : {entry['evidence_count']}")
            w(f"  evidence_urls            : {_fmt_val(entry['evidence_urls'])}")
            w("  evidence_snippets        :")
            if entry["evidence_snippets"]:
                for snip in entry["evidence_snippets"]:
                    w(
                        f"    - [{snip['field_name']}] value={_fmt_val(snip['observed_value'])} | "
                        f"method={snip['extraction_method']} | conf={snip['confidence_level']} | "
                        f"status={snip['verification_status']} | url={_fmt_val(snip['source_url'])} | "
                        f"snippet={snip['snippet']}"
                    )
            else:
                w("    - None")

            w("  fields_updated (before -> after):")
            if entry["fields_updated"]:
                for upd in entry["fields_updated"]:
                    w(
                        f"    - {upd['field']}: {_fmt_val(upd['before'])} -> {_fmt_val(upd['after'])} "
                        f"({upd['reason']})"
                    )
            else:
                w("    - None")

            w("  fields_skipped           :")
            if entry["fields_skipped"]:
                for sk in entry["fields_skipped"]:
                    w(
                        f"    - {sk['field']}: current={_fmt_val(sk['current_value'])}, "
                        f"proposed={_fmt_val(sk['proposed_value'])} | reason={sk['reason']}"
                    )
            else:
                w("    - None")

            w(f"  error_message            : {_fmt_val(entry['error_message'])}")
            w(f"  manual_review_reason     : {_fmt_val(entry['needs_manual_review_reason'])}")
            w(f"  http_errors              : {_fmt_val(diag['http_errors'])}")
            w(f"  redirects                : {_fmt_val(diag['redirects'])}")
            w(f"  captcha_detections       : {_fmt_val(diag['captcha_detections'])}")
            w(f"  ssl_failures             : {_fmt_val(diag['ssl_failures'])}")
            w(f"  browser_limitations      : {_fmt_val(diag['browser_limitations'])}")
            if diag.get("blocked_reasons"):
                w(f"  blocked_reasons          : {_fmt_val(diag['blocked_reasons'])}")
            if diag.get("candidate_careers_url"):
                w(f"  blocked_candidate_url    : {diag['candidate_careers_url']}")

        w("")
        w("=" * 88)
        w("END OF FULL REGISTRY VALIDATION AUDIT REPORT")
        w("=" * 88)

    return json_path, txt_path


async def run_full_validation_audit(
    session_factory: sessionmaker[Session],
    *,
    settings: Settings | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    browser_adapter: OptionalPlaywrightAdapter | None = None,
    statuses: list[str] | None = None,
    priority: str | None = None,
    limit: int | None = None,
    company_ids: list[uuid.UUID] | None = None,
    dry_run: bool = True,
    output_dir: Path | None = None,
    timestamp: str | None = None,
) -> dict[str, Any]:
    """Run enrichment validation and generate full JSON + TXT audit reports."""
    resolved_settings = settings or get_settings()
    with session_factory() as session:
        snapshot_before = capture_persisted_snapshot(session)

    svc = CompanyEnrichmentService(
        session_factory,
        settings=resolved_settings,
        transport=transport,
        browser_adapter=browser_adapter,
    )
    outcomes = await svc.enrich_companies(
        statuses=statuses,
        priority=priority,
        limit=limit,
        company_ids=company_ids,
        dry_run=dry_run,
    )

    with session_factory() as session:
        snapshot_after = capture_persisted_snapshot(session)
        report = build_full_validation_report(
            session,
            outcomes=outcomes,
            snapshot_before=snapshot_before,
            snapshot_after=snapshot_after,
            dry_run=dry_run,
        )

    json_path, txt_path = write_validation_report_files(
        report,
        output_dir=output_dir,
        timestamp=timestamp,
    )
    return {
        "json_path": str(json_path),
        "txt_path": str(txt_path),
        "report": report,
    }
