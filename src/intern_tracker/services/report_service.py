"""Markdown enrichment report generator."""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from intern_tracker.config import DATA_DIR
from intern_tracker.db.models import Company, CompanyEnrichment, EnrichmentFieldEvidence
from intern_tracker.services.db_updater import EnrichmentRepository


def generate_enrichment_report(
    session: Session,
    output_path: Path = DATA_DIR / "enrichment_report.md",
) -> str:
    """Generate a comprehensive Markdown summary of current enrichment state."""
    repo = EnrichmentRepository()
    stats = repo.get_stats(session)

    ats_rows = session.execute(
        select(Company.ats_provider, func.count()).group_by(Company.ats_provider)
    ).all()
    ats_counts = Counter({k: v for k, v in ats_rows})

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

    enrichment_rows = session.execute(
        select(Company.company_name, Company.priority, CompanyEnrichment)
        .join(CompanyEnrichment, Company.company_id == CompanyEnrichment.company_id)
        .order_by(Company.priority.asc(), Company.company_name.asc())
    ).all()

    failed_list = [
        (name, prio, enr.last_error or "Unknown error")
        for name, prio, enr in enrichment_rows
        if enr.enrichment_status == "FAILED"
    ]
    manual_list = [
        (name, prio, enr.needs_manual_review_reason or "Needs manual review")
        for name, prio, enr in enrichment_rows
        if enr.enrichment_status == "NEEDS_MANUAL_REVIEW"
    ]
    verified_list = [
        (name, prio, enr.discovered_careers_url, enr.detected_ats_label)
        for name, prio, enr in enrichment_rows
        if enr.enrichment_status in {"VERIFIED", "PARTIALLY_VERIFIED"}
    ]

    now = datetime.now(timezone.utc).isoformat()
    lines = [
        "# Company Verification & Enrichment Report",
        "",
        f"Generated at: `{now}`",
        "",
        "## 1. Enrichment Status Summary",
        "",
        "| Metric | Count |",
        "|---|---:|",
        f"| Total companies in registry | {stats.total_companies} |",
        f"| `VERIFIED` | {stats.verified} |",
        f"| `PARTIALLY_VERIFIED` | {stats.partially_verified} |",
        f"| `FAILED` | {stats.failed} |",
        f"| `NEEDS_MANUAL_REVIEW` | {stats.needs_manual_review} |",
        f"| `PENDING` | {stats.pending} |",
        f"| `IN_PROGRESS` | {stats.in_progress} |",
        f"| Verified careers URLs | {stats.careers_verified} |",
        f"| Identified ATS providers (non-Unknown) | {stats.ats_identified} |",
        f"| Confirmed `internship_eligible = 'Yes'` | {stats.internship_yes} |",
        f"| Provenance evidence records logged | {evidence_total} ({evidence_applied} active applied, {evidence_rejected} superseded/rejected) |",
        "",
        "## 2. ATS Provider Distribution",
        "",
        "| ATS Provider | Count |",
        "|---|---:|",
    ]
    for provider, cnt in sorted(ats_counts.items(), key=lambda kv: (-kv[1], kv[0])):
        lines.append(f"| {provider} | {cnt} |")

    lines.extend(["", "## 3. Verified & Partially Verified Companies", ""])
    if verified_list:
        for name, prio, url, ats_label in verified_list[:50]:
            lines.append(f"- **{name}** ({prio}) — careers: `{url}` | ATS: `{ats_label}`")
    else:
        lines.append("- None yet.")

    lines.extend(["", "## 4. Failed Companies", ""])
    if failed_list:
        for name, prio, err in failed_list[:50]:
            lines.append(f"- **{name}** ({prio}) — {err}")
    else:
        lines.append("- None.")

    lines.extend(["", "## 5. Companies Requiring Manual Review", ""])
    if manual_list:
        for name, prio, reason in manual_list[:50]:
            lines.append(f"- **{name}** ({prio}) — {reason}")
    else:
        lines.append("- None.")

    content = "\n".join(lines) + "\n"
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(content, encoding="utf-8")
    return content
