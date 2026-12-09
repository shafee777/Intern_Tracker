"""Idempotent seed loader for normalized companies.json."""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from pathlib import Path
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from intern_tracker.config import DATA_DIR
from intern_tracker.db.models import Company, CompanyEnrichment
from intern_tracker.logging_config import get_logger

logger = get_logger("seed_loader")


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def load_companies_from_json(
    session: Session,
    json_path: Path = DATA_DIR / "companies.json",
    mode: Literal["insert-only", "safe-upsert"] = "insert-only",
) -> dict[str, int | str]:
    """Load normalized companies from JSON idempotently.

    Modes:
    - insert-only: skips existing companies without modifying them.
    - safe-upsert: inserts missing companies and fills only NULL/'Unknown'/empty fields on
      existing rows without overwriting verified values, UUIDs, or original metadata.
    """
    records = json.loads(json_path.read_text(encoding="utf-8"))
    inserted = 0
    updated = 0
    skipped = 0
    enrichment_created = 0

    for item in records:
        cid = uuid.UUID(item["company_id"])
        existing = session.get(Company, cid)
        if existing is None:
            existing = session.scalar(
                select(Company).where(Company.company_name == item["company_name"])
            )

        if existing is None:
            company = Company(
                company_id=cid,
                company_name=item["company_name"],
                website=item.get("website"),
                industry=item.get("industry", "Unknown"),
                company_type=item.get("company_type", "Unknown"),
                funding_stage=item.get("funding_stage", "Unknown"),
                employee_range=item.get("employee_range", "Unknown"),
                india_locations=item.get("india_locations", []),
                internship_eligible=item.get("internship_eligible", "Unknown"),
                careers_url=item.get("careers_url"),
                ats_provider=item.get("ats_provider", "Unknown"),
                ats_identifier=item.get("ats_identifier"),
                job_source_type=item.get("job_source_type", "Unknown"),
                contact_source=item.get("contact_source", []),
                priority=item.get("priority", "P1"),
                last_verified_at=_parse_iso(item.get("last_verified_at")),
                description=item.get("description"),
                original_category=item.get("original_category"),
                original_location_text=item.get("original_location_text"),
                data_confidence=item.get("data_confidence", "Medium"),
                data_source=item.get("data_source", "data/companies.json"),
                created_at=_parse_iso(item.get("created_at")),
                updated_at=_parse_iso(item.get("updated_at")),
            )
            session.add(company)
            session.flush()
            session.add(
                CompanyEnrichment(
                    enrichment_id=uuid.uuid4(),
                    company_id=company.company_id,
                    enrichment_status="PENDING",
                )
            )
            inserted += 1
            enrichment_created += 1
            continue

        if session.scalar(
            select(CompanyEnrichment).where(CompanyEnrichment.company_id == existing.company_id)
        ) is None:
            session.add(
                CompanyEnrichment(
                    enrichment_id=uuid.uuid4(),
                    company_id=existing.company_id,
                    enrichment_status="PENDING",
                )
            )
            enrichment_created += 1

        if mode == "insert-only":
            skipped += 1
            continue

        changed = False
        for field in (
            "industry",
            "company_type",
            "funding_stage",
            "employee_range",
            "internship_eligible",
            "ats_provider",
            "job_source_type",
        ):
            incoming = item.get(field)
            current = getattr(existing, field)
            if current in (None, "Unknown") and incoming not in (None, "Unknown"):
                setattr(existing, field, incoming)
                changed = True

        for nullable_field in ("website", "careers_url", "ats_identifier"):
            incoming = item.get(nullable_field)
            current = getattr(existing, nullable_field)
            if current is None and incoming is not None:
                setattr(existing, nullable_field, incoming)
                changed = True

        if not existing.india_locations and item.get("india_locations"):
            existing.india_locations = item["india_locations"]
            changed = True

        if not existing.contact_source and item.get("contact_source"):
            existing.contact_source = item["contact_source"]
            changed = True

        if changed:
            updated += 1
        else:
            skipped += 1

    session.commit()
    summary: dict[str, int | str] = {
        "total_source_records": len(records),
        "inserted": inserted,
        "updated": updated,
        "skipped": skipped,
        "enrichment_rows_created": enrichment_created,
        "mode": mode,
    }
    logger.info("Seed load completed", extra=summary)
    return summary
