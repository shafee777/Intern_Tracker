"""CLI for Phase 3 Checkpoint 4: Public ATS job discovery (Greenhouse + Lever)."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from intern_tracker.config import get_settings
from intern_tracker.db import create_db_engine, create_session_factory, init_database
from intern_tracker.logging_config import configure_logging
from intern_tracker.services import JobDiscoveryService


def _add_execution_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--database-url", default=None)
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Run connectors and normalization without writing discovery runs or jobs.",
    )
    parser.add_argument(
        "--persist",
        action="store_true",
        help="Opt-in flag to persist JobDiscoveryRun and Job records (disabled when --dry-run is set).",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="discover_jobs.py",
        description="Intern Tracker — Public ATS Job Discovery CLI (Greenhouse + Lever)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_one = sub.add_parser("discover-company", help="Discover jobs for one company by name or UUID.")
    p_one.add_argument("--company", required=True, help="Exact company name or UUID.")
    p_one.add_argument(
        "--allow-unverified",
        action="store_true",
        help="Allow discovery when enrichment_status is not VERIFIED/PARTIALLY_VERIFIED.",
    )
    _add_execution_flags(p_one)

    p_gh = sub.add_parser(
        "discover-greenhouse", help="Discover jobs for verified Greenhouse companies."
    )
    p_gh.add_argument("--limit", type=int, default=None)
    _add_execution_flags(p_gh)

    p_lv = sub.add_parser("discover-lever", help="Discover jobs for verified Lever companies.")
    p_lv.add_argument("--limit", type=int, default=None)
    _add_execution_flags(p_lv)

    p_batch = sub.add_parser(
        "discover-batch", help="Discover jobs across verified Greenhouse and/or Lever companies."
    )
    p_batch.add_argument(
        "--provider",
        choices=["all", "greenhouse", "lever"],
        default="all",
    )
    p_batch.add_argument("--limit", type=int, default=None)
    _add_execution_flags(p_batch)

    p_stats = sub.add_parser("stats", help="Display job discovery and inventory statistics.")
    p_stats.add_argument("--database-url", default=None)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    configure_logging()

    settings = get_settings(args.database_url)
    engine = create_db_engine(settings.database_url)
    init_database(engine)
    SessionFactory = create_session_factory(engine)
    svc = JobDiscoveryService(SessionFactory, settings=settings)

    if args.command == "stats":
        print(json.dumps(svc.get_stats(), indent=2, default=str))
        return 0

    dry_run = True if args.dry_run or not args.persist else False
    persist = bool(args.persist and not args.dry_run)

    if args.command == "discover-company":
        res = asyncio.run(
            svc.discover_company(
                args.company,
                dry_run=dry_run,
                persist=persist,
                require_verified=not args.allow_unverified,
            )
        )
        print(res.model_dump_json(indent=2))
        return 0

    if args.command == "discover-greenhouse":
        rep = asyncio.run(
            svc.discover_batch(
                providers=["Greenhouse"],
                limit=args.limit,
                dry_run=dry_run,
                persist=persist,
            )
        )
        print(rep.model_dump_json(indent=2))
        return 0

    if args.command == "discover-lever":
        rep = asyncio.run(
            svc.discover_batch(
                providers=["Lever"],
                limit=args.limit,
                dry_run=dry_run,
                persist=persist,
            )
        )
        print(rep.model_dump_json(indent=2))
        return 0

    if args.command == "discover-batch":
        if args.provider == "greenhouse":
            providers = ["Greenhouse"]
        elif args.provider == "lever":
            providers = ["Lever"]
        else:
            providers = ["Greenhouse", "Lever"]
        rep = asyncio.run(
            svc.discover_batch(
                providers=providers,
                limit=args.limit,
                dry_run=dry_run,
                persist=persist,
            )
        )
        print(rep.model_dump_json(indent=2))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
