"""CLI for Phase 2: Database initialization, seeding, enrichment, stats, and reporting."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from intern_tracker.config import DATA_DIR, DEFAULT_SQLITE_PATH, PROJECT_ROOT, get_settings
from intern_tracker.db import create_db_engine, create_session_factory, init_database
from intern_tracker.logging_config import configure_logging
from intern_tracker.services import (
    CompanyEnrichmentService,
    ManualVerificationItem,
    apply_manual_verifications,
    generate_enrichment_report,
    run_full_validation_audit,
)
from intern_tracker.services.seed_loader import load_companies_from_json


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="enrich_companies.py",
        description="Intern Tracker — Company Verification & Enrichment CLI",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init-db", help="Initialize companies and additive enrichment tables.")
    p_init.add_argument("--database-url", default=None)

    p_seed = sub.add_parser("seed", help="Idempotently load normalized companies from JSON.")
    p_seed.add_argument("--database-url", default=None)
    p_seed.add_argument("--mode", choices=["insert-only", "safe-upsert"], default="insert-only")
    p_seed.add_argument("--json-path", type=Path, default=DATA_DIR / "companies.json")

    p_one = sub.add_parser("enrich-one", help="Verify and enrich one company by UUID.")
    p_one.add_argument("company_id", help="Company UUID.")
    p_one.add_argument("--database-url", default=None)
    p_one.add_argument("--dry-run", action="store_true")

    p_batch = sub.add_parser("enrich-batch", help="Verify and enrich a selected batch.")
    p_batch.add_argument("--limit", type=int, default=10)
    p_batch.add_argument("--priority", choices=["P0", "P1", "P2"], default=None)
    p_batch.add_argument("--status", default="PENDING")
    p_batch.add_argument("--database-url", default=None)
    p_batch.add_argument("--dry-run", action="store_true")

    p_pend = sub.add_parser("enrich-pending", help="Enrich all PENDING companies.")
    p_pend.add_argument("--priority", choices=["P0", "P1", "P2"], default=None)
    p_pend.add_argument("--database-url", default=None)
    p_pend.add_argument("--dry-run", action="store_true")

    p_retry = sub.add_parser("retry-failed", help="Retry companies with status FAILED.")
    p_retry.add_argument("--limit", type=int, default=None)
    p_retry.add_argument("--database-url", default=None)
    p_retry.add_argument("--dry-run", action="store_true")

    p_stats = sub.add_parser("stats", help="Display enrichment statistics.")
    p_stats.add_argument("--database-url", default=None)

    p_rep = sub.add_parser("report", help="Generate Markdown enrichment report.")
    p_rep.add_argument("--output", type=Path, default=DATA_DIR / "enrichment_report.md")
    p_rep.add_argument("--database-url", default=None)

    p_val = sub.add_parser(
        "validate-registry",
        help="Run full registry validation audit and emit JSON + TXT reports.",
    )
    p_val.add_argument("--database-url", default=None)
    p_val.add_argument("--priority", choices=["P0", "P1", "P2"], default=None)
    p_val.add_argument(
        "--status",
        action="append",
        default=None,
        help="Optional enrichment status filter (defaults to all registry companies).",
    )
    p_val.add_argument("--limit", type=int, default=None)
    p_val.add_argument("--output-dir", type=Path, default=PROJECT_ROOT / "reports")
    p_val.add_argument("--timestamp", default=None)
    p_val.add_argument(
        "--dry-run",
        action="store_true",
        help="Run validation without persisting any enrichment changes (default behavior).",
    )
    p_val.add_argument(
        "--persist",
        action="store_true",
        help="Persist updates (ignored if --dry-run is set).",
    )

    p_man = sub.add_parser(
        "manual-verify",
        help="Apply validated manual verification entries from a JSON file.",
    )
    p_man.add_argument("--input", type=Path, required=True, help="JSON list of ManualVerificationItem entries.")
    p_man.add_argument("--database-url", default=None)
    p_man.add_argument("--dry-run", action="store_true", help="Simulate without writing to DB (default).")
    p_man.add_argument("--persist", action="store_true", help="Backup DB and persist manual verifications.")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    configure_logging()

    if args.command == "init-db":
        engine = create_db_engine(args.database_url)
        print(json.dumps(init_database(engine), indent=2))
        return 0

    if args.command == "seed":
        engine = create_db_engine(args.database_url)
        init_database(engine)
        SessionFactory = create_session_factory(engine)
        with SessionFactory() as session:
            res = load_companies_from_json(session, json_path=args.json_path, mode=args.mode)
        print(json.dumps(res, indent=2))
        return 0

    settings = get_settings(args.database_url)
    engine = create_db_engine(settings.database_url)
    init_database(engine)
    SessionFactory = create_session_factory(engine)
    svc = CompanyEnrichmentService(SessionFactory, settings=settings)

    if args.command == "enrich-one":
        res = asyncio.run(svc.enrich_company_record(uuid.UUID(args.company_id), dry_run=args.dry_run))
        print(json.dumps(res, indent=2))
        return 0

    if args.command == "enrich-batch":
        res = asyncio.run(
            svc.enrich_companies(
                statuses=[args.status],
                priority=args.priority,
                limit=args.limit,
                dry_run=args.dry_run,
            )
        )
        print(json.dumps(res, indent=2))
        return 0

    if args.command == "enrich-pending":
        res = asyncio.run(
            svc.enrich_companies(
                statuses=["PENDING"],
                priority=args.priority,
                dry_run=args.dry_run,
            )
        )
        print(json.dumps({"processed": len(res), "results": res}, indent=2))
        return 0

    if args.command == "retry-failed":
        res = asyncio.run(
            svc.enrich_companies(
                statuses=["FAILED"],
                limit=args.limit,
                dry_run=args.dry_run,
            )
        )
        print(json.dumps({"retried": len(res), "results": res}, indent=2))
        return 0

    if args.command == "stats":
        print(svc.get_stats().model_dump_json(indent=2))
        return 0

    if args.command == "report":
        with SessionFactory() as session:
            generate_enrichment_report(session, output_path=args.output)
        print(f"Report written to {args.output}")
        return 0

    if args.command == "validate-registry":
        dry_run = True if args.dry_run or not args.persist else False
        res = asyncio.run(
            run_full_validation_audit(
                SessionFactory,
                settings=settings,
                statuses=args.status,
                priority=args.priority,
                limit=args.limit,
                dry_run=dry_run,
                output_dir=args.output_dir,
                timestamp=args.timestamp,
            )
        )
        rep = res["report"]
        summary = {
            "json_path": res["json_path"],
            "txt_path": res["txt_path"],
            "dry_run": rep["dry_run"],
            "dry_run_persisted": rep["dry_run_persisted"],
            "persisted_db_unchanged": rep["persisted_db_unchanged"],
            "total_registry_companies": rep["sections"]["B_current_dry_run_results"][
                "total_registry_companies"
            ],
            "companies_attempted": rep["sections"]["B_current_dry_run_results"][
                "companies_attempted"
            ],
            "companies_not_attempted": rep["sections"]["B_current_dry_run_results"][
                "companies_not_attempted"
            ],
            "current_run_status_counts": rep["sections"]["E_current_run_status_counts"],
        }
        print(json.dumps(summary, indent=2))
        return 0

    if args.command == "manual-verify":
        dry_run = True if args.dry_run or not args.persist else False
        raw_items = json.loads(args.input.read_text(encoding="utf-8"))
        items = [ManualVerificationItem(**row) for row in raw_items]
        db_path = DEFAULT_SQLITE_PATH if settings.is_sqlite and args.database_url is None else None
        if db_path is None and settings.is_sqlite and settings.database_url.startswith("sqlite:///"):
            db_path = Path(settings.database_url.removeprefix("sqlite:///"))
        res = apply_manual_verifications(
            SessionFactory,
            items,
            dry_run=dry_run,
            db_path_for_backup=db_path if not dry_run else None,
        )
        print(json.dumps(res, indent=2, default=str))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
