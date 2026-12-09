"""Re-verify the 5 audited companies and apply safe, provenance-tracked corrections."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
import uuid
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from intern_tracker.config import DATA_DIR, get_settings
from intern_tracker.db import Company, create_db_engine, create_session_factory
from intern_tracker.http import AsyncHttpClient
from intern_tracker.logging_config import configure_logging
from intern_tracker.schemas.enrichment import CompanyEnrichmentBundle
from intern_tracker.services import (
    ATSDetectionService,
    CareersDiscoveryService,
    CompanyResearchService,
    ContactDiscoveryService,
    EnrichmentRepository,
    generate_enrichment_report,
)
from intern_tracker.services.enrichment_service import _determine_status

AUDITED_COMPANY_NAMES = [
    "AgniKul Cosmos",
    "American Express",
    "Appsmith",
    "Atlassian",
    "Atomicwork",
]


async def run_audit_correction(dry_run: bool = True) -> list[dict[str, Any]]:
    settings = get_settings()
    engine = create_db_engine(settings.database_url)
    SessionFactory = create_session_factory(engine)
    repo = EnrichmentRepository()

    with SessionFactory() as session:
        targets = []
        for name in AUDITED_COMPANY_NAMES:
            row = session.query(Company).filter(Company.company_name == name).one()
            targets.append(
                {
                    "company_id": row.company_id,
                    "company_name": row.company_name,
                    "website": row.website,
                    "before": {
                        "careers_url": row.careers_url,
                        "ats_provider": row.ats_provider,
                        "ats_identifier": row.ats_identifier,
                        "job_source_type": row.job_source_type,
                        "employee_range": row.employee_range,
                        "internship_eligible": row.internship_eligible,
                        "india_locations": row.india_locations,
                        "contact_source": row.contact_source,
                    },
                }
            )

    run_id = uuid.uuid4()
    outputs: list[dict[str, Any]] = []

    async with AsyncHttpClient(settings=settings) as http:
        careers_svc = CareersDiscoveryService(http, settings=settings)
        ats_svc = ATSDetectionService(http)
        research_svc = CompanyResearchService(http)
        contact_svc = ContactDiscoveryService(http)

        for target in targets:
            cid = target["company_id"]
            cname = target["company_name"]
            website = target["website"]
            start = time.monotonic()

            careers = await careers_svc.discover(cname, website)
            ats = await ats_svc.detect(careers.careers_url, careers.html_content)
            research = await research_svc.enrich(website, careers, ats)
            contacts = await contact_svc.discover(
                website, careers.careers_url, careers.html_content
            )
            status, err_msg, manual_reason = _determine_status(careers, ats)
            duration_ms = int((time.monotonic() - start) * 1000)

            bundle = CompanyEnrichmentBundle(
                company_id=cid,
                company_name=cname,
                status=status,
                careers=careers,
                ats=ats,
                research=research,
                contacts=contacts,
                error_message=err_msg,
                needs_manual_review_reason=manual_reason,
                duration_ms=duration_ms,
            )

            reset_defaults: dict[str, Any] = {
                "careers_url": None,
                "ats_provider": "Unknown",
                "ats_identifier": None,
                "job_source_type": "Unknown",
                "internship_eligible": "Unknown",
                "data_confidence": "Medium",
            }
            if cname == "American Express":
                reset_defaults["contact_source"] = []
            if cname == "Appsmith":
                # Previous run falsely extracted HeyJobs' headcount (201-500) and misparsed /team CTO wrapper
                reset_defaults["employee_range"] = "Unknown"
                reset_defaults["contact_source"] = [
                    {
                        "contact_type": "Engineering Manager / Technical Recruiter",
                        "name": None,
                        "source_url": None,
                        "verified": False,
                    }
                ]

            if not dry_run:
                with SessionFactory() as session:
                    company = repo.get_company(session, cid)
                    assert company is not None
                    res = repo.apply_audit_correction(
                        session,
                        company,
                        bundle,
                        run_id=run_id,
                        reset_fields_to_default=reset_defaults,
                        reason="Phase 2.1 enrichment quality audit correction",
                    )
                    session.refresh(company)
                    after = {
                        "careers_url": company.careers_url,
                        "ats_provider": company.ats_provider,
                        "ats_identifier": company.ats_identifier,
                        "job_source_type": company.job_source_type,
                        "employee_range": company.employee_range,
                        "internship_eligible": company.internship_eligible,
                        "india_locations": company.india_locations,
                        "contact_source": company.contact_source,
                    }
            else:
                res = {"dry_run": True, "status": status.value}
                after = {
                    "careers_url": careers.careers_url if careers.verified else None,
                    "ats_provider": ats.ats_provider,
                    "ats_label": ats.ats_label,
                    "ats_identifier": ats.ats_identifier,
                    "job_source_type": ats.job_source_type,
                    "employee_range": research.employee_range,
                    "internship_eligible": research.internship_eligible,
                    "india_locations": research.india_locations,
                    "contacts": [c.model_dump() for c in contacts.contacts],
                    "status": status.value,
                    "notes": manual_reason or ats.notes,
                }

            outputs.append(
                {
                    "company_name": cname,
                    "company_id": str(cid),
                    "before": target["before"],
                    "after": after,
                    "outcome": res,
                }
            )

    if not dry_run:
        with SessionFactory() as session:
            generate_enrichment_report(session, output_path=DATA_DIR / "enrichment_report.md")

    return outputs


def main() -> int:
    parser = argparse.ArgumentParser(description="Re-verify and correct the 5 audited companies.")
    parser.add_argument("--apply", action="store_true", help="Apply corrections to DB (default is dry-run).")
    args = parser.parse_args()
    configure_logging("WARNING")
    res = asyncio.run(run_audit_correction(dry_run=not args.apply))
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
