"""Export blocked, failed, partial, and unsupported companies to a human watchlist CSV."""

from __future__ import annotations

import argparse
import csv
import sys
import time
from pathlib import Path

from sqlalchemy import func, select

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from intern_tracker.config import get_settings
from intern_tracker.db import create_db_engine, create_session_factory
from intern_tracker.db.models import Company, CompanyEnrichment, JobDiscoveryRun


def _classify_watchlist_entry(
    discovery_status: str, http_status: int | None, err: str | None
) -> tuple[str, int]:
    low = (err or "").lower()
    if discovery_status == "BLOCKED" or http_status == 429:
        return "COOLDOWN_DEFERRED", 1
    if http_status == 302 or "302" in low or "outage" in low:
        return "TRANSIENT_OUTAGE", 1
    if "us-only" in low or "region" in low:
        return "REGION_MISMATCH", 30
    if "paused" in low:
        return "PAUSED", 14
    if any(tok in low for tok in ("lacks verified", "refusing to guess", "vanity careers")):
        return "NEEDS_COORDINATES", 7
    if discovery_status == "PARTIAL":
        return "PARTIAL_CAPPED", 1
    return "MANUAL_ONLY", 30


def export_manual_watchlist(out_csv: Path, *, database_url: str | None = None) -> int:
    """Export all non-clean companies from the DB to `out_csv` ordered by category and name."""
    settings = get_settings(database_url)
    engine = create_db_engine(settings.database_url)
    Session = create_session_factory(engine)
    now = time.time()

    with Session() as session:
        latest = (
            select(
                JobDiscoveryRun.company_id,
                JobDiscoveryRun.discovery_status,
                JobDiscoveryRun.http_status,
                JobDiscoveryRun.error_message,
                func.row_number()
                .over(
                    partition_by=JobDiscoveryRun.company_id,
                    order_by=JobDiscoveryRun.sync_started_at.desc(),
                )
                .label("rn"),
            )
            .subquery()
        )
        rows = session.execute(
            select(
                Company.company_name,
                Company.ats_provider,
                CompanyEnrichment.detected_ats_label,
                CompanyEnrichment.discovered_careers_url,
                Company.careers_url,
                latest.c.discovery_status,
                latest.c.http_status,
                latest.c.error_message,
            )
            .outerjoin(CompanyEnrichment, Company.company_id == CompanyEnrichment.company_id)
            .join(latest, Company.company_id == latest.c.company_id)
            .where(
                latest.c.rn == 1,
                latest.c.discovery_status.in_(["BLOCKED", "FAILED", "UNSUPPORTED", "PARTIAL"]),
            )
            .order_by(latest.c.discovery_status, Company.company_name)
        ).all()

    out_csv.parent.mkdir(parents=True, exist_ok=True)
    with out_csv.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(
            [
                "company",
                "watchlist_category",
                "discovery_status",
                "provider",
                "detected_label",
                "careers_url",
                "reason",
                "recheck_after",
            ]
        )
        for name, prov, label, disc_url, raw_url, d_status, h_status, err in rows:
            cat, days = _classify_watchlist_entry(d_status, h_status, err)
            when = time.strftime("%Y-%m-%d", time.localtime(now + days * 86400))
            writer.writerow(
                [
                    name,
                    cat,
                    d_status,
                    prov,
                    label or "",
                    disc_url or raw_url or "",
                    (err or "")[:300],
                    when,
                ]
            )
    return len(rows)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Export non-clean companies to a manual watchlist CSV.")
    ap.add_argument("--out", default="reports/manual_watchlist.csv")
    ap.add_argument("--database-url", default=None)
    args = ap.parse_args(argv)
    count = export_manual_watchlist(Path(args.out), database_url=args.database_url)
    print(f"Exported {count} companies to {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
