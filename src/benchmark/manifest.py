"""Deterministic 50-company balanced manifest builder with official careers verification (read-only)."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from benchmark.config import (
    DEFAULT_DB_PATH,
    DEFAULT_DRYRUN_REPORT_PATH,
    DEFAULT_MANIFEST_PATH,
    DEFAULT_MANIFEST_REVIEW_PATH,
    TARGET_SAMPLE_QUOTAS,
    open_readonly_sqlite,
)
from benchmark.manifest_verifier import (
    MANIFEST_REPLACEMENTS,
    PREVALIDATED_COMPANY_RECORDS,
    QUOTA_LIMITATIONS,
    is_generic_non_career_url,
    write_manifest_review_txt,
)
from benchmark.schemas import BenchmarkManifest, ManifestCompanyEntry

# Curated balanced candidates after official careers URL verification & same-bucket replacements.
CURATED_CANDIDATES: dict[str, list[tuple[str, str]]] = {
    "VERIFIED": [
        ("Razorpay", "Control: verified Greenhouse public API board (razorpaysoftwareprivatelimited)"),
        ("CRED", "Control: verified Lever public API board (Indian FinTech)"),
        ("Composio", "Control: verified Ashby public API board (AI / Developer Tools)"),
        ("BrowserStack", "Control: verified Workday portal (browserstack.wd3.myworkdayjobs.com/External)"),
        ("American Express", "Control: verified Oracle Recruiting portal (Global FinTech)"),
        ("Atlassian", "Control: verified iCIMS portal embedded in /company/careers/all-jobs"),
        ("Atomicwork", "Control: verified Polymer board referenced via /company/careers (AI / SaaS)"),
    ],
    "PARTIALLY_VERIFIED": [
        ("Groww", "Known baseline ATS gap: job-boards.eu.greenhouse.io classified as Custom; EU host validated"),
        ("Dream11", "Official careers page verified; legacy Lever API endpoint 404 NOT confirmed as ATS"),
        ("Decentro", "Custom/aggregator careers link observed on official careers page"),
        ("Detect Technologies", "Custom careers platform with HTML postings (Indian DeepTech)"),
        ("Facilio", "Custom careers platform with HTML postings (Indian SaaS)"),
        ("SuperOps", "Custom careers platform with HTML postings (Indian SaaS)"),
        ("Chargebee", "Verified official careers page with Unknown ATS (SaaS)"),
        ("Elastic", "Verified official careers page with Unknown ATS (Cloud / Search)"),
        ("Stripe", "Verified India-localized careers page (/in/careers) with Unknown ATS"),
        ("Zoho", "Verified official careers page with Unknown ATS (Indian Product)"),
        ("Microsoft", "Verified official careers page with redirects and Unknown ATS (Global Big Tech)"),
        ("Rippling", "Verified India-localized careers page (/en-IN/careers) with Unknown ATS"),
        ("Thoughtworks", "Verified official careers page with Unknown ATS (Global Consulting/Tech India)"),
        ("Kissflow", "Replacement for blocked Appsmith: verified careers.kissflow.com (Indian SaaS)"),
        ("TrueFoundry", "Replacement for JS-empty Google shell: verified truefoundry.com/careers (AI/Infra)"),
    ],
    "NEEDS_MANUAL_REVIEW": [
        ("Cisco", "Verified careers.cisco.com Phenom portal (dry-run homepage hit 403)"),
        ("Freshworks", "Verified SmartRecruiters board discovered from official navigation"),
        ("Swiggy", "Verified careers.swiggy.in official careers subdomain (Indian Consumer Tech)"),
        ("Meta (Facebook)", "Verified metacareers.com portal (dry-run homepage hit 403)"),
        ("Goldman Sachs", "Verified goldmansachs.com/careers portal (Global Banking)"),
        ("Barclays", "Verified home.barclays/careers/ portal (Global Banking)"),
        ("Hasura", "Verified promptql.io/careers redirect target linking Gem ATS board"),
        ("Pine Labs", "Verified pinelabs.com/careers official portal (Indian FinTech)"),
        ("Zerodha", "Verified careers.zerodha.com official subdomain (Indian FinTech)"),
        ("Flipkart", "Verified flipkartcareers.com official portal (Indian E-commerce)"),
        ("Oracle", "Replacement for blocked Coinbase: verified oracle.com/in/careers/ (India localized)"),
        ("Adobe", "Replacement for blocked Uber: verified adobe.com/careers.html"),
        ("SAP Labs", "Replacement for blocked Amazon (AWS): verified careers.sap.com (SuccessFactors)"),
        ("Perfios", "Replacement for unverified Meesho: verified perfios.ai/careers/ (Indian FinTech)"),
        ("Qualcomm", "Replacement for blocked PayPal: verified qualcomm.com/company/careers"),
        ("Nutanix", "Replacement for unverified Hoppscotch: verified jobs.jobvite.com/nutanix"),
        ("Slice", "Replacement for corporate-anchor Nykaa: verified slice.bank.in/careers (Indian FinTech)"),
        ("Rubrik", "Replacement for unverified Target in India: verified rubrik.com/company/careers"),
        ("Synopsys", "Replacement for unverified Broadcom: verified careers.synopsys.com"),
        ("Autodesk", "Replacement for acquired/redirected Confluent: verified autodesk.com/careers/overview"),
    ],
    "FAILED": [
        ("AMD", "Baseline FAILED; verified https://www.amd.com/en/corporate/careers.html"),
        ("Dozee", "Replacement for blocked Arcesium (429): verified dozeehealth.ai/careers -> Lever HTTP 200"),
        ("Morgan Stanley", "Replacement for blocked DevRev (429): verified morganstanley.com/people"),
        ("Myntra", "Baseline FAILED; verified https://careers.myntra.com"),
        ("Netflix", "Baseline FAILED (DecodingError); verified https://jobs.netflix.com/ (Eightfold)"),
        ("Okta", "Baseline FAILED (timeout); verified https://www.okta.com/company/careers/"),
        ("PolicyBazaar", "Replacement for timed-out Digantara: verified policybazaar.com/careers/"),
        (
            "MakeMyTrip",
            "Only 7 of 13 FAILED companies verified statically; official careers.makemytrip.com SPA held with benchmark_target_url=None pending quota/SPA approval",
        ),
    ],
}

_REPLACEMENT_LOOKUP: dict[str, dict[str, str]] = {
    rep["replacement_company"].split(" (")[0]: rep for rep in MANIFEST_REPLACEMENTS
}


def _load_db_company_metadata(db_path: Path) -> dict[str, dict[str, Any]]:
    conn = open_readonly_sqlite(db_path)
    try:
        rows = conn.execute(
            """
            SELECT
                c.company_id,
                c.company_name,
                c.website,
                c.company_type,
                c.industry,
                c.priority,
                c.india_locations,
                c.careers_url,
                c.ats_provider,
                c.ats_identifier,
                COALESCE(ce.enrichment_status, 'PENDING') AS persisted_status
            FROM companies c
            LEFT JOIN company_enrichments ce ON c.company_id = ce.company_id
            """
        ).fetchall()
        out: dict[str, dict[str, Any]] = {}
        for r in rows:
            locs_raw = r[6]
            if isinstance(locs_raw, str):
                try:
                    locs = json.loads(locs_raw)
                except json.JSONDecodeError:
                    locs = []
            elif isinstance(locs_raw, list):
                locs = list(locs_raw)
            else:
                locs = []
            out[str(r[0])] = {
                "company_id": str(r[0]),
                "company_name": str(r[1]),
                "website": r[2],
                "company_type": r[3] or "Unknown",
                "industry": r[4] or "Unknown",
                "priority": r[5] or "P1",
                "india_locations_persisted": locs,
                "persisted_careers_url": r[7],
                "persisted_ats_provider": r[8] or "Unknown",
                "persisted_ats_identifier": r[9],
                "persisted_enrichment_status": str(r[10] or "PENDING"),
            }
        return out
    finally:
        conn.close()


def _infer_expected_provider(
    entry: dict[str, Any],
    prevalidated: dict[str, Any] | None = None,
) -> tuple[str | None, str | None]:
    """Only return expected_provider when independently evidenced by a live verified source."""
    if prevalidated is not None:
        if "expected_provider" in prevalidated:
            return prevalidated["expected_provider"], prevalidated.get(
                "expected_provider_evidence_url"
            )
        return None, None

    proposed = entry.get("proposed_values") or {}
    provider = proposed.get("ats_provider") or "Unknown"
    ats_label = proposed.get("ats_label") or "Unknown"
    ev_urls = entry.get("evidence_urls") or []
    snippets = entry.get("evidence_snippets") or []

    for url in ev_urls:
        if "greenhouse.io/" in str(url).lower():
            return "Greenhouse", str(url)

    ats_ev = next((s for s in snippets if s.get("field_name") == "ats_provider"), None)
    if provider != "Unknown" and ats_ev:
        ver_status = ats_ev.get("verification_status")
        if ver_status == "VERIFIED" and provider != "Other":
            return provider, ats_ev.get("source_url")
        if ver_status == "VERIFIED" and provider == "Other" and ats_label not in {
            "Unknown",
            "Custom careers platform",
        }:
            return ats_label, ats_ev.get("source_url")

    return None, None


def _to_manifest_entry(
    dry_entry: dict[str, Any],
    db_row: dict[str, Any],
    selection_reason: str,
) -> ManifestCompanyEntry:
    company_name = str(dry_entry["company_name"])
    proposed = dry_entry.get("proposed_values") or {}
    website = dry_entry.get("website") or db_row.get("website")
    pre = PREVALIDATED_COMPANY_RECORDS.get(company_name)

    if pre is not None:
        official_careers_url = pre["official_careers_url"]
        careers_url_final = pre["careers_url_final"]
        careers_url_verified = bool(pre["careers_url_verified"])
        verification_method = str(pre["careers_url_verification_method"])
        verification_evidence = str(pre["careers_url_evidence"])
        verification_status = str(pre["careers_url_verification_status"])
        india_access = str(pre.get("india_listings_accessible") or "UNKNOWN")
        india_notes = pre.get("india_evaluation_notes")
        unresolved = list(pre.get("unresolved_issues") or [])
        if careers_url_verified and careers_url_final:
            target_url = careers_url_final
            origin = (
                "verified_official_job_board"
                if verification_status == "VERIFIED_OFFICIAL_JOB_BOARD"
                else "verified_official_careers"
            )
        else:
            # Never fall back to company homepage when careers URL is unverified
            target_url = None
            origin = "unverified_spa_manual_review"
    else:
        cand_url = proposed.get("careers_url") or db_row.get("persisted_careers_url")
        is_bad, bad_msg = is_generic_non_career_url(cand_url, website=website)
        if cand_url and not is_bad:
            official_careers_url = str(cand_url)
            careers_url_final = str(cand_url)
            careers_url_verified = True
            verification_method = "dry_run_careers_url"
            verification_evidence = f"Dry-run careers_url validated non-generic: {cand_url}"
            verification_status = "VERIFIED_OFFICIAL_CAREERS"
            target_url = official_careers_url
            origin = "verified_official_careers"
        else:
            official_careers_url = None
            careers_url_final = None
            careers_url_verified = False
            verification_method = "rejected_homepage_or_missing"
            verification_evidence = bad_msg or "No verified official careers URL; homepage fallback forbidden"
            verification_status = "UNVERIFIED"
            target_url = None
            origin = "no_verified_careers_url"
        india_access = "UNKNOWN"
        india_notes = None
        unresolved = []

    expected_provider, expected_ev_url = _infer_expected_provider(dry_entry, prevalidated=pre)
    rep_info = _REPLACEMENT_LOOKUP.get(company_name)

    return ManifestCompanyEntry(
        company_id=str(dry_entry["company_id"]),
        company_name=company_name,
        website=website,
        company_type=str(db_row.get("company_type") or "Unknown"),
        industry=str(db_row.get("industry") or "Unknown"),
        priority=str(dry_entry.get("priority") or db_row.get("priority") or "P1"),
        persisted_enrichment_status=str(
            db_row.get("persisted_enrichment_status")
            or dry_entry.get("persisted_status_before")
            or "PENDING"
        ),
        dry_run_enrichment_status=str(dry_entry.get("run_status") or "UNKNOWN"),
        dry_run_coverage_status=dry_entry.get("coverage_status"),
        official_careers_url=official_careers_url,
        benchmark_target_url=target_url,
        target_url_origin=origin,
        careers_url_verified=careers_url_verified,
        careers_url_verification_method=verification_method,
        careers_url_evidence=verification_evidence,
        careers_url_final=careers_url_final,
        careers_url_verification_status=verification_status,
        current_proposed_ats_provider=str(proposed.get("ats_provider") or "Unknown"),
        current_proposed_ats_label=str(proposed.get("ats_label") or "Unknown"),
        current_proposed_ats_identifier=proposed.get("ats_identifier"),
        current_proposed_job_source_type=str(proposed.get("job_source_type") or "Unknown"),
        india_locations_persisted=list(db_row.get("india_locations_persisted") or []),
        india_listings_accessible=india_access,
        india_evaluation_notes=india_notes,
        selection_reason=selection_reason,
        expected_provider=expected_provider,
        expected_provider_evidence_url=expected_ev_url,
        replaced_company_name=rep_info["removed_company"] if rep_info else None,
        replacement_reason=rep_info["reason"] if rep_info else None,
        unresolved_issues=unresolved,
    )


def build_benchmark_manifest(
    *,
    db_path: Path = DEFAULT_DB_PATH,
    dry_run_report_path: Path = DEFAULT_DRYRUN_REPORT_PATH,
    limit: int = 50,
    quotas: dict[str, int] | None = None,
) -> BenchmarkManifest:
    """Create a deterministic, balanced manifest from validated official careers evidence (read-only)."""
    target_quotas = dict(quotas or TARGET_SAMPLE_QUOTAS)
    if limit != sum(target_quotas.values()):
        total_q = sum(target_quotas.values())
        scaled: dict[str, int] = {}
        assigned = 0
        keys = list(target_quotas.keys())
        for idx, k in enumerate(keys):
            if idx == len(keys) - 1:
                scaled[k] = max(0, limit - assigned)
            else:
                val = int(round(limit * (target_quotas[k] / total_q)))
                scaled[k] = val
                assigned += val
        target_quotas = scaled

    db_meta = _load_db_company_metadata(db_path)
    dry_run_data = json.loads(dry_run_report_path.read_text(encoding="utf-8"))
    dry_run_companies: list[dict[str, Any]] = dry_run_data.get("companies") or []
    by_name: dict[str, dict[str, Any]] = {c["company_name"]: c for c in dry_run_companies}

    selected: list[ManifestCompanyEntry] = []
    seen_ids: set[str] = set()

    for status, quota in target_quotas.items():
        if quota <= 0:
            continue
        bucket_picked = 0

        for cand_name, reason in CURATED_CANDIDATES.get(status, []):
            if bucket_picked >= quota:
                break
            entry = by_name.get(cand_name)
            if entry is None or entry.get("run_status") != status:
                continue
            cid = str(entry["company_id"])
            if cid in seen_ids:
                continue
            seen_ids.add(cid)
            selected.append(_to_manifest_entry(entry, db_meta.get(cid, {}), reason))
            bucket_picked += 1

        if bucket_picked < quota:
            pool = [
                c
                for c in dry_run_companies
                if c.get("run_status") == status and str(c["company_id"]) not in seen_ids
            ]
            pool.sort(
                key=lambda c: (
                    0 if c.get("company_name") in PREVALIDATED_COMPANY_RECORDS else 1,
                    0 if (c.get("proposed_values") or {}).get("careers_url") else 1,
                    c.get("priority", "P2"),
                    c.get("company_name", ""),
                )
            )
            for entry in pool:
                if bucket_picked >= quota:
                    break
                cid = str(entry["company_id"])
                seen_ids.add(cid)
                reason = (
                    f"Auto-selected {status} ({entry.get('coverage_status')}) "
                    f"with ATS={(entry.get('proposed_values') or {}).get('ats_provider', 'Unknown')}"
                )
                selected.append(_to_manifest_entry(entry, db_meta.get(cid, {}), reason))
                bucket_picked += 1

    actual_counts: dict[str, int] = {}
    for item in selected:
        st = item.dry_run_enrichment_status or item.persisted_enrichment_status
        actual_counts[st] = actual_counts.get(st, 0) + 1

    selected_names = {c.company_name for c in selected}
    active_replacements = [
        r
        for r in MANIFEST_REPLACEMENTS
        if r["replacement_company"].split(" (")[0] in selected_names
    ]

    return BenchmarkManifest(
        manifest_version="2.0",
        generated_at=datetime.now(timezone.utc).isoformat(),
        source_database=str(db_path),
        source_dry_run_report=str(dry_run_report_path),
        total_companies=len(selected),
        status_quotas=actual_counts,
        replacements=active_replacements,
        quota_limitations=list(QUOTA_LIMITATIONS),
        companies=selected,
    )


def save_manifest(
    manifest: BenchmarkManifest,
    output_path: Path = DEFAULT_MANIFEST_PATH,
    review_path: Path | None = None,
) -> Path:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(manifest.model_dump_json(indent=2) + "\n", encoding="utf-8")
    if review_path is not None:
        write_manifest_review_txt(manifest, output_path=review_path)
    return output_path


def load_manifest(path: Path = DEFAULT_MANIFEST_PATH) -> BenchmarkManifest:
    return BenchmarkManifest.model_validate_json(path.read_text(encoding="utf-8"))
