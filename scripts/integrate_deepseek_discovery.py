"""CLI to inspect, dry-run verify, and safely integrate DeepSeek discovery JSON."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from intern_tracker.config import DATA_DIR, DEFAULT_SQLITE_PATH, PROJECT_ROOT, get_settings
from intern_tracker.db import create_db_engine, create_session_factory, init_database
from intern_tracker.logging_config import configure_logging
from intern_tracker.services.deepseek_integration import (
    run_deepseek_integration,
    write_deepseek_integration_report,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="integrate_deepseek_discovery.py",
        description="Inspect, live-verify, and integrate DeepSeek discovery JSON into Intern Tracker DB.",
    )
    parser.add_argument(
        "--input",
        type=Path,
        default=DATA_DIR / "deepseek_discovery.json",
        help="Path to DeepSeek JSON discovery file.",
    )
    parser.add_argument("--database-url", default=None)
    parser.add_argument(
        "--previous-audit",
        type=Path,
        default=PROJECT_ROOT / "reports" / "company_validation_full_20261210_100739.json",
        help="Optional prior full-registry audit JSON for comparison.",
    )
    parser.add_argument("--output-dir", type=Path, default=PROJECT_ROOT / "reports")
    parser.add_argument("--timestamp", default=None)
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Run inspection and live verification without persisting DB changes (default).",
    )
    parser.add_argument(
        "--persist",
        action="store_true",
        help="Create SQLite backup and persist verified updates/new companies.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    configure_logging()

    dry_run = True if args.dry_run or not args.persist else False
    settings = get_settings(args.database_url)
    engine = create_db_engine(settings.database_url)
    init_database(engine)
    session_factory = create_session_factory(engine)

    db_path = DEFAULT_SQLITE_PATH if settings.is_sqlite and args.database_url is None else None
    if db_path is None and settings.is_sqlite and settings.database_url.startswith("sqlite:///"):
        db_path = Path(settings.database_url.removeprefix("sqlite:///"))

    payload = asyncio.run(
        run_deepseek_integration(
            session_factory,
            json_path=args.input,
            dry_run=dry_run,
            settings=settings,
            previous_audit_path=args.previous_audit if args.previous_audit.exists() else None,
            db_path_for_backup=db_path if not dry_run else None,
        )
    )
    paths = write_deepseek_integration_report(
        payload, output_dir=args.output_dir, timestamp=args.timestamp
    )
    print(
        json.dumps(
            {
                "run_id": payload["run_id"],
                "dry_run": payload["dry_run"],
                "backup_path": payload["backup_path"],
                "input_summary": payload["input_summary"],
                "verification_summary": payload["verification_summary"],
                "persisted_before": payload["persisted_snapshot_before"]["stats"],
                "persisted_after": payload["persisted_snapshot_after"]["stats"],
                "evidence_before": payload["persisted_snapshot_before"]["evidence_records_total"],
                "evidence_after": payload["persisted_snapshot_after"]["evidence_records_total"],
                "audit_before": payload["persisted_snapshot_before"]["audit_log_count"],
                "audit_after": payload["persisted_snapshot_after"]["audit_log_count"],
                "sqlite_integrity": payload["sqlite_integrity"],
                "report_paths": paths,
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
